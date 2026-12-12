# 設計記録

確定し、実装された設計の正本である。未実装の設計は [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md)、採用しなかった案は [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md)、進め方は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) を参照。

初期記録（2026-12-13）として、現行 v0.7.3 の確定設計を既存コードと既存文書から要約する。各項目に出典を添える。コードと文書で確認できないことは書かない。

## 1. 候補ソース方式（稼働版を書き換えない）

- 開発ジョブは稼働版を直接書き換えず、`.localai-work/JOB_ID/candidate/` に候補ソースを作って編集する。候補版には本番 DB や API キーをコピーしない。
- `manifest.json` に変更対象と元ファイルの SHA-256 を記録し、`changes.diff` に全差分を保存する。編集は投入時点のソースに束縛され、元ファイルが変わっていたら中止する。
- 親ジョブの候補を継承できる（`parent_job_id`）。継承時は元の稼働版と候補版のハッシュを検証し、親候補を反映せずに変更を積み上げられる。候補版の Git 履歴は別リポジトリに保存し、既存 Git や稼働版にコミットしない。
- 正式反映はローカルで一度だけ承認する。独立ガード（`localai-supervisor/release_guard.py`、本体とは別フォルダ）で `approve`（差分確認とハッシュ確定）→ 本番停止後に `promote`（反映）する。反映時に元ファイル・候補ファイルの SHA-256 を確認し、他の編集が入っていたら中止する。全対象をバックアップし、ジャーナル（`promotion.json`）を作ってから置換する。
- 不具合時は本番を停止して `rollback JOB_ID` で戻す。新規ファイルもロールバック可能。ただし OS クラッシュへの完全なトランザクション保証、DB マイグレーションの巻き戻し、自動ヘルスチェックによる無停止切替は未実装。
- MCP から本番反映や任意シェル実行はできない。監督 AI による直接パッチ（patch モード）も候補版のみを更新し、本番ファイルへの直接書き込みではない。

出典: `docs/DEVELOPMENT.md` 4章、`docs/RELEASE_073.md`、`local-ai-studio/studio07/jobs.py`（`run`、`parent`、`checkpoint`）、`local-ai-studio/studio07/integration.py`

## 2. ジョブ状態管理

- ジョブ状態は SQLite の `dev_jobs` テーブルで永続化する。状態は `queued` / `running` / `needs_review` / `failed` / `cancelled` / `interrupted`。段階（stage）とエラー、要求、結果を保持する。
- 同時に複数ジョブを登録しても候補開発処理は順次実行する。キュー上限、段階別制限時間、ストリーム無応答の上限、全体時間制限、GPU ロック、キャンセルを持つ。重複投入防止に `client_request_id` を使う。
- サーバー再起動時は `queued` / `running` のジョブを `interrupted` 扱いにし、自動で再開・再適用しない。再試行は明示的な要求でのみ行い、対象は `failed` / `cancelled` / `interrupted` のジョブに限る。
- 実モデルのイベントを SQLite へ記録し（各ジョブ 1,000 件・全体 20,000 件の直近イベントに制限）、UI・CLI・REST・MCP から状態・履歴・イベント・差分・候補ソースを取得できる。
- 開発計画（workflow）は最大 12 工程を事前定義し、成功した候補を次の工程に継承する。失敗時は事前指定された direct / patch の代替経路を 1 回試行し、それも失敗したら `blocked` と原因を保持する。未指定の権限・ファイル・工程を自動追加しない。

出典: `local-ai-studio/studio07/jobs.py`（`Jobs.__init__`、`list`、`retry`、`run_timed`）、`local-ai-studio/studio07/workflows.py`、`docs/RELEASE_073.md`

## 3. 役割分担

- 外部監督 AI（ChatGPT / Codex / Muse 等）は要件・設計・監査・難問を担当する。
- Qwen は計画、編集対象・修正範囲の選択、原因候補の整理を担当する（role: `planning`、`general`）。
- Gemma は独立した受入テスト条件の作成と差分レビューを担当する（role: `test_design`、`review`、`design`）。
- Mellum はコードの生成と正確な文字列置換を担当する（role: `code`）。コード実行は担当しない。編集は範囲内で一意に一致する置換だけを採用する。
- Python 側が権限・回数・終了状態・推論予算・ロックを制御する。モデルが提示したコマンドは実行しない。
- 実装モードは 3 つ。`auto`（Qwen 計画、Gemma テスト設計、Mellum 実装、必要に応じ Gemma レビュー）、`direct`（監督 AI が plan と acceptance と編集範囲を指定し Mellum へ直接委任）、`patch`（監督 AI が完全一致の置換アンカーまたは新規ファイル全文を指定し候補版のみ更新）。
- 1 ジョブは既存＋新規を合計 8 ファイルまで。対象は相対 POSIX 形式、既存 200KB 以下のテキストソース。ファイル削除・任意コマンド・無制限の自律操作は提供しない。既存回帰試験、設定、DB、API キー、隠しフォルダ、外部へのリンクは編集対象から除外する。
- 検証は Python / JSON の非実行構文検査が基本。候補版の回帰試験実行は `development.allow_host_test_execution` と `LOCALAI_ENABLE_UNSANDBOXED_TESTS=1` の両方が必要で、実行コマンドは `python -m unittest discover -v` 固定。未実施の試験は skipped / partial と表示し、合格とは見なさない。

出典: `docs/DEVELOPMENT.md` 1章・3章・5章、`docs/RELEASE_073.md`、`local-ai-studio/studio07/delegation.py`（`ROLES`、`apply_edits`）、`local-ai-studio/studio07/verification.py`、`local-ai-studio/studio07/test_runner.py`

## 4. MCP 公開範囲

- `/mcp` は `initialize`、`ping`、`tools/list`、`tools/call` を実装した Streamable HTTP の簡易アダプタ。ローカル MCP クライアント用に標準入出力ブリッジ `mcp_bridge.py` を同梱する。
- 公開ツールは大きく次の範囲。専門モデルへの委任（`delegate_planning` / `delegate_code` / `delegate_design` / `delegate_review` / `delegate_test_design`）、開発ジョブの投入・状態・差分・キャンセル・再試行・イベント・候補ソース取得、開発計画（workflow）の投入・一覧・状態・再開・中止、ワークスペースのファイル一覧・ソース読み（ローカルで明示許可した場合のみ）、非実行の構文検査（`verify_code`）、VRAM 状態・履歴・ポリシー・ベンチマーク、開発基盤の健全性（`get_development_health`）、IDE 診断メタデータ。
- MCP から本番反映や任意シェル実行はできない。実行許可（ホスト試験実行など）をリモート API から変更することもできない。
- 認証は Bearer。`/mcp` 専用の別キー（環境変数 `LOCALAI_MCP_API_KEY`）を設定でき、本番 API キーを外部 AI に渡さずに済む。外部接続には認証されたプライベート経路または対応する安全な MCP トンネルを使い、生の Ollama / API を公開しない。
- ローカルの作業履歴をクラウドに自動送信する処理はない。ジョブ結果の確認は接続したクライアント側の責務であり、サーバーが外部 AI の会話を自動再開することはない。

出典: `docs/DEVELOPMENT.md` 6章・7章、`docs/RELEASE_073.md`、`local-ai-studio/studio07/integration.py`（ツール定義と `/mcp` ハンドラ）

## 5. ワークスペース登録方式

- 開発対象は `config.json` の `development.workspaces` に、名前とローカルパスの対応で登録する。未指定なら `self` が自分自身のプロジェクトルートになる。別プロジェクトは、ローカル設定で必要なルートだけを指定して登録する。
- ジョブ投入時はワークスペース名で対象を指定する。未登録の名前、存在しないパス、開発機能が無効な場合はエラーにする。リモートからワークスペースを登録・変更する手段はない。
- ソース一覧・読み取りは `development.allow_source_read` をローカルで明示許可した場合のみ可能。一覧は最大 500 件、読み取りは最大 400 行・24,000 文字。隠しフォルダ、除外対象、シンボリックリンク経由の外部参照は対象外。
- 現行のワークスペースは「この PC 上のローカルパス」であり、別 PC への接続機能ではない。ソースを扱う機能と、実際にコードを実行する機能は分離されていない（候補のテストは `sys.executable` でこの PC 上で実行する）。この分離は設計中の外部プロジェクト開発方式で扱う（[DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md) 参照）。

出典: `docs/DEVELOPMENT.md` 3章、`local-ai-studio/studio07/jobs.py`（`workspace_root`、`workspace_files`、`read_source`）、`local-ai-studio/studio07/test_runner.py`、`local-ai-studio/config.json` の `development`

## 6. ソース構成

- `studio07/` 内でコンテキスト計画、Ollama 転送、IDE 変換、旧互換アダプタ、SQLite 初期化、資料抽出、RAG 検索、Markdown 変換、開発ジョブ、ワークフロー、実測評価、イベント保存、検証、Git 履歴を分離している。`app.py` は既存 API・チャットのオーケストレーションを保持する。既存モジュール名との互換のため、ディレクトリ名は studio07 のままとした。全面リファクタリングはしていない。

出典: `docs/RELEASE_073.md`、`docs/DEVELOPMENT.md` 1章
