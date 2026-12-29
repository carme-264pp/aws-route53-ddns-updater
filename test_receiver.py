import base64
import hashlib
import os
from pathlib import Path
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch


def basic_auth(username, password="test-only"):
    credentials = f"{username}:{password}".encode()
    return "Basic " + base64.b64encode(credentials).decode()


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        template = Path(__file__).with_name("template.yaml").read_text(encoding="utf8")
        code = textwrap.dedent(template.split("ZipFile: |", 1)[1].split("\n  Api:", 1)[0])
        env = patch.dict(os.environ, ZONE="ZTEST", RECORD="test.example.org", RECORD_TTL="60",
                         DDNS_USERNAME="router", PASSWORD_HASH=hashlib.sha256(b"test-only").hexdigest())
        env.start()
        self.addCleanup(env.stop)
        sdk = Mock()
        scope = {}
        with patch.dict(sys.modules, {"boto3": sdk, "botocore.config": Mock()}):
            exec(code, scope)
        self.handler = scope["handler"]
        self.update = sdk.client.return_value.change_resource_record_sets
        self.event = {
            "requestContext": {"http": {"method": "GET", "sourceIp": "8.8.8.8"}},
            "rawPath": "/update",
            "headers": {"authorization": basic_auth("router"),
                        "x-forwarded-for": "1.1.1.1"},
        }

    def test_update_uses_gateway_ip(self):
        self.assertEqual(self.handler(self.event, None)["statusCode"], 200)
        self.update.assert_called_once_with(HostedZoneId="ZTEST", ChangeBatch={"Changes": [
            {"Action": "UPSERT", "ResourceRecordSet": {
                "Name": "test.example.org", "TTL": 60, "Type": "A",
                "ResourceRecords": [{"Value": "8.8.8.8"}]}}]})

    def test_configured_ttl(self):
        for ttl in (0, 300, 2147483647):
            with self.subTest(ttl=ttl), patch.dict(os.environ, RECORD_TTL=str(ttl)):
                self.assertEqual(self.handler(self.event, None)["statusCode"], 200)
                change = self.update.call_args.kwargs["ChangeBatch"]["Changes"][0]
                self.assertEqual(change["ResourceRecordSet"]["TTL"], ttl)

    @patch.dict(os.environ, DDNS_USERNAME="Branch-01")
    def test_custom_username(self):
        for user in ["router", "branch-01", ""]:
            self.event["headers"]["authorization"] = basic_auth(user)
            self.assertEqual(self.handler(self.event, None)["statusCode"], 401)
        self.update.assert_not_called()
        self.event["headers"]["authorization"] = basic_auth("Branch-01")
        self.assertEqual(self.handler(self.event, None)["statusCode"], 200)
        self.update.assert_called_once()

    def test_credentials(self):
        for value in ["", "Basic !!!", "Bearer abc", basic_auth("router", "bad"),
                      basic_auth("other")]:
            self.event["headers"]["authorization"] = value
            response = self.handler(self.event, None)
            self.assertEqual(response["statusCode"], 401)
            self.assertIn("WWW-Authenticate", response["headers"])
        self.update.assert_not_called()

    def test_address(self):
        for address in ["::1", "100.64.0.1", "10.0.0.1", "224.0.0.1", "invalid",
                        "127.0.0.1", "169.254.1.1", "192.0.2.1"]:
            self.event["requestContext"]["http"]["sourceIp"] = address
            self.assertEqual(self.handler(self.event, None)["statusCode"], 400, address)
        self.update.assert_not_called()

    def test_unexpected_inputs(self):
        for extra in [{"rawQueryString": "ip=1.1.1.1"}, {"body": "data"}, {"rawPath": "/"}]:
            self.assertGreaterEqual(self.handler(self.event | extra, None)["statusCode"], 400)
        self.update.assert_not_called()

    def test_aws_error_propagates(self):
        self.update.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            self.handler(self.event, None)
