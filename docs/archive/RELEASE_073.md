# Local AI Studio v0.7.3（v0.7.2 / v0.7.3 統合版）— 旧版リリース記録

> 役割: 実機稼働版 v0.7.3 の更新手順と当時の仕様の記録。`docs/archive/`
> 配下の**旧版記録**であり、現行文書ではない。
> 現行仕様（外部プロジェクト汎用化・決定的パッチ・git_fetch/git_pull・
> タイムアウト分類・リモート方式 A/C/B を含む作業ツリー候補）は
> [DEVELOPMENT.md](../DEVELOPMENT.md) を正とする。本書と矛盾する場合は
> DEVELOPMENT.md が優先する。文書一覧は [README.md](../README.md)。

## 更新の目的

従来のチャット・RAG・IDE・MCP・候補版生成を維持し、開発ジョブの停止原因を可視化しながら、監督AIの指示で開発を継続できる基盤に更新した。当時の v0.7.1 の開発手順と異なる点は、この文書が優先していた（現在は DEVELOPMENT.md が優先する）。

## 更新方法（既存のWindows環境）

1. 既存の Local AI Studio を停止する。Ollama、MCPトンネル、モデルの再インストールは不要。ZIPを既存フォルダとは別の場所に展開する。
2. 展開した `local-ai-studio` フォルダで PowerShell を開く。次のコマンドは既存フォルダを対象とする。実際の設置先が異なる場合は変更する。

```powershell
$target = 'C:\path\to\Local AI Studio\local-ai-studio'
& "$target\.venv\Scripts\python.exe" .\upgrade073.py --target $target --enable-model-logs --enable-supervisor-patch --update-guard
```

更新前のソース、config.json、SQLite DB、および指定時の独立ガードを隣接バックアップフォルダに保存する。既存のAPIキー、設定値、会話DB、仮想環境、MCPトンネル、Ollamaを保持する。`--enable-model-logs` はローカル推論本文記録、`--enable-supervisor-patch` は認証済み監督AIから候補版への厳密なパッチ投入、`--update-guard` は独立ガード更新の明示的な選択であり、不要なら省略する。本文ログの機密情報マスクは完全ではない。機密情報を扱う場合は本文記録を無効にする。

3. 既存の起動方法で再開する。

```powershell
Set-Location (Split-Path -Parent $target)
& '.\start.bat'
```

4. `http://127.0.0.1:8765/dev` を開く。チャット画面の「開発管理」からも移動できる。以前から使用しているローカルAPIキーで接続する。`development.enabled` と `allow_source_read` は既存値を維持する。旧MCPクライアントにはツール再検出・再接続が必要な場合がある。トンネル認証情報の再作成は不要。

## 開発の実装経路

| モード | 仕様 |
| --- | --- |
| auto | Qwen計画、Gemmaテスト設計、Mellum実装、必要に応じGemmaレビュー。計画・テスト設計がタイムアウトした場合は明示的な代替条件で継続する。 |
| direct | 監督AIが plan と acceptance を指定し、Mellumへ直接委任。大きいファイルには ranges を指定する。既定でローカルレビュー省略、監督AIによる差分監査が必要。 |
| patch | 認証済み監督AIが完全一致の置換アンカー、または新規ファイル全文を指定し、候補版のみを更新。ローカルLLMのJSON生成が失敗する場合の救済経路。作業ツリー候補の決定的パッチ（`deterministic_patch` / `submit_supervisor_patch`、[DEVELOPMENT.md](../DEVELOPMENT.md) §10）とは別経路。 |

どのモードでも既存の対象ファイル制限、候補隔離、ハッシュ検証、構文検査、ローカル承認を維持する。回帰試験のホスト実行は従来どおり `development.allow_host_test_execution` と `LOCALAI_ENABLE_UNSANDBOXED_TESTS=1` の両方が必要。未実施の試験は skipped / partial と表示し、合格とは見なさない。監督AIによる直接パッチは、本番ファイルへの直接書き込みではない。

## 新しい開発管理機能

- 独立画面 `/dev`：履歴検索、ジョブ一覧、段階、役割、実行中のモデル、対象ファイル、途中ログ、終了理由、再試行、タイムアウト、差分、検証、候補Git履歴。
- 実モデルのストリーム由来のイベントをSQLiteへ記録。入力・thinking・回答はローカルの本文ログ許可時のみ有効。トークン数・速度は終了時のOllama計測値と途中概算を区別する。保存は各ジョブ1,000件・全体20,000件の直近イベントに制限し、本文も抜粋する。推論のない直接パッチにはモデル出力がない。
- ジョブの段階別制限時間、ストリーム無応答の上限、全体時間制限、GPUロック、キャンセル、重複投入防止用の `client_request_id`。同時に複数ジョブを登録しても候補開発処理は順次実行。再起動後は中断扱いにし、勝手に再実行しない。
- `parent_job_id` による候補継承。元の稼働版と候補版のハッシュを検証。親候補を反映せずに複数段階の変更を積み上げられる。候補版のGit履歴は別リポジトリに保存し、既存Gitや稼働版にコミットしない。Git未導入ならその旨を表示。
- 開発計画（workflow）：最大12工程を事前定義し、成功した候補を次の工程に継承。失敗時は事前指定された direct / patch の代替経路を1回試行する。未指定の権限・ファイル・工程を自動追加しない。代替経路も失敗した場合は blocked と原因を保持し、再開または修正指示が必要。最終候補の正式反映は従来どおり独立ガードでローカル承認する。
- UI・CLI・REST・MCPから現在のジョブ、履歴、イベント、差分、候補ソース、計画を取得し、必要に応じて中止・再試行する。CLIのポーリング中断はサーバージョブを中止しない。明示的な cancel を使用する。

## MCP / RESTの使い方

従来の `submit_development_job` の goal / files / new_files / workspace は互換。追加項目：mode、plan、acceptance、ranges、patches、local_review、parent_job_id、client_request_id。

直接実装の例（対象ファイルと行範囲は実際のソース取得結果に合わせる）：

```json
{"goal":"sample.pyの戻り値を2にする","files":["sample.py"],"mode":"direct","plan":"value関数のreturnを変更する","acceptance":"value() == 2、元ファイルは不変","ranges":{"sample.py":{"start":1,"end":2}},"local_review":false,"client_request_id":"sample-direct-001"}
```

監督AIパッチの例：

```json
{"goal":"sample.pyの戻り値を2にする","files":["sample.py"],"mode":"patch","plan":"return文のみ置換","acceptance":"value() == 2、元ファイルは不変","patches":{"sample.py":{"edits":[{"old":"return 1","new":"return 2"}]}}}
```

当時の新規MCPツール（その後の追加分は [DEVELOPMENT.md](../DEVELOPMENT.md) §7 参照）：`list_development_jobs`、`get_development_events`、`read_candidate_source`、`retry_development_job`、`get_development_health`、`submit_development_workflow`、`list_development_workflows`、`get_development_workflow`、`resume_development_workflow`、`cancel_development_workflow`、`get_ide_diagnostics`、`get_vram_history`、`get_vram_policy`、`benchmark_vram`。既存の状態取得・差分取得・キャンセルも維持する。MCPから本番反映や任意シェル実行はできない。

RESTは `/api/v1/dev/jobs`、`/api/v1/dev/jobs/{id}`、`/api/v1/dev/jobs/{id}/events`、`/diff`、`/source`、`/retry`、`/api/v1/dev/workflows` と個別状態・再開・中止。APIキーで認証する。CLIは `dev_cli.py health`、`list`、`submit-json request.json --wait`、`events ID`、`diff ID`、`workflow plan.json --wait` 等に対応。

## VRAM最適化

`/api/v1/vram/benchmark` または `benchmark_vram` で明示的に model、num_ctx、kind（short / full）を指定する。shortはロードと短時間生成の測定であり、コンテキスト認証には使用しない。fullは実測トークン数・生成速度・サンプル時の空きVRAM・モデルダイジェスト・GPU UUID・ドライバの一致を条件とする。指定長に十分到達しない、実測情報が取得不能、空きVRAM不足、失敗・期限切れの測定は自動選択に使わない。同一環境の有効なfull結果から最大の許容コンテキストを選ぶ。手動上限を超えない。新しい結果がない場合は従来の手動上限で動く（実測保証なし）。実測ログと適用上限をMCP/REST/画面から確認可能。自動ポリシーは定期的に再評価されるが、GPU負荷試験は勝手に起動しない。GPUメモリは離散サンプリングであり、瞬間ピークの完全保証ではない。

## Continue承認問題への対応

v0.5ではOllamaのOpenAI互換APIを透過していた。v0.6以降はコンテキスト管理のためネイティブAPIとOpenAI形式の相互変換に変更された。差分を確認し、IDEの通信メタデータを保存する診断機能と、明示的なv0.5型OpenAI互換アダプタへの切替を追加した。既定のnative経路は維持する。

A/B比較で使用する場合は、config.jsonの `ide_transport` を `ollama_openai` に設定し、`ide_legacy_context` をOllamaのモデルに明示された `PARAMETER num_ctx` と一致させる。サーバーはPython側のコンテキスト予算と実際の固定設定を照合する。合わなければエラーにして無断変更しない。元に戻すには `ide_transport: "native"` を指定して再起動する。Continueの実機での承認挙動は未検証であり、原因確定・解消済みとは扱わない。クライアントの承認ポリシーを無効化しない。独立開発ジョブはContinueの個別ツール承認に依存しない。

## ソース構成

`studio07/` 内でコンテキスト計画、Ollama転送、IDE変換、旧互換アダプタ、SQLite初期化、資料抽出、RAG検索、Markdown変換、開発ジョブ、ワークフロー、実測評価、イベント保存、検証、Git履歴を分離した。`app.py` は既存API・チャットのオーケストレーションを保持する。既存モジュール名との互換のため、ディレクトリ名は studio07 のままとした。

## 検証・制約

[TEST_RESULTS.txt](verification/TEST_RESULTS.txt)（[verification/README.md](verification/README.md)）を参照。これは v0.7.3 時点の記録であり、作業ツリー候補の検証結果ではない。Windows実機、GTX1080上の3モデル、MCPトンネルの新ツール再検出、Continue実クライアントについては本パッケージ環境から実行できない。候補版の正式反映前に必要な機能・回帰試験を実機で確認すること。新しいログ記録は機密データを完全に除去するものではない。モデル出力の信頼性も保証しない。独立ガードはユーザー承認を必要とする。
