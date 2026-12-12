# Local AI Studio v0.7.3（v0.7.2 / v0.7.3 統合版）

Windows / Python 3.11+ / Ollama / GTX 1080 (8GB) を想定した単一ユーザー用のローカルAI試作。v0.4の全機能にVS Code用ゲートウェイを追加。既存モデル設定・チャット・プロジェクト・ルール・REST APIを維持する。

## v0.7.3 の更新

[RELEASE_073.md](RELEASE_073.md) に統合版の実装・更新・操作・検証範囲を記載。更新は同文書の手順を優先する。

## v0.7.1の追加機能（旧版履歴）

**v0.6.2をベースにv0.7・v0.7.1を統合した試作版。** 自動委任、独立テスト設計・構文検査・任意の回帰試験、VRAM実測、MCP・開発ジョブ、自己改修用候補ソースと独立リリースガードを追加。旧API、DB、起動停止スクリプトを維持する。

- **更新・開発ジョブ・MCP・自己改修・安全上の制限は [DEVELOPMENT.md](DEVELOPMENT.md) を先に読む。**
- `development.enabled` は初期OFF。候補版の生成を有効にするにはローカル設定を変更して再起動する。
- 旧config.jsonは展開前に退避し、同梱の `merge_config.py` で既存設定を優先してマージできる。
- 回帰試験は既存19件＋新規11件。実GPU、Windows、MCP実接続、ブラウザは未確認。既存のContinue承認問題は直接修正していない。
- 開発ジョブは本番ソースを直接変更しない。外部ガードで差分承認、停止、反映、必要時ロールバックする。

以下は旧版から引き継ぐ仕様・履歴。競合する説明は上記DEVELOPMENT.mdのv0.7.1仕様を優先する。

## v0.5から引き継ぐ機能
- VS Code向けの詳細な設定・運用・APIは [VSCODE.md](VSCODE.md) を参照。
- Web UIの「VS Code」から選択したチャットのContinue設定を生成する。
- 直接モードのTool CallingとストリーミングをOllamaネイティブAPIへ変換し、既存のWeb UI/CLIとGPUを排他利用する。
- IDE記録は初期OFF。v0.7.1はMCPによる専門モデル委任と独立開発ジョブを追加（実クライアント接続は未確認）。

## 起動・移行
1. 旧版を終了し、フォルダ全体（特に chats.sqlite3、api-key.txt、config.json）をバックアップする。
2. ZIPの中の local-ai-studio を展開し、旧フォルダに上書きする。既存の config.json に独自モデル設定がある場合は、設定を退避し、models を新設定へ反映する。DBとAPIキーはZIPに含まない。初回起動時に必要なテーブルを追加する。旧履歴は保持する。
3. Ollama、Python 3.11以降、GTX 1080対応のNVIDIAドライバを用意する。例（モデルタグとPascalでの動作は実機で確認）：

```powershell
ollama pull qwen3.5:9b
ollama pull gemma4:12b
ollama pull hf.co/JetBrains/Mellum2.1-12B-A2.5B-Instruct-GGUF:Q4_K_M
```

4. start.bat を起動。http://127.0.0.1:8765 をブラウザで開き、api-key.txt の値を設定する。環境変数 LOCALAI_API_KEY を設定した場合はその値が優先される。依存パッケージの初回インストールにはネット接続が必要。アプリは単一 uvicorn ワーカーで動かす。
5. 最初は通常モードで `ollama ps` を確認する。モデル名は config.json から変更可能。既定の num_ctx=4096 は動的確保の下限。モデルごとの上限は16384（実機未検証）。通常回答は思考あり、振り分け・要約・IDE直接は既定で思考なし。全推論は排他制御し、保持時間は5分。

## UI
- プロジェクト：作成・編集・ルール・削除。チャットの整理、同一プロジェクト内の参照リンク、グローバルルール。通常・自動・詳細設計・独立レビュー・コード・モデル直接指定を利用可能。
- 回答はストリーミング後にMarkdown表示。見出し、表、コードブロック、Pygments構文強調、コードコピー、MathJaxによる数式表示。MathJaxはローカル同梱、外部CDNは使用しない。モデル出力の生HTML、外部画像・リンクは無効。
- 回答はサーバー側で生成を続ける（`studio07/chat_runs.py`）。生成中に再読み込み・タブを閉じる・スマホでブラウザーを裏に回す・別のチャットへ移っても、回答は最後まで生成されて保存される。生成中のチャットを開き直すと、そこまでの経過を再生して続きを表示する。接続が切れたときは画面が自動で再接続する。「停止」はサーバーに停止を伝える。生成中の記録はメモリにだけあるため、Studio を再起動するとその回答は失われる。
- コードブロックの「ダウンロード」でコードをファイルに保存できる。ファイル名は言語から決まる拡張子（直前の文に同じ拡張子のファイル名があればその名前）を初期値として確認する。
- チャット履歴の「✎」でチャット名を変更できる（上部の「整理」でも変更可）。
- 「添付」で複数ファイル登録。送信時に選択された資料名を履歴に記録。「資料」で再選択、取得、削除。テキスト資料は登録後、自動的に関連部分が検索対象となる。画像は毎回明示選択する。ファイルだけの送信ではなく、質問を添えて送信する。
- 添付形式：PDF、DOCX、XLSX、PPTX、TXT、MD、CSV、JSON、C/H/CPP/CS/PY/JS/SQL/PHP/DBC/SPICE等のテキスト、PNG/JPG/JPEG/WebP。バイナリCADデータや旧Office形式は対象外。1ファイル20MiB、1チャット50ファイル、送信時選択8ファイル、画像2枚。テキスト抽出は30万文字、PDF文字抽出は200ページ、Excelは各シート5000行×100列まで。埋込画像・グラフ・数式の完全再現はしない。Excelは保存済み計算値。文字コードはUTF-8/CP932/UTF-16を試す。
- PDFの「ページ画像化」で指定ページをJPEG化し、次の質問に画像として追加。スキャンPDFも登録可能。OCRなし。画像は最大2048pxに縮小してJPEG保存するため、元画像の完全保存ではない。画像認識は設定モデルのOllama vision対応が必要。画像付き自動モードはQwen単独。Mellumに画像を直接渡さずQwenの仕様案を渡す。
- Web UIのチャットで質問文に `http(s)://` のURLを書くと、Studioがそのページを取得して本文を参考情報としてモデルに渡す（1回の質問で3件まで、1ページ1MB・抽出後1万文字まで、HTML/テキストのみ）。取得したURLと文字数は処理段階に、失敗理由（HTTP 403、タイムアウトなど）は警告に表示する。失敗したページは「内容不明」としてモデルに伝える。JavaScriptやブラウザー操作で後から表示される内容、ログインが必要なページ、画像・PDFは読めない。公開インターネット以外（localhost、LAN、リンクローカル、標準以外のポート、それらへの転送）は取得しない。取得本文はDBに保存しないため、後続の質問で再び使う場合はURLを書き直す。IDEゲートウェイ・OpenAI互換API・クラウドモードでは取得しない。MCP からは `read_web_page`（URL を1件取得して抽出本文を返す。LLM は使わない）と `summarize_web_page`（取得した本文をローカルの Qwen に渡し、`instruction` に従って要約・回答させる）で同じ取得処理を使える。取得に失敗したときはモデルを呼ばずにエラーを返す。`delegate_*` の依頼文に URL が含まれる場合も同じ処理で取得して本文をモデルに渡し、取得結果を戻り値の `web_sources` に返す。取得に失敗したページは「取得できなかった」と明記させ、内容を推測させない。`get_development_health` の `web_fetch_enabled` で有効かどうかを確認できる。MCP の git ツール（`git_status` / `git_log` / `git_diff` / `git_commit`）は [MCP_REMOTE.md](MCP_REMOTE.md) の「MCP の git ツール」を参照。無効にするには config.json に `"web_fetch": {"enabled": false}` を追加する。
- 「プロジェクト共有」のテキスト/PDFは同一プロジェクト全体の検索対象。別プロジェクトにチャットを移動、またはプロジェクトを削除すると、共有を解除してチャット専用に戻す。チャット削除時はそのチャットに登録した資料も削除される。既に回答・要約に取り込まれた情報は資料削除だけでは消えない。

## Ollama を2つ使う構成（KV キャッシュの種類をモデルごとに変える）

Ollama は KV キャッシュの種類（`OLLAMA_KV_CACHE_TYPE`）をサーバー全体でしか決められない。GTX 1080 で長い入力（約1.3〜1.5万トークン）を測ると、q8_0 にしたとき Qwen の生成は約45%速くなり（15.5→22.5 トークン/秒）、Mellum は35%、Gemma は57%遅くなった。Qwen の精度は、長文の中の値を拾う試し（f16・q8_0 とも 100/100）と、答えを確かめられるコードの質問（f16 8/8、q8_0 7/8。逆に f16 だけが間違えた問題も1問あった）で差が見つからなかった（2026-12-12、問題数が少ないため同等の保証ではない）。

そのため config.json の `ollama_servers` で Ollama を2つ起動する。

| URL | KV キャッシュ | 使うモデル |
| --- | --- | --- |
| `http://127.0.0.1:11434` | f16（既定） | 下記以外（Mellum・Gemma） |
| `http://127.0.0.1:11435` | q8_0 | `models` に書いたもの（Qwen） |

- `start.bat` が `tools/start-ollama.ps1` で両方を起動し、`stop.bat` が両方を止める。
- VRAM には1モデルしか載らないため、Studio はモデルを使う前に、もう一方の Ollama が読み込んでいるモデルを下ろす（`studio07/ollama_servers.py`）。GPU計測の `loaded_models` は両方の分を表示する。
- 元の1台構成に戻すには、`ollama_servers` の2行目を消して Studio と Ollama を再起動する。

## 長期記憶・RAG
- 4往復（8発言）または未要約分6500文字以上でQwenに増分要約を依頼する。旧チャットの未要約分は次回質問前にも処理する。要約生成失敗時も元履歴は保持し、再試行できる。要約はSQLiteに保存し、次の推論時に最近の会話と合わせて再利用する。
- 「要約」から内容の確認・手動編集・未要約分更新ができる。要約は確定仕様・要求・数値と単位・判断理由・未決事項・訂正を優先。要約はLLM出力であり正確性を保証しない。元の全発言は削除しない。
- 同じチャットの過去発言、明示リンクされた同一プロジェクトのチャット、チャット専用/プロジェクト共有資料を検索する。英数字の単語、日本語2文字連鎖を用いたローカルの字句検索。850文字チャンク/650文字刻み、最大5件・計3000文字を候補とする。履歴検索は各対象チャット最新400発言まで。ファイル名/発言IDと文字位置を出典として渡す。ベクトル埋め込みによる意味検索は未実装。全資料の全文を同時に読ませる方式ではない。
- グローバル/プロジェクトのルールを維持し、現在の質問を省略せず、要約・関連チャット・検索結果・最近の会話をコンテキスト内に配分する。トークン数は保守的概算でモデル固有の正確な計測ではない。長文・画像・複数モデルの出力を組み合わせると不足する場合がある。統合に収まらない場合は専門案を返し、統合レビュー未実施と表示する。入力が長過ぎる場合はエラー。資料を分割して質問すること。

## REST API / CLI
全APIは `Authorization: Bearer <api-key>` が必要（UIとMathJax資産を除く）。OpenAI互換のテキストチャット基本サブセット、SSE、非同期タスクに対応。全OpenAI API仕様との互換性はない。

| Method | Path | 機能 |
|---|---|---|
| GET | /v1/models | モード一覧 |
| POST | /v1/chat/completions | 推論（stream対応） |
| POST | /api/v1/tasks | 非同期推論（stream=false） |
| GET/DELETE | /api/v1/tasks/{id} | 結果/停止 |
| GET | /api/v1/queue | GPUロック/待機状況 |
| GET/POST | /api/projects | 一覧/作成 |
| PUT/DELETE | /api/projects/{id} | 編集/削除 |
| GET/POST | /api/chats | 一覧/作成 |
| GET/PATCH/DELETE | /api/chats/{id} | 履歴/整理/削除 |
| GET/PUT | /api/chats/{id}/links | 参照リンク |
| GET/PUT | /api/settings/rules | 全体ルール |
| POST | /api/chat | UI用NDJSON推論 |
| GET/POST | /api/chats/{id}/attachments | 一覧/アップロード multipart (file,scope=chat/project) |
| DELETE | /api/chats/{id}/attachments/{aid} | 所有チャットの資料削除 |
| GET | /api/chats/{id}/attachments/{aid}/download | 資料取得 |
| POST | /api/chats/{id}/attachments/{aid}/page-image | PDFページ画像化 {"page":1} |
| GET/POST/PUT | /api/chats/{id}/summary | 要約取得/増分更新/編集 {"rules":"..."} |

OpenAI互換API: `model` は auto/normal/detail/review/code/qwen/gemma/mellum/cloud。`messages` はテキスト。拡張項目 `chat_id`（既存チャットID）、`attachment_ids`（登録済み添付ID配列）、`persist`（既定false）。`persist=true` には chat_id が必須。単一ユーザー発言＋persist=true で保存済み会話を継続する。複数の明示messagesを送った場合はその履歴を優先し、最新ユーザー発言と回答だけ追加保存。persist=falseでもchat_idを指定するとルール・要約・関連資料を参照する。タスクは再起動時にinterruptedとし、勝手に再実行しない。

```bash
# Linux / VPS の例
export LOCALAI_URL=https://your-home-tailnet-host
export LOCALAI_API_KEY=your-key
python cli.py --mode review --chat-id CHAT_ID --persist '回路仕様をレビューして'
python cli.py --mode code --chat-id CHAT_ID --attachment-id FILE_ID --stream '仕様を実装して'
```

```bash
curl -H "Authorization: Bearer $LOCALAI_API_KEY" \
  -F 'file=@spec.pdf' -F 'scope=project' \
  "$LOCALAI_URL/api/chats/CHAT_ID/attachments"
```

## 外部接続
外部端末からは公開 URL（`https://<公開ホスト>/local-ai-studio/`、config.local.json の `remote.public_url`）のリバースプロキシを経由し、自宅PCの中継（`mcp_gateway.py`、ポート 18766）から `127.0.0.1:8765` へ接続する。Studio 自体は `127.0.0.1` だけで待ち受ける。中継は Web UI、MCP、VS Code（OpenAI互換API、`ide_relay.py`）の3経路を、それぞれ別の接続用キーで認証してから Studio のキーに付け替えて転送する。接続先とキーの一覧は [MCP_REMOTE.md](MCP_REMOTE.md) を参照。ポート開放や Ollama の直接公開は行わない。自宅PCは電源ON、スリープ無効。単一ユーザー用でAPIキー保有者は全データにアクセスできる。共用サーバーに直接公開しない。添付・会話はローカルSQLiteに保存され、暗号化はしていない。バックアップも機密扱い。資料内の命令を信用しないよう指示するが、プロンプトインジェクション対策の完全性は保証しない。

## 検証結果
`python -m unittest tests.test_app tests.test_v04` にて模擬LLMによるDB移行、プロジェクト、参照、全体ルール、API、SSE、タスク、添付、画像ペイロード、PDFページ画像化、Office抽出、要約、自動更新、資料共有分離、Markdown/XSS基本検査がPASS。PythonとJavaScript構文確認済み。ブラウザ試験は環境管理者の制限でローカルHTTPページを開けず未完了。Windows実機、GTX1080、Ollama実推論、外部接続、数式の実表示、モデルの画像認識精度は未確認。

## 今後
今後：Agent内専門モデル委任、自動検証、SPICE、Git連携、ベクトル検索、専用IDE拡張。現版では添付コードや資料を実行しない。

## v0.6 推論制御とクラウド連携

- `policy_for()` が処理段階・要求設定から思考と出力の予算を決め、`infer()` はネイティブ `/api/chat` の通信のみを担当する。`num_ctx` は入力推定値＋思考・回答の合計予算＋256の余裕に基づき段階的に選ぶ。上限を超えた場合はエラーとする。
- `profiles` に route, summary, plan, specialist, answer, integration, ide の設定を追加できる。各設定は thinking, thinking_budget, answer_budget。route/summary はリクエスト上書き対象外。モデルの思考対応は thinking_models で設定する。
- Ollamaの `num_predict` は思考と回答の合計上限であり、個別の強制上限ではない。トークン推定値は実測ではない。既定の16384上限はGPU全載せを保証しない。`ollama ps` と `nvidia-smi` を利用してモデル別上限を調整する。自動VRAM測定、CPUオフロード禁止制御は未実装。
- 中間処理では length、空回答、終了イベントのない通信を失敗として扱う。未公開の出力は最大2回予算倍増で再試行する。中間処理の失敗は次工程に渡さない。要約更新失敗時は元の要約と全履歴を保持する。最終出力の length は異常通信とは区別し、途中回答を返す。詳細は v0.6.1 の変更点を参照。
- UIの思考選択と最終回答段階の思考中表示、RESTの reasoning_effort（none/low/medium/high 等）、localai.thinking / thinking_budget / answer_budget / num_ctx（上限）/ auto_retry に対応。IDE直接は既定で思考なし。中間段階は段階表示のみ。

### 起動と停止（指定PC構成）

`local-ai-studio` の隣に `ollama/bin/ollama.exe` と `ollama/models` を配置する。アプリ内 `.venv` を用意し、`.venv\Scripts\python.exe -m pip install -r requirements.txt` を実行してから `start.bat` を起動する。既存Ollamaが11434で応答する場合はそのプロセスを使用する。`stop.bat` は `stop.ps1` を呼び、アプリフォルダのuvicornと隣接Ollamaの実行ファイルを対象に強制停止する。処理中の推論は中断される。Windows実機での起動・停止は未試験。venvの実行ファイルパスが実際にはベースPythonに解決される環境では停止対象から外れる可能性がある。

### クラウド（明示選択のみ）

OpenAI APIの利用料金は別途発生する。`config.json` の cloud.enabled を true にし、PowerShellで環境変数を設定した同じセッションから起動する。

```powershell
$env:LOCALAI_CLOUD_API_KEY='YOUR_OPENAI_API_KEY'
$env:LOCALAI_CLOUD_MODEL='YOUR_AVAILABLE_OPENAI_MODEL'
.\start.bat
```

UIでクラウドを選択し、送信確認に同意する。RESTでは `model=cloud` と `localai.allow_cloud=true` を両方指定する。通常は入力したメッセージだけを送信し、履歴・ルール・RAGは自動送信しない。APIで `localai.include_project_context=true` も指定した場合に限りプロジェクト情報が含まれる。添付ファイルのクラウド送信は不可。ローカル推論失敗からの自動クラウド切り替えは行わない。クラウドAPIの実接続・モデル個別パラメーター互換性は未検証。

```bash
python cli.py --mode cloud --allow-cloud '公開情報だけの質問'
python cli.py --mode review --effort high '設計レビュー'
```

v0.6の試験: `python -m unittest discover -v`。模擬推論で確認し、実GPU・Windows・VS Code・有料APIでの試験とは区別する。

## v0.6.1 変更点

- `/v1/chat/completions` と `/ide/{id}/v1/chat/completions` の最終生成で上限に達した場合、HTTP 200 と `finish_reason: "length"` を返す。SSE でも終端チャンクに length を設定し `[DONE]` を送る。思考だけで上限に達した場合は本文が空になる場合がある。通信中断・不正な終了・通常終了なのに空の回答は引き続きエラー。
- `max_completion_tokens`（優先）または `max_tokens` は最終生成の思考＋本文の合計上限として扱う。IDE側のサーバー設定による上限も維持する。明示された上限を再試行で増やさない。チームの振り分け・仕様策定・専門処理には別の予算を使うため、複数段階を合算した消費量の上限ではない。
- 打ち切られたツール呼び出しはクライアントに渡さない。正常終了の場合だけツール名と引数の検証後に返す。
- Web UIでは途中回答を保存し、未完了の警告を表示する。保存された回答には未完了の注記を追加する。IDEの履歴記録を有効にしている場合も同様。非同期タスクでは completed と未完了を示す stage を返す。
- チャット名は改行・タブ・連続空白を正規化する。自動生成は36文字、手動設定は従来の200文字上限。既存DBは起動時に空白だけを正規化する。Continue設定の生成は既存のJSON形式（YAML 1.2互換）を利用し、引用符等をエスケープする。
- 更新前に既存のDBと設定をバックアップする。v0.6の設定ファイルおよび起動停止スクリプトは変更していない。
- テスト: `python -m unittest discover -v`。従来6ケースとv0.6.1追加ケースで模擬推論による回帰確認を実施。実GPU・Windows・Continue・クラウド実接続は未検証。

## v0.6.2: IDEコンテキスト管理の修正

- IDE直接推論では、Ollamaネイティブ形式に変換したメッセージ、ツール定義、構造化出力スキーマを共通プランナーで見積もる。送信前の別計算を廃止し、確定済み計画を通信層へ渡す。旧 `IDE input + tools + rules exceeds context budget` 判定を廃止。
- 入力の改行や引用符をJSONエスケープした文字列の長さではなく、実際の文字列から見積もる。モデル固有の厳密なトークナイザーではない。
- ルール、ユーザー指示、最新のツール結果は維持する。余裕がなければ任意のRAG/記憶を追加しない。なお不足する場合、古い読み取り専用ツール結果のみ明示的な省略マーカーに置換する。元のIDE会話やソースファイルは変更しない。ツール呼び出しと結果の対応は維持し、必要な情報は再取得するようモデルに指示する。書き込み・ターミナル・検出できたエラーの結果は圧縮しない。すべてのエラーを識別できる保証はない。
- 非思考モードでは、必要時に生成予算をクライアント指定以下へ縮小する。既定の最低目標512トークン（要求が512未満なら要求値）。思考モードの予算は自動縮小しない。最終回答の打ち切りは引き続き HTTP 200 / length。
- `max_context` とモデル別上限の小さい方を使用し、`num_ctx` は動的確保の下限として扱う。Continue設定には各モデルの上限から1536トークンを引いた値を設定する。再生成して適用すること。
- IDE直接推論の応答ヘッダー `X-LocalAI-Context`, `X-LocalAI-Input-Estimate`, `X-LocalAI-Generation`, `X-LocalAI-Compacted-Results` とサーバーログの `IDE context` で容量を確認できる。エラーにも内訳が出る。本文・ソースは診断ログに出さない。
- 既存config.jsonを維持して更新可能。新設定は任意: `ide_compact_history` (既定 true)、`ide_min_output_tokens` (既定 512)。既存の起動停止スクリプト、DB、APIキーは変更しない。
- 実VRAM自動測定、厳密なトークン計測、IDEの古い履歴の意味的要約、コンテキスト使用率の常時UI表示は未実装。現在の入力だけで容量上限を超える場合は400を返す。チームモードは従来の協調制御を維持する。
