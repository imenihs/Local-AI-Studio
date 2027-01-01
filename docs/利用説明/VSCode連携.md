# VS Code 連携（Continue）

> 役割: VS Code / Continue から Local AI Studio を使うための設計・設定・API の正本。
> **現行仕様**。外部接続（自宅サーバー経由）の手順は [外部接続.md](外部接続.md)、
> チャットと推論は [チャットと推論.md](チャットと推論.md)、開発ジョブ・MCP は [開発ジョブとMCP.md](開発ジョブとMCP.md)、
> 文書一覧は [INDEX.md](../INDEX.md) を参照。
> Continue でコマンドの承認が毎回出る問題は、原因未特定。比較用に旧互換アダプタを残している。
> `config.local.json` の `ide_transport` を `ollama_openai` にし、`ide_legacy_context` を Ollama の
> モデルの `num_ctx` と同じ値にして再起動する（合わなければエラーで止まる）。戻すには `native` にする。

## 設計

VS Code / Continue → Local AI Studioの `/ide/{chat_id}/v1` → Ollama（ローカル）。
Web UI・CLI・既存 `/v1` は従来通り。IDEゲートウェイはチャットIDをURLで固定し、プロジェクトルール、グローバルルール、チャット要約、明示リンクされた同一プロジェクトのチャット、関連資料を参照する。参考にする分は質問の前に付ける（保存する質問には含めない）。IDEが送ったファイル内容やツール履歴は直接モデルに渡す。別プロジェクトは検索しない。認証主体・所有者の参照範囲は [マルチユーザー設計.md](../設計/確定設計/マルチユーザー設計.md) の境界に従う。共有資格での操作と個別ユーザーの認可は区別する。

### 設定手順

1. Studio を `start.bat` で起動する（更新時は既存データと設定をバックアップする）。
2. Web UIで対象プロジェクトを開き、VS Code用のチャット（例：ファームウェア実装）を作る。必要な仕様チャットを右上の「⋯」の「参照」で紐付ける。
3. 対象チャットを開いて右上の「⋯」の「VS Code」を押す。①「Continue 設定をダウンロード」で全アプリ共通の `local-ai-studio.yaml`（接続先 `https://<公開ホスト>/local-ai-studio/ide/auto/v1`、IDE 接続用キー入り）を取得する。PCごとに1回でよい。
4. ②「ルールファイルをダウンロード」で `local-ai-studio.md` を取得し、アプリのフォルダの `.continue/rules/local-ai-studio.md` に置く。Studio はこのファイルの `LocalAI-Chat:` でチャットを選ぶ。アプリごとに1回でよい。中継の認証・経路制限は [外部接続.md](外部接続.md) を参照。
5. 必要なら「Continue の最終回答をこのチャットに保存」をONにして保存する（既定OFF）。これをONにすると入力のコードなどが自宅PCのDBへ保存され得る。
6. `local-ai-studio.yaml` を `%USERPROFILE%\.continue\configs\` に置き、Continue の設定切り替えで「Local AI Studio」を選ぶ。既存の `config.yaml` は変えない。鍵入りのため Git や共有フォルダへ登録しない。
7. ChatモードでQwenを選んで通常の質問を試す。Agentモードは小さなテスト用リポジトリでQwen Agentを選び、読み取り操作から試す。ファイル変更やターミナル実行はContinue側の確認機能を有効にする。Mellum EditはEdit/Apply向け、Gemma ReviewはChat向け。IDE側のツール対応状況によりモード名称や動作は異なる。

## モードと動作

| エイリアス | 動作 | 用途 |
|---|---|---|
| qwen / normal | Qwen直接、Tool Calling / SSE | Agent、仕様・実装計画、通常チャット |
| mellum | Mellum直接 | Edit / Apply、小さな実装・修正 |
| gemma | Gemma直接 | 独立レビューの相談 |
| code | Qwenが計画→`code` 役割のモデル（既定はQwen）が実装→Qwenが統合 | Chatでの仕様からコード生成 |
| review | 既存のQwen / Gemma独立検討→Qwen統合 | Chatでの設計・コードレビュー |
| detail / auto | 既存協調制御 | 詳細検討 / 自動選択 |

Tool Callingを含むリクエストはqwen/normalのみ。Qwen AgentがIDEのツールを呼び、IDEがローカルで実行し、結果をQwenへ返す。サーバーはファイル操作やシェルコマンドを実行しない。Mellumへの自動委任をAgentループ内で行う機能は未実装。コードチームはツールなしのChatに限定する。FIM補完、`/v1/completions`、`/v1/responses`、画像付きIDE入力、強制tool_choice、複数候補n>1は未対応。並列ツール数の強制制御はしない。構造化出力は直接モードでOllamaの対応範囲内。チームモードは従来の生成設定・コンテキスト管理を使うため、IDE指定の細かな生成パラメータやツールの互換性は保証しない。

## IDE向け推論・コンテキスト設定

共通推論・IDE文脈の容量管理と圧縮条件は [チャットと推論.md](チャットと推論.md) の推論制御・IDEコンテキスト管理を正とする。Continue設定の `contextLength` は `studio/ide_api.py` の `continue_context_length()` で、モデル容量・システム文脈・生成予算およびクライアントとのトークン見積もり差を考慮して算出する。ルールやモデル設定変更後は設定を再生成する。`ollama ps` でCPU/GPU配置を確認できる。

## API

すべてBearer認証。`/ide/{chat_id}/v1/models`、`POST /ide/{chat_id}/v1/chat/completions`、`GET/PUT /api/chats/{chat_id}/ide`（`{"record":true}`）。直接モードはネイティブAPIへ変換し、tool_calls、tool_call_id、SSE、finish_reasonをOpenAI形式に変換する。usageの完全互換は未実装。reasoning_effort と localai 設定で思考・予算を指定可能。利用中のOllama版・モデルが対応していることが条件。

IDEの履歴記録をONにした場合、最終テキスト応答と最新ユーザー発言を保存する。ネイティブ直接経路は正常終了に加え、生成上限到達（length）の場合も未完了注記付きで保存する。旧互換Ollama OpenAI経路は stop かつツール呼び出しなしのときだけ保存する。チーム経路は本体completionのpersist処理へ委譲する（現行 `studio/ide_api.py` の `ide_record` と `ide_completion`、直接経路の分岐を静的照合）。同一入力と出力の組は重複保存しない。途中のツール実行や失敗、切断した応答は保存しない。IDEの全履歴をミラーする機能ではない。次のユーザーターンで既存の増分要約条件を確認する。手動要約もWeb UIから可能。資料の検索と要約は参考情報であり、正確性・完全性を保証しない。コードやツール結果を含む入力は送信先の自宅PCに渡るので機密案件では記録の可否を確認する。

### 接続確認（PowerShell）

```powershell
$base='http://127.0.0.1:8765/ide/CHAT_ID/v1'
$headers=@{Authorization='Bearer YOUR_API_KEY'}
Invoke-RestMethod -Uri "$base/models" -Headers $headers
$body=@{model='qwen';messages=@(@{role='user';content='Cで整数の加算関数を書いて'});max_tokens=1024;stream=$false}|ConvertTo-Json -Depth 10
Invoke-RestMethod -Uri "$base/chat/completions" -Headers $headers -Method Post -ContentType 'application/json' -Body $body
```

接続確認では応答の `choices[0].finish_reason` を確認する。`stop` は正常終了、`length` は生成上限到達（HTTP 200、途中回答ありまたは思考のみ）を示す。`max_tokens=256` に変更しても上限到達自体は502にならない。SSEも length と `[DONE]` を返す。思考を含む生成総量に上限が適用され、不完全なツール呼び出しは返さない。

Continue以外のOpenAI互換クライアントにも利用できるが、Cline等の完全互換性は保証しない。ツール呼び出しの機能とモデル自身が正しくツールを選べる能力は別。

## 参考仕様

- Continue設定: https://docs.continue.dev/reference
- Ollama OpenAI互換: https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx
- Ollama設定: https://github.com/ollama/ollama/blob/main/docs/faq.mdx

## 試験

回帰試験は `local-ai-studio/tests/` の unittest（モック Ollama を含む）。
`tests/test_ide_relay.py` で中継の認証・経路制限も試験する。
コード生成結果の実行・検証は利用者の IDE で行うこと。
実機確認の項目・手順・結果は [動作確認.md](../管理/動作確認.md) で管理する。

設定まわりの確認事項:

1. 既存の `config.json` を保持する。`num_ctx` は 4096 を推奨（固定上限ではない）。
   Qwen の 32768 は部分 CPU オフロードになる設定なので速度に注意して利用する。`max_context` は全体上限。
2. 設定変更後は `stop.bat` → `start.bat` で再起動し、VS Code ボタンから Continue
   設定を再生成して適用する。古いエラーのチャットでは、必要なら新しい Agent
   セッションで再開する。古い履歴の元データは削除しない。
3. 起動コンソールの `IDE context` ログで入力推定値、ツール、スキーマ、生成予算、
   選択したコンテキスト、圧縮件数を確認する。HTTP 応答にも診断ヘッダーがある。
4. 最新の読み取り結果やユーザー指示だけで上限を超える場合は、行範囲を指定して
   読むよう指示する。過去の読み取り結果の省略マーカーは再取得を促すものであり、
   ファイルの内容を要約したものではない。

## MCP と独立開発ジョブ

[開発ジョブとMCP.md](開発ジョブとMCP.md) §7 を参照。Continue のモデル設定と既存 IDE
ゲートウェイは維持し、stdio MCP ブリッジや自宅サーバー経由 MCP から専門モデルの
委任ツールを利用できる。ビルド・テスト・ファイル編集の IDE 側操作は既存クライアントの
責務。Continue 側の承認待ち問題は原因未特定で、無条件の承認回避は行わない。
Local AI Studio を独立開発ジョブで使うと Continue による個別編集・コマンド承認を
必要としない。候補版の正式反映にはローカル承認が必要。
