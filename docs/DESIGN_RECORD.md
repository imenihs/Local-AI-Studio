# 設計記録

> 役割: 確定し実装された設計と採用理由の正本。**現行仕様の設計記録**。
> 製品原則は [PRODUCT_PRINCIPLES.md](PRODUCT_PRINCIPLES.md) を参照する。
> 実装中のものは [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md) に置き、
> ここへは実装完了後に移す。実機確認は本書では扱わず
> [VERIFICATION.md](VERIFICATION.md) で管理する。文書一覧は [README.md](README.md)。

確定し、実装された設計の正本である。未実装の設計は [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md)、採用しなかった案は [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md)、進め方は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) を参照。

初期記録（2026-12-13）として稼働版 v0.7.3 の確定設計を要約し、その後実装・統合された設計（§7〜§12）を追記してきた。現行稼働版は v0.10.0（2026-12-16 health確認）。各項目に出典を添える。コードと文書で確認できないことは書かない。

## 1. 候補ソース方式（稼働版を書き換えない）

- 開発ジョブは稼働版を直接書き換えず、`.localai-work/JOB_ID/candidate/` に候補ソースを作って編集する。候補版には本番 DB や API キーをコピーしない。
- `manifest.json` に変更対象と元ファイルの SHA-256 を記録し、`changes.diff` に全差分を保存する。編集は投入時点のソースに束縛され、元ファイルが変わっていたら中止する。
- 親ジョブの候補を継承できる（`parent_job_id`）。継承時は元の稼働版と候補版のハッシュを検証し、親候補を反映せずに変更を積み上げられる。候補版の Git 履歴は別リポジトリに保存し、既存 Git や稼働版にコミットしない。
- 正式反映の原則はローカルで一度だけ承認すること。例外として、ローカル設定 `development.allow_auto_promote` を明示有効化した場合に限り、監督 AI 決定的パッチ（§8）の `verification_level` が `none` / `related` の候補は MCP 経由で承認なしに正式反映し、変更ファイルを git commit する（`full` は不可で承認待ちのまま、remote検証との併用も不可）。通常ジョブと `patch` モードは従来どおり `needs_review` で止まる。独立ガード（`localai-supervisor/release_guard.py`、本体とは別フォルダ）で `approve`（差分確認とハッシュ確定）→ 本番停止後に `promote`（反映）する。反映時に元ファイル・候補ファイルの SHA-256 を確認し、他の編集が入っていたら中止する。全対象をバックアップし、ジャーナル（`promotion.json`）を作ってから置換する。
- 不具合時は本番を停止して `rollback JOB_ID` で戻す。新規ファイルもロールバック可能。ただし OS クラッシュへの完全なトランザクション保証、DB マイグレーションの巻き戻し、自動ヘルスチェックによる無停止切替は未実装。
- MCP から任意シェル実行はできない。本番反映は上記 auto_promote の例外（決定的パッチ・`none`/`related`・ローカル設定で明示有効化時のみ）を除き MCP からはできず、監督 AI による直接パッチ（patch モード）も候補版のみを更新する。

出典: `docs/DEVELOPMENT.md` §4、`docs/archive/RELEASE_073.md`、`local-ai-studio/studio/jobs.py`（`run`、`parent`、`checkpoint`）、`local-ai-studio/studio/integration.py`

## 2. ジョブ状態管理

- ジョブ状態は SQLite の `dev_jobs` テーブルで永続化する。状態は `queued` / `running` / `needs_review` / `failed` / `cancelled` / `interrupted`。段階（stage）とエラー、要求、結果を保持する。
- 同時に複数ジョブを登録しても候補開発処理は順次実行する。キュー上限、段階別制限時間、ストリーム無応答の上限、全体時間制限、GPU ロック、キャンセルを持つ。重複投入防止に `client_request_id` を使う。
- サーバー再起動時は `queued` / `running` のジョブを `interrupted` 扱いにし、自動で再開・再適用しない。再試行は明示的な要求でのみ行い、対象は `failed` / `cancelled` / `interrupted` のジョブに限る。
- 実モデルのイベントを SQLite へ記録し（各ジョブ 1,000 件・全体 20,000 件の直近イベントに制限）、UI・CLI・REST・MCP から状態・履歴・イベント・差分・候補ソースを取得できる。
- 開発計画（workflow）は最大 12 工程を事前定義し、成功した候補を次の工程に継承する。失敗時は事前指定された direct / patch の代替経路を 1 回試行し、それも失敗したら `blocked` と原因を保持する。未指定の権限・ファイル・工程を自動追加しない。

出典: `local-ai-studio/studio/jobs.py`（`Jobs.__init__`、`list`、`retry`、`run_timed`）、`local-ai-studio/studio/workflows.py`、`docs/archive/RELEASE_073.md`

## 3. 役割分担

- 外部監督 AI（ChatGPT / Codex / Muse 等）は要件・設計・監査・難問を担当する。
- Qwen は計画、編集対象・修正範囲の選択、原因候補の整理を担当する（role: `planning`、`general`）。
- Gemma は独立した受入テスト条件の作成と差分レビューを担当する（role: `test_design`、`review`、`design`）。
- Mellum はコードの生成と正確な文字列置換を担当する（role: `code`）。コード実行は担当しない。編集は範囲内で一意に一致する置換だけを採用する。
- Python 側が権限・回数・終了状態・推論予算・ロックを制御する。モデルが提示したコマンドは実行しない。
- 実装モードは v0.7.3 時点で 3 つ。`auto`（Qwen 計画、Gemma テスト設計、Mellum 実装、必要に応じ Gemma レビュー）、`direct`（監督 AI が plan と acceptance と編集範囲を指定し Mellum へ直接委任）、`patch`（監督 AI が完全一致の置換アンカーまたは新規ファイル全文を指定し候補版のみ更新）。その後 4 つ目 `deterministic_patch` を追加し実装済みである（§8）。
- 1 ジョブは既存＋新規を合計 8 ファイルまで（決定的パッチのみ §8 の上限）。対象は相対 POSIX 形式、既存 200KB 以下のテキストソース。ファイル削除・任意コマンド・無制限の自律操作は提供しない。既存回帰試験、設定、DB、API キー、隠しフォルダ、外部へのリンクは編集対象から除外する。
- 検証は非実行構文検査（Python / JSON / TOML / XML・SVG）が基本で、他言語は `unavailable` として固定テストプロファイル等に委ねる。候補版の回帰試験実行は `development.allow_host_test_execution` と `LOCALAI_ENABLE_UNSANDBOXED_TESTS=1` の両方が必要で、自己ワークスペースは `python -m unittest discover -v` 固定、外部ワークスペースは固定テストプロファイルのみ（§7）。未実施の試験は skipped / partial と表示し、合格とは見なさない。

出典: `docs/DEVELOPMENT.md` §1・§3・§5、`docs/archive/RELEASE_073.md`、`local-ai-studio/studio/delegation.py`（`ROLES`、`apply_edits`）、`local-ai-studio/studio/verification.py`、`local-ai-studio/studio/test_runner.py`

## 4. MCP 公開範囲

- `/mcp` は `initialize`、`ping`、`tools/list`、`tools/call` を実装した Streamable HTTP の簡易アダプタ。ローカル MCP クライアント用に標準入出力ブリッジ `mcp_bridge.py` を同梱する。
- 公開ツールは大きく次の範囲。専門モデルへの委任（`delegate_planning` / `delegate_code` / `delegate_design` / `delegate_review` / `delegate_test_design`）、開発ジョブの投入・状態・差分・キャンセル・再試行・イベント・候補ソース取得、決定的パッチ（`submit_supervisor_patch`、§8）、開発計画（workflow）の投入・一覧・状態・再開・中止、ワークスペースのファイル一覧・ソース読み（ローカルで明示許可した場合のみ）、非実行の構文検査（`verify_code`）、git ツール（§7）、Web ページ取得・要約（`read_web_page` / `summarize_web_page`）、VRAM 状態・履歴・ポリシー・ベンチマーク、開発基盤の健全性（`get_development_health`）、IDE 診断メタデータ。リモート開発方式 A/C/B のツール（`remote_status`、`ssh_operation` / `ssh_plan`、`agent_submit_operation` / `agent_list_jobs` / `agent_cancel_job`、`github_verify_sha` / `github_exit_status` / `github_create_work_branch` / `github_create_pull_request` / `github_merge_pull_request` / `github_delete_work_branch`）、`studio_status` / `studio_restart`（再起動はローカル設定 `allow_mcp_restart` の明示有効化時のみ）、git の commit / fetch / pull / push（push は `allow_git_push` 明示有効化と `confirm=true` が必要）も実装済みである。A/C/B の実効可否は対象登録とローカル設定に依存し、`get_development_health` で確認する（2026-12-16 時点では ssh/agent/github とも未有効化）。
- MCP から任意シェル実行はできない。本番反映は §1 の auto_promote 例外を除き MCP からはできない。実行許可（ホスト試験実行など）をリモート API から変更することもできない。
- 認証は Bearer。`/mcp` 専用の別キー（環境変数 `LOCALAI_MCP_API_KEY`）を設定でき、本番 API キーを外部 AI に渡さずに済む。外部接続には認証されたプライベート経路または対応する安全な MCP トンネルを使い、生の Ollama / API を公開しない。
- ローカルの作業履歴をクラウドに自動送信する処理はない。ジョブ結果の確認は接続したクライアント側の責務であり、サーバーが外部 AI の会話を自動再開することはない。

出典: `docs/DEVELOPMENT.md` §6・§7、`docs/archive/RELEASE_073.md`、`local-ai-studio/studio/integration.py`（ツール定義と `/mcp` ハンドラ）

## 5. ワークスペース登録方式

- 開発対象は `config.json` の `development.workspaces` に、名前とローカルパスの対応で登録する。未指定なら `self` が自分自身のプロジェクトルートになる。別プロジェクトは、ローカル設定で必要なルートだけを指定して登録する。
- ジョブ投入時はワークスペース名で対象を指定する。未登録の名前、存在しないパス、開発機能が無効な場合はエラーにする。リモートからワークスペースを登録・変更する手段はない。
- ソース一覧・読み取りは `development.allow_source_read` をローカルで明示許可した場合のみ可能。一覧は最大 500 件、読み取りは最大 400 行・24,000 文字。隠しフォルダ、除外対象、シンボリックリンク経由の外部参照は対象外。
- ローカルワークスペースは「この PC 上のローカルパス」である。別 PC 上のプロジェクトへの接続はリモート開発方式 A/C/B で扱い、実装済みである（§10、有効化はローカル設定依存）。

出典: `docs/DEVELOPMENT.md` §3・§9、`local-ai-studio/studio/jobs.py`（`workspace_root`、`workspace_files`、`read_source`）、`local-ai-studio/studio/test_runner.py`、`local-ai-studio/config.json` の `development`

## 6. ソース構成

- `studio/` 内でコンテキスト計画、Ollama 転送、IDE 変換、旧互換アダプタ、SQLite 初期化、資料抽出、RAG 検索、Markdown 変換、開発ジョブ、ワークフロー、実測評価、イベント保存、検証、Git 履歴を分離している。`app.py` は既存 API・チャットのオーケストレーションを保持する。ディレクトリ名は v0.7 由来の `studio07` から `studio` へ改名した（2026-12-13）。互換シムは置かないため、改名前に作られた候補（旧パスを参照する manifest を持つもの）は改名後に正式反映しないこと。全面リファクタリングはしていない。

出典: `docs/archive/RELEASE_073.md`、`docs/DEVELOPMENT.md` §1

## 7. 外部プロジェクト汎用化（実装済み）

- Local AI Studio は自己改修専用ではない。`development.workspaces` に登録した他プロジェクトも同じ候補方式で対象になる。対象プロジェクトの `CLAUDE.md` / `AGENTS.md` / `Agents.md`（ルートと編集対象の親ディレクトリ）を読み、計画・実装・レビューのプロンプトへ注入し、SHA-256 を manifest と結果に記録する。見つからない場合はその旨を明示する。Local AI Studio 専用の文書を対象プロジェクトへ生成せず、指示ファイルは安全原則を上書きできない。
- 編集対象は PHP・TypeScript・SQL・Makefile 等の一般的なテキストソースに対応する（`EXTS` / `SPECIAL_NAMES`）。秘密ファイル等の除外は従来どおり。
- テストは `development.test_profiles` の固定コマンド列（argv 形式、シェル不可）だけを実行でき、ジョブは `test_profile` 名で選択するだけ。実行には二重の明示許可が必要で、プロファイル未設定では skipped と理由を明示する。候補は対象プロジェクトの限定スナップショット（秘密ファイル・DB・.git・シンボリックリンク除外、5000 ファイル/100MB 上限）を使う。
- `delegate_*` も `workspace`（任意で `files`）引数で対象プロジェクトを指定でき、指示ファイルを注入して SHA-256 を結果に記録する。ワークスペース明示時は指示ファイルが取得できない・切り捨てられる・同一ディレクトリで内容が異なる場合に、モデルを呼ばず停止する（ジョブ経路の「見つからない旨を明示して続行」とは異なる）。省略時は従来どおり注入なし。
- git ツールは `workspace` 引数で登録済みワークスペースを指定できる。パスはワークスペースルート相対で、ワークスペースがリポジトリのサブディレクトリ（`self` = `local-ai-studio/`）でも変更検証・秘密スキャン・表示がその基準で統一される（porcelain のリポジトリ相対出力との基準ずれを修正）。`git_fetch` / `git_pull` は `development.allow_git_pull`（初期値 false）の明示許可が必要で、remote・ブランチ・オプション引数を受け付けず、`git_pull` は fast-forward のみ・作業ツリー完全クリーン時のみ。

出典: `docs/DEVELOPMENT.md` §9、`local-ai-studio/studio/project_instructions.py`、`local-ai-studio/studio/jobs.py`、`local-ai-studio/studio/git_tools.py`、`local-ai-studio/tests/test_external_workspace.py`

## 8. 監督 AI 決定的パッチ（実装済み）

- 監督 AI の正確な編集（完全一致アンカー置換／新規ファイル全文）をローカルモデルを介さず候補へ適用し、構文検査と設定済み回帰試験まで回す経路。原則 `needs_review` で止まるが、`allow_auto_promote` 明示有効化時は `verification_level` が `none` / `related` の場合に限り承認なしで正式反映＋git commit する（§1）。`submit_supervisor_patch` または `mode: "deterministic_patch"`。v0.7.3 の `patch` モードとは別経路。
- 有効化は `development.allow_deterministic_patch`（初期値無効）の明示許可制。ファイル数上限は `supervisor_patch_max_files`（初期値 32、1〜64）、1 ファイルの編集は最大 64 件。`local_review: true` は拒否し、結果の `model_used` は `false`。
- `parent_job_id` は `needs_review` 候補に加え、候補が残っている `failed` ジョブも指定できる。基準ずれ時は編集対象を現在の実ソースへ適用（アンカー完全一致 1 回が条件、満たさなければ明示エラー）、編集対象でない継承は落として巻き戻さない。結果は `parent_reconciliation` に記録する。
- ワークフローのステージとしては未対応（単発ジョブのみ）。

出典: `docs/DEVELOPMENT.md` §10、`local-ai-studio/studio/integration.py`、`local-ai-studio/tests/test_deterministic_patch.py`

## 9. タイムアウト・待機・失敗分類とバージョン管理（実装済み）

- Ollama ストリームの無通信タイムアウトを 90 秒に一元化し、モデル状態（GPU 待ち／準備・入力処理／生成中／無応答）と最終活動からの経過を表示する。GPU 待ちをモデル無応答と誤分類しない。
- 失敗原因を `model_idle_timeout` / `step_timeout` / `job_timeout` / `step_error` に分類し、原因と手動復旧の案内を日本語で表示する。自動再試行・再起動後の自動再開はしない。
- バージョンは `studio/version.py` の `APP_VERSION` を唯一の定義とし、変更履歴は `local-ai-studio/CHANGELOG.md` に候補・未リリースを明記して残す。現行稼働版は v0.10.0（2026-12-16 health確認）。

出典: `docs/DEVELOPMENT.md` §11、`local-ai-studio/studio/inference.py`（`MODEL_IDLE_TIMEOUT_SECONDS`）、`local-ai-studio/studio/jobs.py`、`local-ai-studio/studio/version.py`、`local-ai-studio/CHANGELOG.md`

## 10. 外部プロジェクト開発 A（SSH）・C（エージェント）と Web UI 設定（実装済み、2026-12-13）

- 本来の意図は自己改修専用ではなく、指定した他プロジェクトにも `CLAUDE.md` / `AGENTS.md` を読んでそのプロジェクトに合ったコーディング・テスト・実行をすること（2026-12-13 ユーザ指示）。構築順は A（SSH）→ C（エージェント）→ B（GitHub）。B は同日のユーザ判断で一旦保留されたが、その後再開され実装済みである: GitHub 上の SHA 検証・出口状態確認、プロジェクトごとに固定した作業ブランチの作成、プルリクエスト作成・マージ・作業ブランチ削除を固定操作として提供する（main へ直接開発しない）。実効可否はローカル設定での GitHub ソース登録・有効化に依存し、未有効化時は使えない（2026-12-16 healthでは `github_enabled: false`）。
- A/C 共通: 固定操作のみ（SSHは期限切れworktree掃除を含む12種）、任意シェル禁止、既存作業ツリー不変の独立 worktree、基準SHA固定と不一致時の適用拒否、固定テストプロファイルのみ実行、結果は succeeded / failed / refused / not_executed / timeout / cancelled を区別し未実施を成功扱いしない、dry-run計画、監査ログ（秘密は記録しない）。開発ジョブ本体へもSSH/エージェントの固定操作列を組み込み、結果をジョブへ束縛する。
- A: 鍵認証のみ・LAN内限定・厳密ホスト鍵。鍵ファイル不在・権限過大・known_hosts不在は接続前に拒否。apply部分失敗はロールバック、検査プロセスは SIGTERM→SIGKILL で停止確認、cancel は実行中検査のロックを迂回できる。
- C: 外向きHTTPS pollingのみ、受信ポートなし。Agent単位トークン（ハッシュ保存・個別失効）、leaseで二重実行防止（再貸出試行上限あり）、操作ID冪等性、heartbeat途絶検出、再起動後は実行中だった操作を再実行せず unknown 報告、失効後もlease済みジョブの結果記録だけ受け付けて終端化、トークン失効時はpollingを明示停止。
- 監査ログ書込失敗時は実行せず拒否する（fail-closed）。
- C のクライアントは、1000行を超えた時点で既存判断どおりzipappへ移行した（2026-12-13）。ソースは機能分割し、配布物は標準ライブラリのみの `client_agent.pyz` 1ファイル。登録と同時に配置バンドル（設定・install/start/stop/statusスクリプト・README・チェックサム）を生成し、トークンは設定ファイル以外へ出さない。WindowsはJob Objectでプロセスツリーを止め、タスクスケジューラへユーザ権限で常駐登録する。
- Web UI `/remote` で対象PC・接続方式・ジョブ・検証結果・安全実行状態の確認と、SSHターゲット登録・エージェント登録/失効・GitHubソース登録ができる。config手編集は前提にしない（2026-12-13 ユーザ指示）。設定変更は許可ネットワーク（localhost + 192.168.1.0/24 + OpenVPN 10.8.0.0/24）からの直接アクセスのみ。送信元IPは直接接続で判定し X-Forwarded-For は信頼しない。許可範囲自体はローカルconfigでのみ変更でき、保存時はバックアップを作って原子的に書き込む。
- 実機確認の項目は [VERIFICATION.md](VERIFICATION.md) で管理する。

出典: `docs/DEVELOPMENT.md` §12、`local-ai-studio/studio/remote_ops/`、`ssh_executor/`、`remote_agent/`、`agent_server/`、`remote_service.py`、`remote_settings.py`、`agent_bundle.py`、`local-ai-studio/agent/`、`local-ai-studio/static/remote.html`、テスト `test_remote_ssh.py` / `test_ssh_worktree_cleanup.py` / `test_agent.py` / `test_agent_resident_bundle.py` / `test_remote_job_verification.py`

## 11. 指示矛盾検出とデータ所有者分離（実装済み、2026-12-13）

- 指示ファイルの肯定/否定・必須/禁止・数値・形式の決定的な矛盾を機械検出し、ジョブ/delegate/リモート検証はモデル呼び出し・適用前に停止する。同義語や文脈依存の意味的矛盾は検出保証の対象外として明示する。
- チャット/プロジェクト/タスクはユーザ不変IDで所有者を記録し、非adminは自分のデータだけにアクセスできる。他人のIDは404、所有者なし既存データはadmin/共有資格のみ。引き継ぎはローカル管理CLIの明示操作のみで、ユーザ管理のadminプロキシ経由可否は従来どおりローカルのみ。

出典: `local-ai-studio/studio/instruction_conflicts.py`、`project_instructions.py`、`ownership.py`、`user_auth.py`、テスト `test_instruction_conflicts.py` / `test_ownership.py`

## 12. 運用の当たり前品質（2026-12-13 ユーザ指示）

- `start.bat` 実行時にウインドウを開かない（Ollama・uvicorn・MCPゲートウェイとも非表示起動、ログは `runtime/logs`、エラー時だけ原因とログ場所が分かる）。
- ログには日時情報を必須とし追跡可能にする。起動のたびに前回ログを消さない。
- バージョン表記は実態と一致させ、表示側にハードコードしない。`APP_VERSION` を唯一の定義とし UI はサーバ応答から表示する。

出典: `start.bat`、`local-ai-studio/start.bat`、`local-ai-studio/tools/start-studio.ps1`、`start-ollama.ps1`、`local-ai-studio/studio/version.py`

## 旧文書の扱い

- `docs/v07_design.md`（v0.7 初期の機能設計案。`ModelRouter` / `AutoVerifier` / `VRAMManager` 等の未実装案を含む）は、実装が別形で確定し本記録と [DEVELOPMENT.md](DEVELOPMENT.md) に移ったため、2026-12-13 の文書整理で削除した。専門モデル委任・自動検証・VRAM 実測という目標自体は §3・§4 と DEVELOPMENT.md §1・§5・§8 に引き継がれている。
- `docs/RELEASE_073.md` と `docs/verification/` は、旧版記録が現行文書に混ざる状態を解消するため、2026-12-13 に `docs/archive/RELEASE_073.md` と `docs/archive/verification/` へ移動した。RELEASE_073 には `upgrade073.py` による v0.7.3 更新手順など現行文書に取り込まれていない固有情報があり、verification には当時の検証証跡があるため、削除せず旧版記録として保管する。旧版記録は `docs/archive/` 配下にのみ置き、`docs/` 直下は現行文書のみとする。
