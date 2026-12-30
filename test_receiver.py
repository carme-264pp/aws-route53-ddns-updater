import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch


class ClientError(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


def basic_auth(username, password="test-only"):
    credentials = f"{username}:{password}".encode()
    return "Basic " + base64.b64encode(credentials).decode()


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        template = Path(__file__).with_name("template.yaml").read_text(encoding="utf8")
        code = textwrap.dedent(template.split("ZipFile: |", 1)[1].split("\n  Api:", 1)[0])
        env = patch.dict(os.environ, clear=True, ZONE="ZTEST", RECORD="test.example.org", RECORD_TTL="60",
                         DDNS_USERNAME="router", PASSWORD_HASH=hashlib.sha256(b"test-only").hexdigest())
        env.start()
        self.addCleanup(env.stop)
        sdk = Mock()
        scope = {}
        with patch.dict(sys.modules, {"boto3": sdk, "botocore.config": Mock(),
                                      "botocore.exceptions": Mock(ClientError=ClientError)}):
            exec(code, scope)
        self.handler = scope["handler"]
        self.context = Mock(aws_request_id="req-123")
        self.output = io.StringIO()
        self.enterContext(patch("sys.stdout", self.output))
        self.update = sdk.client.return_value.change_resource_record_sets
        self.update.return_value = {"ChangeInfo": {"Id": "/change/C123"}}
        self.event = {
            "requestContext": {"http": {"method": "GET", "sourceIp": "8.8.8.8"}},
            "rawPath": "/update",
            "headers": {"authorization": basic_auth("router"),
                        "x-forwarded-for": "1.1.1.1"},
        }

    def logs(self):
        return [json.loads(line) for line in self.output.getvalue().splitlines()]

    def test_update_uses_gateway_ip(self):
        self.assertEqual(self.handler(self.event, self.context)["statusCode"], 200)
        self.assertEqual(self.logs(), [{"event": "update_success", "request_id": "req-123",
                                        "record": "test.example.org", "ip": "8.8.8.8",
                                        "ttl": 60, "change_id": "/change/C123"}])
        self.update.assert_called_once_with(HostedZoneId="ZTEST", ChangeBatch={"Changes": [
            {"Action": "UPSERT", "ResourceRecordSet": {
                "Name": "test.example.org", "TTL": 60, "Type": "A",
                "ResourceRecords": [{"Value": "8.8.8.8"}]}}]})

    def test_site_isolation(self):
        for i in range(2, 6):
            os.environ.update({
                f"RECORD{i}": f"branch{i}.example.org",
                f"RECORD_TTL{i}": str(i * 60),
                f"DDNS_USERNAME{i}": f"router{i}",
                f"PASSWORD_HASH{i}": hashlib.sha256(f"secret{i}".encode()).hexdigest(),
            })
        for i in range(1, 6):
            with self.subTest(site=i):
                user = "router" if i == 1 else f"router{i}"
                ip = f"8.8.8.{i}"
                self.event["requestContext"]["http"]["sourceIp"] = ip
                self.update.reset_mock()
                for j in range(1, 6):
                    password = "test-only" if j == 1 else f"secret{j}"
                    self.event["headers"]["authorization"] = basic_auth(user, password)
                    response = self.handler(self.event, self.context)
                    self.assertEqual(response["statusCode"], 200 if i == j else 401)
                self.update.assert_called_once_with(HostedZoneId="ZTEST", ChangeBatch={"Changes": [
                    {"Action": "UPSERT", "ResourceRecordSet": {
                        "Name": "test.example.org" if i == 1 else f"branch{i}.example.org",
                        "TTL": i * 60, "Type": "A", "ResourceRecords": [{"Value": ip}]}}]})

        successes = [entry for entry in self.logs() if entry["event"] == "update_success"]
        self.assertEqual([(entry["record"], entry["ip"]) for entry in successes],
                         [("test.example.org", "8.8.8.1")] +
                         [(f"branch{i}.example.org", f"8.8.8.{i}") for i in range(2, 6)])

    @patch.dict(os.environ, RECORD2="", DDNS_USERNAME2="", PASSWORD_HASH2="", RECORD_TTL2="60")
    def test_disabled_site(self):
        for user in ("", "router2"):
            self.event["headers"]["authorization"] = basic_auth(user)
            self.assertEqual(self.handler(self.event, self.context)["statusCode"], 401)
        self.update.assert_not_called()

    def test_configured_ttl(self):
        for ttl in (0, 300, 2147483647):
            with self.subTest(ttl=ttl), patch.dict(os.environ, RECORD_TTL=str(ttl)):
                self.assertEqual(self.handler(self.event, self.context)["statusCode"], 200)
                change = self.update.call_args.kwargs["ChangeBatch"]["Changes"][0]
                self.assertEqual(change["ResourceRecordSet"]["TTL"], ttl)

    @patch.dict(os.environ, DDNS_USERNAME="Branch-01")
    def test_custom_username(self):
        for user in ["router", "branch-01", ""]:
            self.event["headers"]["authorization"] = basic_auth(user)
            self.assertEqual(self.handler(self.event, self.context)["statusCode"], 401)
        self.update.assert_not_called()
        self.event["headers"]["authorization"] = basic_auth("Branch-01")
        self.assertEqual(self.handler(self.event, self.context)["statusCode"], 200)
        self.update.assert_called_once()

    def test_credentials(self):
        for value in ["", "Basic !!!", "Bearer abc", basic_auth("router", "bad"),
                      basic_auth("other")]:
            self.event["headers"]["authorization"] = value
            response = self.handler(self.event, self.context)
            self.assertEqual(response["statusCode"], 401)
            self.assertIn("WWW-Authenticate", response["headers"])
        self.update.assert_not_called()

    def test_address(self):
        for address in ["::1", "100.64.0.1", "10.0.0.1", "224.0.0.1", "invalid",
                        "127.0.0.1", "169.254.1.1", "192.0.2.1"]:
            self.event["requestContext"]["http"]["sourceIp"] = address
            self.assertEqual(self.handler(self.event, self.context)["statusCode"], 400, address)
        self.update.assert_not_called()

    def test_unexpected_inputs(self):
        for extra in [{"rawQueryString": "ip=1.1.1.1"}, {"rawQueryString": "name=other.example.org"},
                      {"body": "data"}, {"rawPath": "/"}]:
            self.assertGreaterEqual(self.handler(self.event | extra, self.context)["statusCode"], 400)
        self.update.assert_not_called()

    def test_rejection_logs_exclude_credentials_and_payloads(self):
        self.handler(self.event | {"headers": {"authorization": basic_auth("router", "wrong")}}, self.context)
        self.handler(self.event | {"rawQueryString": "secret=query"}, self.context)
        self.handler(self.event | {"body": "secret body"}, self.context)
        self.handler(self.event, self.context)
        common = {"request_id": "req-123", "ip": "8.8.8.8"}
        self.assertEqual(self.logs()[:3], [
            {**common, "event": "auth_failed"},
            {**common, "event": "invalid_request", "reason": "query_or_body"},
            {**common, "event": "invalid_request", "reason": "query_or_body"},
        ])
        for secret in ("router", "test-only", "wrong", "secret", basic_auth("router"),
                       basic_auth("router", "wrong"), os.environ["PASSWORD_HASH"]):
            self.assertNotIn(secret, self.output.getvalue())

    @patch("time.sleep")
    def test_transient_errors(self, sleep):
        context = self.context
        context.get_remaining_time_in_millis.return_value = 9000
        self.update.side_effect = [ClientError("PriorRequestNotComplete"), ClientError("Throttling"),
                                   self.update.return_value]
        self.assertEqual(self.handler(self.event, context)["statusCode"], 200)
        self.assertEqual(self.update.call_args_list, [self.update.call_args] * 3)
        self.assertEqual(sleep.call_count, 2)
        first, second, success = self.logs()
        for count, entry, code in [(1, first, "PriorRequestNotComplete"), (2, second, "Throttling")]:
            self.assertEqual(entry, {"event": "update_retry", "request_id": "req-123",
                                     "ip": "8.8.8.8", "record": "test.example.org",
                                     "retry": count, "error_code": code})
        self.assertEqual(success["event"], "update_success")

    @patch("time.sleep")
    def test_retry_limits(self, sleep):
        for code, remaining, attempts in [("AccessDenied", 9000, 1), ("Throttling", 6000, 1),
                                          ("PriorRequestNotComplete", 9000, 4)]:
            with self.subTest(code=code):
                self.update.reset_mock()
                sleep.reset_mock()
                context = self.context
                context.get_remaining_time_in_millis.return_value = remaining
                self.update.side_effect = ClientError(code)
                with self.assertRaises(ClientError):
                    self.handler(self.event, context)
                self.assertEqual(self.update.call_count, attempts)
                self.assertEqual(sleep.call_count, attempts - 1)
                self.assertEqual(self.logs()[-1], {"event": "update_failed", "request_id": "req-123",
                                                   "record": "test.example.org", "ip": "8.8.8.8",
                                                   "error_code": code})

    def test_aws_error_propagates(self):
        self.update.side_effect = RuntimeError("private detail")
        with self.assertRaises(RuntimeError):
            self.handler(self.event, self.context)
        self.assertEqual(self.logs(), [{"event": "update_failed", "request_id": "req-123",
                                        "record": "test.example.org", "ip": "8.8.8.8",
                                        "error_type": "RuntimeError"}])
