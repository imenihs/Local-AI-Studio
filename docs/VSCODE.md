# v0.7.3 更新事項

[RELEASE_073.md](RELEASE_073.md) の Continue 承認問題への対応を参照。従来の native 経路に加え、固定コンテキストを照合する明示的な旧互換アダプタを追加。Continue 実機の承認挙動は未検証。

# VS Code連携（v0.7.1）

## 設計

VS Code / Continue → Local AI Studioの `/ide/{chat_id}/v1` → Ollama（ローカル）。
Web UI・CLI・既存 `/v1` は従来通り。IDEゲートウェイはチャットIDをURLで固定し、プロジェクトルール、グローバルルール、チャット要約、明示リンクされた同一プロジェクトのチャット、関連資料を参照する。IDEが送ったファイル内容やツール履歴は直接モデルに渡す。別プロジェクトは検索しない。単一ユーザー用なのでAPIキーは全プロジェクトにアクセスでき、マルチユーザーのアクセス制御ではない。

### 設定手順

1. 旧版を終了、既存データと設定をバックアップしてv0.7.1を上書きする。`start.bat`で起動。
2. Web UIで対象プロジェクトを開き、VS Code用のチャット（例：ファームウェア実装）を作る。必要な仕様チャットを「参照」で紐付ける。
3. 対象チャットを開いて上部の「VS Code」を押す。①「Continue 設定をダウンロード」で全アプリ共通の `local-ai-studio.yaml`（接続先 `https://<公開ホスト>/local-ai-studio/ide/auto/v1`、IDE 接続用キー入り）を取得する。PCごとに1回でよい。
4. ②「ルールファイルをダウンロード」で `local-ai-studio.md` を取得し、アプリのフォルダの `.continue/rules/local-ai-studio.md` に置く。Studio はこのファイルの `LocalAI-Chat:` でチャットを選ぶ。アプリごとに1回でよい。詳細は [MCP_REMOTE.md](MCP_REMOTE.md) の「VS Code / Continue での利用」。
5. 必要なら「Continue の最終回答をこのチャットに保存」をONにして保存する（既定OFF）。これをONにすると入力のコードなどが自宅PCのDBへ保存され得る。
6. `local-ai-studio.yaml` を `%USERPROFILE%\.continue\configs\` に置き、Continue の設定切り替えで「Local AI Studio」を選ぶ。既存の `config.yaml` は変えない。鍵入りのため Git や共有フォルダへ登録しない。
7. ChatモードでQwenを選んで通常の質問を試す。Agentモードは小さなテスト用リポジトリでQwen Agentを選び、読み取り操作から試す。ファイル変更やターミナル実行はContinue側の確認機能を有効にする。Mellum EditはEdit/Apply向け、Gemma ReviewはChat向け。IDE側のツール対応状況によりモード名称や動作は異なる。

## モードと動作

| エイリアス | 動作 | 用途 |
|---|---|---|
| qwen / normal | Qwen直接、Tool Calling / SSE | Agent、仕様・実装計画、通常チャット |
| mellum | Mellum直接 | Edit / Apply、小さな実装・修正 |
| gemma | Gemma直接 | 独立レビューの相談 |
| code | 既存のQwen→Mellum→Qwen協調 | Chatでの仕様からコード生成 |
| review | 既存のQwen / Gemma独立検討→Qwen統合 | Chatでの設計・コードレビュー |
| detail / auto | 既存協調制御 | 詳細検討 / 自動選択 |

Tool Callingを含むリクエストはqwen/normalのみ。Qwen AgentがIDEのツールを呼び、IDEがローカルで実行し、結果をQwenへ返す。サーバーはファイル操作やシェルコマンドを実行しない。Mellumへの自動委任をAgentループ内で行う機能は未実装。コードチームはツールなしのChatに限定する。設定例のEdit/Applyでコードの生成・変更が利用できるかはContinue実機で確認すること。FIM補完、`/v1/completions`、`/v1/responses`、画像付きIDE入力、強制tool_choice、複数候補n>1は未対応。並列ツール数の強制制御はしない。構造化出力は直接モードでOllamaの対応範囲内。チームモードは従来の生成設定・コンテキスト管理を使うため、IDE指定の細かな生成パラメータやツールの互換性は保証しない。

## GTX 1080向け設定

v0.6ではネイティブOllama `/api/chat` へ変換して、要求ごとに `num_ctx` と `num_predict` を設定する。4096は下限、モデル別上限は既定16384（未実測）。IDE直接は既定で思考なし。入力・ツール定義・思考と回答予算・ルールを見積もる。v0.6.2では直接推論時に共通プランナーを使用し、任意の記憶を削減、必要なら古い読み取り結果を明示的に省略し再取得を促す。現在の入力や最新のソースを黙って切り詰めない。非思考モードの生成予算は必要に応じて縮小する。`ollama ps` でCPU/GPU配置を確認し、config.jsonのmodel_context_limitsを調整する。全モードは共通GPU排他ロックを使用し、モデル保持時間は5分。

## API

すべてBearer認証。`/ide/{chat_id}/v1/models`、`POST /ide/{chat_id}/v1/chat/completions`、`GET/PUT /api/chats/{chat_id}/ide`（`{"record":true}`）。直接モードはネイティブAPIへ変換し、tool_calls、tool_call_id、SSE、finish_reasonをOpenAI形式に変換する。usageの完全互換は未実装。reasoning_effort と localai 設定で思考・予算を指定可能。利用中のOllama版・モデルが対応していることが条件。

最終的なテキスト応答のfinish_reasonがstopの場合だけ、記録ONのチャットに最新のユーザー発言と回答を保存する。同一入力と出力の組は重複保存しない。途中のツール実行や失敗、切断した応答は保存しない。IDEの全履歴をミラーする機能ではない。次のユーザーターンで既存の増分要約条件を確認する。手動要約もWeb UIから可能。資料の検索と要約は参考情報であり、正確性・完全性を保証しない。コードやツール結果を含む入力は送信先の自宅PCに渡るので機密案件では記録の可否を確認する。

### 接続確認（PowerShell）

```powershell
$base='http://127.0.0.1:8765/ide/CHAT_ID/v1'
$headers=@{Authorization='Bearer YOUR_API_KEY'}
Invoke-RestMethod -Uri "$base/models" -Headers $headers
$body=@{model='qwen';messages=@(@{role='user';content='Cで整数の加算関数を書いて'});max_tokens=1024;stream=$false}|ConvertTo-Json -Depth 10
Invoke-RestMethod -Uri "$base/chat/completions" -Headers $headers -Method Post -ContentType 'application/json' -Body $body
```

接続確認では応答の `choices[0].finish_reason` を確認する。`stop` は正常終了、`length` は生成上限到達（HTTP 200、途中回答ありまたは思考のみ）を示す。`max_tokens=256` に変更しても上限到達自体は502にならない。SSEも length と `[DONE]` を返す。思考を含む生成総量に上限が適用され、不完全なツール呼び出しは返さない。

Continue以外のOpenAI互換クライアントにも利用できるが、Cline等の完全互換性は未確認。ツール呼び出しの機能とモデル自身が正しくツールを選べる能力は別。実機では小さなファイル読取→編集→ビルドを段階的に確認する。

## 参考仕様

- Continue設定: https://docs.continue.dev/reference
- Ollama OpenAI互換: https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx
- Ollama設定: https://github.com/ollama/ollama/blob/main/docs/faq.mdx

## 試験

`python -m unittest -v`。v0.1 DB移行、既存v0.4機能、IDEゲートウェイをモックOllamaで確認。実GPU、実際のContinue/ClineによるTool Calling、実モデルの性能は未確認。外部接続は自宅サーバー経由の `/models` と `chat/completions`（SSE）の疎通を curl で確認済み（2026-12-12、`tests/test_ide_relay.py` で中継の認証・経路制限も試験）。コード生成結果の実行・検証は利用者のIDEで行うこと。

検証環境ではChromiumのlocalhost遷移が管理ポリシーにより拒否されたため、実ブラウザ上の設定保存・ダウンロード試験は未完了。JavaScript構文検査と対応APIの試験は成功。

## v0.6.2 更新時の確認

1. 既存の `config.json` を保持する。`num_ctx` は4096を推奨（固定上限ではない）。Qwenの32768はすでに実機で部分CPUオフロードが確認された設定なので速度を確認して利用する。`max_context` は全体上限。
2. `stop.bat` → `start.bat` で再起動。Web UIの版がv0.7.1になっていることを確認。
3. VS CodeボタンからContinue設定を再生成し適用する。古いエラーのチャットでは、必要なら新しいAgentセッションで再開する。古い履歴の元データは削除しない。
4. 起動コンソールの `IDE context` ログで入力推定値、ツール、スキーマ、生成予算、選択したコンテキスト、圧縮件数を確認する。HTTP応答にも診断ヘッダーがある。
5. 最新の読み取り結果やユーザー指示だけで上限を超える場合は、行範囲を指定して読むよう指示する。過去の読み取り結果の省略マーカーは再取得を促すものであり、ファイルの内容を要約したものではない。

今回の試験は模擬Ollamaを使った19件のテスト（従来13件、新規6件）。982行相当のコードを含む要求、古い読み取り結果の省略、最新結果の保持、ツールID不整合、スキーマ予算、生成予算縮小、SSE診断ヘッダーを確認。実際のエラー時のContinueリクエストそのものは未取得。GTX 1080・Continue実接続は未確認。

## v0.7.1: MCPと独立開発ジョブ

[DEVELOPMENT.md](DEVELOPMENT.md) の第7章を参照。Continueのモデル設定と既存IDEゲートウェイは維持し、stdio MCPブリッジから専門モデルの委任ツールを利用できる構成を追加した。ビルド・テスト・ファイル編集のIDE側操作は既存クライアントの責務。MCPの実クライアント接続は未確認。Continue側の承認待ち問題は原因未特定で、無条件の承認回避は行わない。Local AI Studioを独立開発ジョブで使うとContinueによる個別編集・コマンド承認を必要としない。候補版の正式反映にはローカル承認が必要。
