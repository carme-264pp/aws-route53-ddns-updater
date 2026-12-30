# AWS Route53 DDNS Updater

AWS Route53 DDNS Updater は、ルーターからの DDNS（ダイナミック DNS）通知を受けて、Amazon Route 53 の A レコードを自動更新するツールです。HTTPS で通知を受信すると、送信元のグローバル IPv4 アドレスを既存のパブリックホストゾーン内の認証した拠点のレコードに登録します。 同じ通知 URL とホストゾーンを最大5拠点で共有し、各拠点が専用の A レコードを1件ずつ更新できます。

このリポジトリには、AWS 側の通知受付と DNS 更新に必要なリソースを作成する CloudFormation テンプレートが含まれています。以下では、NEC IX2207を使い、PPPoE 再接続時に通知する設定例を紹介します。

~~~text
IX2207 ── IPv4 / HTTPS GET /update ──▶ API Gateway HTTP API
                                           │
                                      Lambda (Python)
                                      Basic 認証・送信元確認
                                           │
                                      Route 53 UPSERT
                                      認証した拠点の A 1件、TTL は拠点別（既定60秒）
~~~

## 適用条件

- PPPoE にグローバル IPv4 が直接割り当てられ、IX 自身の通知もその回線から出ること。API Gateway が観測する [sourceIp](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html) を登録します。上流 NAT、VPN、プロキシ、別回線を経由すると別の IP が登録されます。CGNAT 配下でも AWS には共有のグローバル IP が見えるため、自動判別できません。
- DNS 名前解決と時刻同期ができ、IX が接続先の TLS 証明書とホスト名を検証できること。検証の有無が不明な間は試験用の名前と使い捨ての認証情報だけを使ってください。
- 専用の未使用サブドメインを選びます。既存の単純な A レコードがあると値と TTL を丸ごと上書きします。複数値、Alias、特殊なルーティングポリシーのある名前には使わないでください。

## Python 仮想環境の準備

PowerShell でリポジトリのルートから実行します。初回のみ、venv がなければ Python 3.13 以上で作成します。以降は仮想環境内の実行ファイルを直接指定します。

~~~powershell
if (-not (Test-Path .\venv\Scripts\python.exe)) { python -m venv venv }
~~~

## AWS 側の作成

AWS CLI v2、Python 3.13 以上、PowerShell を使う例です。AWS 認証はローカルのプロファイルなどで行います。事前にアカウント、ゾーン名、PrivateZone が false であることを確認してください。

~~~powershell
if (-not (Test-Path .\parameters.json)) { Copy-Item .\parameters.example.json .\parameters.json }
~~~

公開用の [parameters.example.json](parameters.example.json) はそのまま残し、コピーした `parameters.json` の各 `ParameterValue` を編集します。このファイルは Git の追跡対象から除外しています。

| キー | 設定する値 |
|---|---|
| ZoneId | パブリックホストゾーン ID の Z から始まる部分 |
| RecordName | 更新する完全修飾ドメイン名（小文字、末尾のドットなし） |
| TTL | A レコードのキャッシュ有効期間（秒）。既定値は `"60"`。先頭に余分なゼロを付けず、[Route 53 の範囲](https://docs.aws.amazon.com/Route53/latest/APIReference/API_ResourceRecordSet.html)内の整数（0〜2147483647）を文字列で指定します。 |
| Username | Basic 認証のユーザー名。半角英数字と `.` `_` `@` `-` で1〜64文字。大文字・小文字を区別します。 |
| PasswordHash | 次のコマンドの2行目（小文字の16進数64桁） |

TTL を5分にするには、`parameters.json` の `TTL` の値を `"300"` に変更し、同じスタックに再デプロイします。次の DDNS 通知で、IP アドレスが同じでも新しい TTL が反映されます。すぐに反映するには IX で `ddns update` を実行してください。既にキャッシュされた応答には変更前の TTL が適用されます。

`Username` は必須です。`REPLACE_WITH_USERNAME` を使用するユーザー名に置き換えてください。

### 拠点ごとの設定

既存の5項目があれば、初回の複数拠点対応への更新時も追加項目は不要です。サンプルをコピーした場合は、未使用の拠点を空欄のままにし、TTL は `"60"` のままにします。

2〜5拠点目は各キーの末尾に拠点番号を付けます。`ZoneId` とスタック出力の `UpdateUrl` は共通です。例えば東京と大阪の2拠点では、次のように設定します。

| 項目 | 東京（1拠点目） | 大阪（2拠点目） |
|---|---|---|
| レコード名 | `RecordName` = `host01.example.com` | `RecordName2` = `host02.example.com` |
| ユーザー名 | `Username` = `host01` | `Username2` = `host02` |
| パスワードハッシュ | `PasswordHash` に東京用のハッシュ | `PasswordHash2` に大阪用のハッシュ |
| TTL（秒） | `TTL` = `"60"` | `TTL2` = `"300"` |

レコード名、ユーザー名、パスワードハッシュは同じ番号で3つとも設定します。レコード名とユーザー名はそれぞれ拠点間で重複できません。番号は飛ばせます。各拠点のパスワードは個別に生成してください。

次のコマンドでランダムな32桁の16進パスワードを生成します。1行目は IX 用なのでパスワードマネージャーに保存し、2行目の SHA-256 ハッシュだけを AWS に渡します。画面共有・端末記録は停止してください。手入力の短いパスワードは使わないでください。

~~~powershell
.\venv\Scripts\python.exe -c "import hashlib,secrets; p=secrets.token_hex(16); print(p); print(hashlib.sha256(p.encode()).hexdigest())"
~~~

編集後に対象を確認します。新しく登録する名前については、既存レコードの検索結果が空配列であることを確認してください。

~~~powershell
$params = @{}
foreach ($item in (Get-Content -Raw .\parameters.json | ConvertFrom-Json)) {
    $params[$item.ParameterKey] = $item.ParameterValue
}
$zone = $params.ZoneId
$name = $params.RecordName
$username = $params.Username
if (-not $username -or $username -eq 'REPLACE_WITH_USERNAME') { throw 'Username is required' }
$region = 'ap-northeast-1'
$stack = 'route53-ddns'
aws sts get-caller-identity
aws route53 get-hosted-zone --id $zone --query HostedZone
foreach ($suffix in @('', '2', '3', '4', '5')) {
    $record = $params["RecordName$suffix"]
    if ($record) {
        Write-Output $record
        aws route53 list-resource-record-sets --hosted-zone-id $zone --query "ResourceRecordSets[?Name=='$record.']"
    }
}
~~~

[AWS CLI の deploy](https://docs.aws.amazon.com/cli/latest/reference/cloudformation/deploy.html) に同じファイルを渡します。

~~~powershell
aws cloudformation deploy --region $region --stack-name $stack --template-file template.yaml --capabilities CAPABILITY_IAM --parameter-overrides file://parameters.json
if ($LASTEXITCODE -ne 0) { throw 'Deploy failed' }
$url = aws cloudformation describe-stacks --region $region --stack-name $stack --query "Stacks[0].Outputs[?OutputKey=='UpdateUrl'].OutputValue" --output text
$url
curl.exe -i "$url"
~~~

未認証なら 401 と Basic 認証のチャレンジが返ります。必要なら同じ PPPoE 回線から `curl.exe -4 -i --user "$username" "$url"` でパスワードを対話入力して確認します。**成功すると実際に送信元の A レコードが作成・更新されます。** 200 は Route 53 が変更を受け付けたことを示します。

## DDNS 更新ログの確認

デプロイすると、Lambda 実行ログが CloudWatch Logs に保存されます。保存期間は **30日間**です。スタックを削除するとロググループも削除されます。

CloudWatch コンソールでデプロイ先のリージョンを選び、「ロググループ」から `/ddns/<スタック名>/receiver` を開きます。PowerShell では上の `$stack` と `$region` を使い、直近1時間のログと新しいログを表示できます。終了は Ctrl+C です。

~~~powershell
$logGroup = aws cloudformation describe-stacks --region $region --stack-name $stack --query "Stacks[0].Outputs[?OutputKey=='LogGroupName'].OutputValue" --output text
aws logs tail $logGroup --region $region --since 1h --follow
~~~

CloudWatch Logs Insights で同じロググループと検索期間を選びます。拠点別の更新履歴は、次のレコード名を対象の名前に置き換えて検索します。

~~~text
fields @timestamp, record, ip, ttl, change_id, request_id
| filter event = "update_success" and record = "host01.example.com"
| sort @timestamp desc
~~~

認証失敗、不正なリクエスト、Route 53 更新の再試行と失敗は次のクエリで確認できます。`request_id` が同じ行は同じ Lambda 実行に属します。API Gateway の流量制限（429）など、Lambda に届かなかったリクエストは記録されません。

~~~text
fields @timestamp, event, ip, record, reason, retry, error_code, error_type, request_id
| filter event in ["auth_failed", "invalid_request", "update_retry", "update_failed"]
| sort @timestamp desc
~~~

## NEC UNIVERGE IX の設定例

各拠点で同じ URL を使用し、`account` とパスワードにはその拠点の認証情報を設定します。例えば大阪では `Username2` の値と `PasswordHash2` に対応する平文パスワードを使います。curl や DNS 確認の例では、対象拠点に合わせて `$username` と `$name` を変更してください。

実際の PPPoE 論理インターフェースを確認し、下の2か所を置き換えます。URL にはスタック出力をそのまま使い、パスワードには生成した1行目を使います。管理端末と IX 間も安全な接続を使ってください。

~~~text
ddns enable
ddns profile awsddns
  url https://API_ID.execute-api.ap-northeast-1.amazonaws.com/update
  account REPLACE_WITH_USERNAME
  password plain REPLACE_WITH_GENERATED_PASSWORD
  transport ip
  notify-interface GigaEthernet0.1
  source-interface GigaEthernet0.1
  exit
~~~

[NEC の DDNS FAQ](https://jpn.nec.com/univerge/ix/faq/ddns.html) にはアカウント認証と HTTPS の別々の例があります。インターフェース指定は [9.2 以降の設定例](https://www.misumi-net.com/server/ix_ddns/) を参考にしています。10.8.47 での HTTPS と Basic 認証の併用、証明書検証、成功応答の判定は [NEC のコマンドリファレンス](https://jpn.nec.com/univerge/ix/Manual/index.html) と実機で確認してください。

1. IX で `show ddns` を確認し、必要なら `ddns update` で通知します。既存の DDNS プロファイルにも影響し得ます。
2. `show interfaces GigaEthernet0.1` の IPv4、下記の Route 53 の値、DNS 応答が一致することを確認します。キャッシュや変更の反映に時間がかかる場合があります。
3. 次回の PPPoE 再接続後にも自動で一致することを確認します。遠隔作業中の強制切断は避けます。試験が済んだら認証情報を再生成し、本番名で再デプロイして IX のパスワードを更新し、設定を保存します。

~~~powershell
aws route53 list-resource-record-sets --hosted-zone-id $zone --query "ResourceRecordSets[?Name=='$name.' && Type=='A']"
Resolve-DnsName -Name $name -Type A
~~~

401 が続く場合はユーザー名、ハッシュ、IX の Authorization ヘッダー対応を確認します。400 は IP 不正、クエリ、本文付きリクエスト、429 は流量制限です。5xx は Lambda の Errors と CloudTrail の ChangeResourceRecordSets を確認します。TLS 接続に失敗した場合は時刻、信頼 CA、SNI、TLS バージョンを確認し、HTTP や URL へのパスワード埋め込みは避けてください。

## 拠点の追加・変更・停止

- **追加**するには、未使用の番号の4項目を `parameters.json` に設定し、同じスタックに再デプロイします。新拠点の IX から通知し、対象の IP と TTL、および他拠点のレコードが変わっていないことを確認します。
- **パスワード交換**時は、対象拠点だけ新しいハッシュに変更して再デプロイし、IX のパスワードを更新して再通知します。
- **2〜5拠点目を無効化**するには、対象の IX の通知を停止し、同じ番号のレコード名、ユーザー名、ハッシュの `ParameterValue` にすべて `""` を明示して再デプロイします。項目を省略すると以前の値が引き継がれる場合があります。TTL は次回用に `"60"` に戻せます。不要になった A レコードは手動で削除してください。1拠点目は必須です。
- **同時通知**で Route 53 が `PriorRequestNotComplete` または `Throttling` を返した場合、Lambda の残り時間に応じて最大3回再試行します。429 や 5xx が続く場合は、時間を置いて対象の拠点から再通知し、DNS を確認してください。

## セキュリティと運用

- IX には AWS アクセスキーを置きません。Lambda は認証情報をハッシュ化して定数時間比較します。URL に秘密を含めないでください。
- Lambda の DDNS ログには送信元 IP と更新対象のレコード名が含まれるため、閲覧権限を運用担当者に限定してください。ユーザー名、パスワード、ハッシュ、Authorization ヘッダー、クエリ文字列、本文は記録しません。Lambda のログ書き込み権限は専用ロググループ内に限定し、API Gateway のアクセスログは無効のままです。
- [Route 53 の IAM 条件](https://docs.aws.amazon.com/Route53/latest/DeveloperGuide/specifying-conditions-route53.html)でゾーン、設定済みの全拠点の名前、A、UPSERT に制限します。拠点ごとの更新先は Lambda が認証情報から決定します。IP や名前をリクエストで指定できません。認証情報を盗まれると攻撃者の送信元 IP に変更され得ます。漏えい時はスタックのハッシュと IX のパスワードを交換し、再通知して DNS を確認します。
- 通知のたびに同じ IP でも UPSERT します。最後に受理された値が残り、回線断でも自動削除されません。TTL はキャッシュの有効期間です。廃止時は IX の通知を停止し、スタック削除後に試験用・旧名を含む不要な A レコードを手動で削除します。
- GitHub には README.md、template.yaml、parameters.example.json、test_receiver.py、.gitignore のみを選んで追加します。parameters.json、実機設定、端末出力、ハッシュ、実 URL、AWS 設定は公開しません。公開前に `git diff --cached` で確認してください。

## 費用の目安

既存ゾーンを使い、常時稼働するサーバーや NAT Gateway は作りません。1拠点あたり仮に5分ごとに30日間通知すると8,640回です。[HTTP API](https://aws.amazon.com/api-gateway/pricing/) を100万回1 USD、[Lambda](https://aws.amazon.com/lambda/pricing/) を100万回0.20 USD、128 MB・平均1秒・1 GB秒あたり0.0000166667 USD と仮定すると、合計は月約0.03 USD です。公式の料金例を使った概算で、無料枠、リージョン差、転送、税、外部からのアクセスを含みません。

[Route 53](https://aws.amazon.com/route53/pricing/) の標準公開ゾーンを新設する場合、最初の25ゾーンは1ゾーン月0.50 USD、標準 DNS クエリは最初の月10億件まで100万件あたり0.40 USD が別途かかります。ドメイン登録料も別です。公開 API は認証失敗でも課金対象になり得ます。毎秒1件、バースト3件の設定は費用の上限を保証しないため、AWS Budgets で少額の通知を推奨します。

[CloudWatch Logs](https://aws.amazon.com/cloudwatch/pricing/) のログ取り込み、保存、Logs Insights の検索料金は上記の概算に含みません。認証失敗もログ量に加わります。

## ローカル検証

~~~powershell
.\venv\Scripts\python.exe -m unittest -v
.\venv\Scripts\python.exe -m pip install "cfn-lint==1.64.0"
.\venv\Scripts\cfn-lint.exe -t template.yaml -r ap-northeast-1
~~~

単体テストはテンプレート内の Python を AWS SDK のモックで実行します。構文検査には別途 cfn-lint を使います。
