# curl-uploader

LAN内で、`curl`やブラウザからファイルを一時共有するサービスです。LANからアクセスできる人は、認証なしでアップロード、一覧参照、ダウンロードができます。宅内のローカル運用向けサービスのため、一般への公開は非推奨です。

<img width="1152" height="761" alt="image" src="https://github.com/user-attachments/assets/f95fdd4c-1a1e-4147-8c0a-a003fe8b75ea" />


## Composeで起動

```sh
cp .env.example .env
openssl rand -hex 32
mkdir -p data
sudo chown 10001:10001 data
```

生成したトークンを `.env` の `ADMIN_TOKEN` に設定します。コンテナはUID/GID `10001:10001` で動作するため、このIDが `./data` を読み書きできる必要があります。

ダウンロードURLをLAN内の端末間で共有する場合は、端末からアクセスできるURLを `.env` の `PUBLIC_BASE_URL` に設定してください。たとえば `http://192.168.1.20:8080` を指定します。

```sh
docker compose up -d --build
curl --fail http://localhost:8080/healthz
```

ブラウザで `http://localhost:8080/` を開くと、ファイルを選択またはドラッグ＆ドロップで送信できます。

| 環境変数 | 用途 |
| --- | --- |
| `ADMIN_TOKEN` | 削除・設定の管理者トークン。Composeでは必須です。アプリを単体で起動する場合、未指定なら管理操作は無効になります。 |
| `PUBLIC_BASE_URL` | 応答に返す絶対URLの基点。`http`または`https`のオリジンを指定し、サブパスは指定しないでください。 |
| `TRUSTED_HOSTS` | `PUBLIC_BASE_URL` が空のとき、絶対URLの生成に使用してよい `Host` をコンマ区切りで指定します。ポート付きでアクセスする場合はポートも含めます。未指定時はループバックのホスト名・IPと、その8080ポートのみを許可します。 |
| `BIND_ADDRESS` | Composeの公開先IP。既定値は `0.0.0.0` です。ホストからのみ利用する場合は `127.0.0.1` を指定します。 |
| `HOST_PORT` | Composeのホスト側ポート。既定値は `8080` です。変更時は `PUBLIC_BASE_URL` または `TRUSTED_HOSTS` のポートも合わせてください。 |
| `DATA_DIR` | アプリ単体で起動する場合のデータ保存先。既定値は `data` です。Composeでは `/app/data` に固定しています。 |

## curlで送受信する

```sh
base=http://localhost:8080

# 名前を省略。表示名は upload-<短いID> になります。
curl -sS --fail-with-body -T report.bin "$base"

# ファイル名を指定します。日本語や空白はURLエンコードしてください。
curl -sS --fail-with-body -T report.bin "$base/report.bin"

# 元の名前をmultipartフォームで送信します。
curl -sS --fail-with-body -F 'file=@report.bin' "$base/api/upload"

# JSONでID、ファイル名、サイズ、ダウンロードURL、保存期限を取得します。
curl -sS --fail-with-body -H 'Accept: application/json' -T report.bin "$base/report.bin"
```

アップロード成功時はHTTP 201を返します。既定の応答はダウンロードURLの1行で、`Location` ヘッダーにも同じ値が入ります。`PUBLIC_BASE_URL` が空で、リクエストの `Host` が `TRUSTED_HOSTS` にない場合は `/api/files/<id>` を返します。その場合は、アップロードに使ったオリジンを先頭に付けてください。任意の `Host` や転送ヘッダーを絶対URLに使うことはありません。

```sh
url=$(curl -sS --fail-with-body -T report.bin "$base/report.bin")
case "$url" in
  /*) url="$base$url" ;;
esac
curl -sS --fail-with-body -o report-copy.bin "$url"
```

## 管理設定

WebUIで「管理設定」を開き、`ADMIN_TOKEN` を入力します。設定の変更と個別ファイルの削除ができます。ブラウザにトークンを永続保存せず、ページを再読み込みすると管理者認証が解除されます。APIで管理する場合は `Authorization: Bearer <token>` を指定します。HTTPではトークンが暗号化されないため、ネットワーク上の盗聴を防ぐ必要がある場合はHTTPSのリバースプロキシを使ってください。

| 設定 | 初期値 | 範囲 |
| --- | ---: | ---: |
| 保存期間 | 24時間 | 1〜720時間 |
| 1ファイルの上限 | 1024 MiB | 1〜1048576 MiB |
| 合計容量の上限 | 20 GiB | 1〜1024 GiB |
| 自動削除の間隔 | 10分 | 1〜60分 |

保存期間はアップロード日時を起点に計算し、変更すると既存ファイルにも適用します。期限が切れたファイルは自動削除を待たずに一覧・ダウンロードの対象外になります。ダウンロード開始後に期限が切れても、開始済みの転送は続きます。合計容量の上限は、保存済み容量と転送中の予約容量を足した値を下回るようには変更できません。

## データと運用

- `./data/files/` にファイル本体をUUID名で保存します。`./data/incoming/` には完了前のファイルを、`./data/app.db` にはSQLiteのメタデータと保存設定を置きます。
- 起動時に、管理対象の `.part`、孤児ファイル、ファイル本体が欠損したDB行を照合します。保存先は1プロセスで使用し、レプリカ間で共有しないでください。
- バックアップする場合は、サービスを停止して `./data` 全体を同時に取得するか、整合したスナップショットを作成してください。期限切れファイルがバックアップに残る期間は別に管理してください。
- 匿名のアップロードを許可しているため、アクセス元をファイアウォールやVPNで制限してください。必要に応じて `BIND_ADDRESS` をLANインターフェースのIPに変更してください。
- `docker compose logs curl-uploader` で操作ログを確認できます。トークンやファイルの内容はログに記録しません。

### トラブルシューティング

| 症状 | 確認すること |
| --- | --- |
| コンテナが起動しない | `./data` が存在し、コンテナのUID/GID `10001:10001` で読み書きできるか確認してください。 |
| HTTP 401 | 管理者トークンを確認してください。`.env` のトークンを更新したら `docker compose up -d` でコンテナを作り直します。 |
| HTTP 404 | ファイルの保存期間が過ぎたか、管理者が削除した可能性があります。 |
| HTTP 413 | 1ファイルの上限を確認してください。 |
| HTTP 507 | 合計保存容量、同時転送の予約容量、ホストのディスク空き容量を確認してください。 |
| HTTP 503 | 同時接続数または同時アップロード数の上限に達しています。ほかの転送が終わってから再試行してください。 |
| 返されたURLが `/api/files/` から始まる | `PUBLIC_BASE_URL` を設定するか、アクセス時のホスト名とポートを `TRUSTED_HOSTS` に追加してください。 |

## 開発環境で起動

```sh
uv sync --locked
ADMIN_TOKEN=local-test-token uv run uvicorn app.main:app --port 8080 --no-proxy-headers --no-access-log --limit-concurrency 64
uv run pytest
```

ChromiumでWebUIを検証する場合は、LinuxにChromiumの実行時ライブラリがある環境で以下を実行します。検証ではテスト用の一時ディレクトリを使います。

```sh
uvx --from playwright playwright install chromium
uv run --with playwright python -m tests.browser_smoke
```
