# 自宅サーバー経由の Local AI Studio（外部接続）

> 役割: HTTPS リバースプロキシ＋自宅 PC 中継による外部接続（Web UI / MCP / IDE）の
> 構成・手順・キー管理の正本。**現行仕様**。本体仕様は [STUDIO.md](STUDIO.md)、
> 開発ジョブ・MCP ツールは [DEVELOPMENT.md](DEVELOPMENT.md)、VS Code 連携は
> [VSCODE.md](VSCODE.md)、文書一覧は [README.md](README.md) を参照。
> 稼働版は v0.7.3。作業ツリー候補を反映した場合はバージョン表示が変わる
> （バージョン番号は再考前提。[DEVELOPMENT.md](DEVELOPMENT.md)「現在の状態」）。

外部（スマホ・外出先の PC・ChatGPT など）から使うための構成。Studio 本体は `127.0.0.1` だけで待ち受け、HTTPS のリバースプロキシ（Apache など）→ 自宅PCの中継（`mcp_gateway.py`）を経由して接続する。以下の `<公開ホスト>` は自分のドメインに読み替える。

## 準備

1. `local-ai-studio/config.local.json`（git 管理外。無ければ作る）に公開 URL とプロキシの LAN アドレスを書く。公開パスは `/local-ai-studio/` 固定。

   ```json
   {
     "remote": {
       "public_url": "https://<公開ホスト>/local-ai-studio/",
       "proxy_ip": "<リバースプロキシの LAN アドレス>"
     }
   }
   ```

2. `setup.bat` をもう一度実行すると、未作成の接続用キー（下の「接続用キーの一覧」）を乱数で作る。
3. 中継の TLS 証明書と秘密鍵を `runtime/mcp-gateway/tls/gateway.pem` と `gateway-key.pem` に置く。プロキシからはこの証明書を検証して接続する（専用 CA で発行するなど）。
4. リバースプロキシで `https://<公開ホスト>/local-ai-studio/` 配下を `https://<自宅PC>:18766/local-ai-studio/` へ転送する。転送時に `X-Forwarded-For` を付ける（Apache の mod_proxy は既定で付ける）。中継はログインコードと OAuth 承認の失敗回数を、このヘッダーの最後のアドレスごとに数える。Apache の例（雛形。自分の環境に合わせる）:

   ```apache
   SSLProxyEngine on
   SSLProxyCACertificateFile /etc/apache2/local-ai-studio/ca.pem
   ProxyPass        /local-ai-studio/ https://studio-pc.local:18766/local-ai-studio/
   ProxyPassReverse /local-ai-studio/ https://studio-pc.local:18766/local-ai-studio/
   ```

5. ルートの `start.bat` で起動する。`remote.public_url` か `remote.proxy_ip` が空のときは中継を起動せず、Studio だけをローカルで動かす。

| 接続項目 | 設定 |
| --- | --- |
| MCP URL | `https://<公開ホスト>/local-ai-studio/mcp` |
| トランスポート | Streamable HTTP |
| 認証ヘッダー | `Authorization: Bearer <クライアント接続用キー>` |
| MCP 接続用キーの保管先 | `runtime/keys/mcp-connection-key.txt` |

## MCP クライアントの再設定

1. クライアントの MCP 設定で、既存の **Local AI Studio** の接続を開く。
2. トランスポートを **Streamable HTTP** にし、URL を `https://<公開ホスト>/local-ai-studio/mcp` に変更する。
3. `Authorization` ヘッダーを `Bearer <MCP 接続用キー>` にする。以前の HTTPS MCP で同じキーを使っていた場合は、そのまま使える。
4. 保存して再接続する。`get_development_health` が利用でき、実行結果のバージョンが稼働版（`0.7.3`）と一致することを確認する。

接続用キーは各 MCP クライアントのシークレット設定から指定する。HTTP に任意の認証ヘッダーを付けられるクライアントで使える。固定キーを送れないクライアント（ChatGPT のカスタムコネクタなど）は、次の節の OAuth で接続する。

## ChatGPT（普通のチャット）からの利用

ChatGPT のカスタムコネクタは固定キーを送れないため、OAuth（認可コード＋PKCE）で接続する。

1. ChatGPT の設定でカスタム MCP（アプリ／コネクタ）を追加し、URL に `https://<公開ホスト>/local-ai-studio/mcp`、認証に **OAuth** を選ぶ。クライアント ID などは空欄でよい（自動登録される）。
2. 承認画面（`https://<公開ホスト>/local-ai-studio/oauth/authorize`）が開くので、**MCP 接続用キー** か **Web UI 接続用キー** を入力して「承認する」を押す。この端末で Web UI にログイン中なら空欄で承認できる。
3. ChatGPT に戻り、ツール一覧に Local AI Studio のツールが出ることを確認する。

- 中継（`oauth_server.py`）が OAuth の設定情報、クライアント登録、承認画面、トークン発行を受け持つ。Apache の設定は変えていない。
- 登録できる戻り先は ChatGPT のもの（`https://chatgpt.com/connector_platform_oauth_redirect` と `https://chatgpt.com/connector/oauth/...`）だけ。
- アクセストークンの有効期間は1時間、リフレッシュトークンは30日。中継を再起動しても有効。
- 同じ送信元からキーの誤りが10分間に10回続くと、その送信元の承認を一時停止する。
- **全トークンの無効化:** `runtime/mcp-gateway/oauth-signing-key.txt` を削除して中継を再起動する（次の起動時に作り直される）。ChatGPT では接続をやり直す。
- Codex や Claude などの固定キー（`Authorization: Bearer <MCP 接続用キー>`）による接続は、これまでどおり使える。

## スマホ・外部ブラウザーでの利用

1. `https://<公開ホスト>/local-ai-studio/` を開く。
2. スマホではメニューボタンを開き、**APIキー設定** を押す。
3. `runtime/keys/web-ui-connection-key.txt` の **Web UI 接続用キー** を入力して保存する。キーを貼り付けられない端末では、代わりに **ログインコード** を入力する。
   - ログイン済みの Web UI（自宅PCの `http://127.0.0.1:8765/`、またはログイン済みの `https://<公開ホスト>/local-ai-studio/`）で「APIキー設定」→「スマホ用ログインコードを表示」を押すと、8桁のコードが出る。
   - ボタンを押すたびに新しいコードが出る。各コードは5分間有効で、1回だけ使える。前に出したコードも期限まで使える。同じ送信元で誤りが10分間に10回続くと、その送信元からの受け付けを10分ほど停止する（全送信元の合計で100回でも停止）。全角数字・空白・ハイフンが混ざっていてもよい。
   - コードは中継（`mcp_gateway.py` と `login_code.py`）が乱数で発行してメモリにだけ保持する（中継を再起動すると消える）。発行には Web UI 接続用キーかログインセッションが必要（`/local-ai-studio/session/code`。無認証は 401）。自宅PCの `http://127.0.0.1:8765/` で押した場合は、Studio の `/api/remote-login-code` が公開 URL 経由で中継に発行を頼む（この API 自体は中継を通さない）。

ユーザ別ログインも使える: 「APIキー設定」でユーザ名とパスワードを入れると、そのユーザのロール（chat=AIチャットのみ、operator=開発+他PC操作、admin=全部）の範囲で中継される。adminでログインしていれば、プロキシ経由でも `/local-ai-studio/remote` の設定変更、開発管理画面の正式反映・git操作ができる。operator/chatと、キー／ログインコードのセッションではプロキシ経由の設定変更・正式反映・git操作はできない（許可ネットワーク直接アクセスのみ）。ユーザ登録はローカル管理のみ（設置PCのCLI `python -m studio.user_auth add`、または許可ネットワーク直接接続のadmin API）で、自己登録は無い。ログインコードの発行とOAuth承認はWeb UIキーかadminのみ。

認証済みのブラウザーには有効期間30日のログインセッションを発行する（キーでもログインコードでもユーザログインでも同じ）。自宅PCの Web UI は、入力した api-key.txt の値をブラウザーに記憶する（「APIキー設定」→「このPCに記憶したキーを消す」で削除）。タブを閉じてもセッションは使える。共有端末では **APIキー設定 → ログアウト** で終了する。開発管理は同じセッションで `https://<公開ホスト>/local-ai-studio/dev` を使える。MCP キーと Web UI キーは別々に管理する。

## MCP の git ツール

MCP から登録済みワークスペースのリポジトリを git で扱える（`workspace` 引数で指定、
省略時は Local AI Studio 自身のリポジトリ）。既定では無効。push・reset・checkout・
amend はできない。詳細は [DEVELOPMENT.md](DEVELOPMENT.md) §9。

| ツール | 内容 |
| --- | --- |
| `git_status` | ブランチと変更ファイルの一覧 |
| `git_log` | 最近のコミット（最大50件） |
| `git_diff` | 未コミットの差分、`staged`、または `commit` 指定のコミット。`offset` / `limit` で分割取得 |
| `git_commit` | `paths` に挙げた変更ファイルだけをコミットする。メッセージの末尾に `Via: Local AI Studio MCP` を付ける |
| `git_fetch` | 設定済み remote を prune 付きで fetch する。remote・ブランチ引数は受け付けない |
| `git_pull` | 現在ブランチの upstream を fast-forward のみで pull する。作業ツリーが完全にクリーンなときだけ実行される |

- `runtime`・`backup`・`ollama`・`.venv`・`.git` 以下、`api-key.txt`、`.env*`、`.sqlite3*`・`.pem`・`.key` などはコミットを拒否する。
- 接続用キーの値を含むファイルはコミットを拒否し、差分や状態の出力ではキーの値を伏せる。
- 他で `git add` 済みのファイルは、`paths` に入れない限りコミットに含めない。
- `paths` / `path` はワークスペースルート相対（`self` なら `local-ai-studio/` 相対で、
  リポジトリルート相対ではない）。状態・差分・ログもワークスペース配下に限定される
  （pull / revert のクリーン判定だけはリポジトリ全体）。
- `development` の `"git_tools"` で全体を、`"allow_git_commit"` でコミットだけ、`"allow_git_pull"` で fetch/pull を有効・無効にする。既定はいずれも `false`。有効にするときは config.local.json に書く（変更後は Studio を再起動）。状態は `get_development_health` の `git_tools_enabled` / `git_commit_enabled` / `git_pull_enabled` で確認できる。

## VS Code / Continue での利用

Continue から OpenAI 互換 API（MCP ではない）を自宅サーバー経由で使う。自宅でも外出先でも同じ設定ファイルを使い、全アプリで共通にする。

| 接続項目 | 設定 |
| --- | --- |
| apiBase | `https://<公開ホスト>/local-ai-studio/ide/auto/v1` |
| apiKey | `runtime/keys/ide-connection-key.txt` の **IDE 接続用キー**（ダウンロードした設定に入っている） |
| 使うチャット | 開いているフォルダの `.continue/rules/local-ai-studio.md` に書いた `LocalAI-Chat: <チャットID>` |

1. **PCごとに1回:** Web UI の「VS Code」→「Continue 設定をダウンロード」で `local-ai-studio.yaml` を取得し、`%USERPROFILE%\.continue\configs\` に置く。Continue の設定切り替えで「Local AI Studio」を選ぶ。
2. **アプリごとに1回:** Web UI でそのアプリ用のチャットを開き、「VS Code」→「ルールファイルをダウンロード」（または「内容をコピー」）。アプリのフォルダに `.continue/rules/local-ai-studio.md` として置く。中身はチャット ID だけなので、アプリのリポジトリに登録してよい。

- Continue は `.continue/rules/` のルールを毎回システムメッセージに入れる。Studio はそこから `LocalAI-Chat:` を読み、そのチャットのプロジェクトルール・要約・参照チャットを使う。ルールファイルが無いフォルダでは、置き方を案内するエラーを返す。
- 設定ファイルの `contextLength` は、Studio が足すシステムプロンプト（最も長いプロジェクトルールを含む）と、Studio と Continue のトークン数の数え方の差（約1.4倍と仮定）を見込んで計算する。プロジェクトルールを大きく増やしたときは設定を取り直す。
- 以前の `/ide/<チャットID>/v1` 形式の設定もそのまま使える。自宅PCの `http://127.0.0.1:8765/ide/<チャットID>/v1` と `api-key.txt` の設定は、自宅サーバーが止まったときの予備として残してよい。
- 自宅PCの `api-key.txt`（Studio 本体のキー）は Continue の設定に入れない。

中継が通すのは `GET .../v1/models` と `POST .../v1/chat/completions` だけで、IDE 接続用キーでは MCP や Web UI の API は使えない。要求本文の上限は Studio と同じ 2 MiB。IDE 接続用キーのファイルが無いときは、この経路だけが無効になり、MCP と Web UI はそのまま動く。

## 接続用キーの一覧

4種類のキーを設置PCの `runtime/keys/` に置く。

| ファイル名 | 用途 |
| --- | --- |
| `web-ui-connection-key.txt` | 自宅サーバー経由の Web UI と開発管理画面 |
| `mcp-connection-key.txt` | 自宅サーバー経由の MCP クライアント |
| `ide-connection-key.txt` | 自宅サーバー経由の VS Code / Continue（OpenAI 互換 API） |
| `studio-local-api-key.txt` | Windows PC の `127.0.0.1:8765` へのローカル接続。Studio が読む `local-ai-studio/api-key.txt` と同じファイル |

## 稼働構成

```text
MCP クライアント・Web ブラウザー・VS Code（Continue）
  → <公開ホスト> のリバースプロキシ（HTTPS の /local-ai-studio/ 配下）
  → <自宅PC>:18766 の中継（TLS。プロキシ側で証明書を検証）
  → 127.0.0.1:8765（Local AI Studio）
```

Apache の `/local-ai-studio/` 配下を LAN 中継へ渡し、Windows 側の中継で MCP、Web UI、IDE（`ide_relay.py`）を振り分ける。この配下の転送先や認証の変更は Windows 側で行える。中継はプロキシの LAN アドレス（`remote.proxy_ip`）と用途別の接続キーを確認してから、Studio 側のキーを付けて転送する。ブラウザーが使う API だけを許可している。

### 公開パスを追加するとき

`local-ai-studio/tools/apache-alias.sh` を Apache サーバーに置くと、`.htaccess` で別名の公開パスを sudo なしで追加・削除できる（`AllowOverride` で RewriteRule と RequestHeader を許可している場合）。正規の `/local-ai-studio/` は Apache 本体の設定で提供する。値はスクリプトと同じフォルダの `alias.conf` か環境変数で渡す。

```sh
# alias.conf
STUDIO_PUBLIC_HOST=<公開ホスト>
STUDIO_GATEWAY=https://<自宅PC>:18766
STUDIO_DOCUMENT_ROOT=/var/www/html
```

```sh
sh apache-alias.sh add studio-alias
sh apache-alias.sh remove studio-alias
```

## Windows の再起動後

プロジェクトルートの `start.bat` で Studio と Web／MCP 中継をまとめて起動する。停止はルートの `stop.bat` を使う。

中継の LAN アドレスはプロキシへのルートから起動時に取得する。証明書と秘密鍵は `runtime/mcp-gateway/tls/`、現在のログは `runtime/mcp-gateway/logs/` に置く。期限は `openssl x509 -in gateway.pem -noout -enddate` で確認できる。

## 疎通確認

認証なしの `/local-ai-studio/mcp` は HTTP 401 を返し、`WWW-Authenticate` で OAuth の設定情報の場所（`/local-ai-studio/mcp/.well-known/oauth-protected-resource`）を示す。認証後の `initialize` は稼働版のサーバー版（`0.7.3`）を返す。`tools/list` で `get_development_health` や `get_development_events` を取得できる。Web UI のトップ画面は表示でき、チャット履歴などの API は Web UI 接続用キーで認証する。IDE 経路は、キーなしの `/local-ai-studio/ide/<チャットID>/v1/models` が HTTP 401、IDE 接続用キー付きで HTTP 200 とモデル一覧を返す。IDE 接続用キーで `/local-ai-studio/mcp` を呼ぶと HTTP 401 になる。
