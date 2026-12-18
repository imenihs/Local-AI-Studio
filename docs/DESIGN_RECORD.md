# 確定詳細設計（設計記録）

> 役割: 確定した詳細設計と採用理由・受入条件の正本。設計が確定した時点で同じ設計IDでドラフトから移動し、実装完了を待たない。
> 製品原則は [PRODUCT_PRINCIPLES.md](PRODUCT_PRINCIPLES.md)、ドラフトは [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md)、却下設計は [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) を参照。
> 実装の状態は [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)、動作確認は [VERIFICATION.md](VERIFICATION.md) で別に管理する。
> 既存の実装済み設計・節番号・出典は保持する。採番・移行は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) に従う。

初期記録（2026-12-13）は v0.7.3 時点、§7〜§12はその後の設計記録。v0.10.0 は2026-12-16の当時のhealth確認であり、現行版を示さない。各項目に出典を添える。コードと文書で確認できないことは書かない。

## 1. 候補ソース方式（稼働版を書き換えない）

**設計ID: A**

- 開発ジョブは稼働版を直接書き換えず、`.localai-work/JOB_ID/candidate/` に候補ソースを作って編集する。候補版には本番 DB や API キーをコピーしない。
- `manifest.json` に変更対象と元ファイルの SHA-256 を記録し、`changes.diff` に全差分を保存する。編集は投入時点のソースに束縛され、元ファイルが変わっていたら中止する。
- 親ジョブの候補を継承できる（`parent_job_id`）。継承時は元の稼働版と候補版のハッシュを検証し、親候補を反映せずに変更を積み上げられる。候補版の Git 履歴は別リポジトリに保存し、既存 Git や稼働版にコミットしない。
- 正式反映の原則はローカルで一度だけ承認すること。例外として、ローカル設定 `development.allow_auto_promote` を明示有効化した場合に限り、監督 AI 決定的パッチ（§8）の `verification_level` が `none` / `related` の候補は MCP 経由で承認なしに正式反映し、変更ファイルを git commit する（`full` は不可で承認待ちのまま、remote検証との併用も不可）。通常ジョブと `patch` モードは従来どおり `needs_review` で止まる。独立ガード（`localai-supervisor/release_guard.py`、本体とは別フォルダ）で `approve`（差分確認とハッシュ確定）→ 本番停止後に `promote`（反映）する。反映時に元ファイル・候補ファイルの SHA-256 を確認し、他の編集が入っていたら中止する。全対象をバックアップし、ジャーナル（`promotion.json`）を作ってから置換する。
- 不具合時は本番を停止して `rollback JOB_ID` で戻す。新規ファイルもロールバック可能。ただし OS クラッシュへの完全なトランザクション保証、DB マイグレーションの巻き戻し、自動ヘルスチェックによる無停止切替は未実装。
- MCP から任意シェル実行はできない。本番反映は上記 auto_promote の例外（決定的パッチ・`none`/`related`・ローカル設定で明示有効化時のみ）を除き MCP からはできず、監督 AI による直接パッチ（patch モード）も候補版のみを更新する。

出典: `docs/DEVELOPMENT.md` §4、`docs/archive/RELEASE_073.md`、`local-ai-studio/studio/jobs.py`（`run`、`parent`、`checkpoint`）、`local-ai-studio/studio/integration.py`

## 2. ジョブ状態管理

**設計ID: B**

- ジョブ状態は SQLite の `dev_jobs` テーブルで永続化する。状態は `queued` / `running` / `needs_review` / `failed` / `cancelled` / `interrupted`。段階（stage）とエラー、要求、結果を保持する。
- 同時に複数ジョブを登録しても候補開発処理は順次実行する。キュー上限、段階別制限時間、ストリーム無応答の上限、全体時間制限、GPU ロック、キャンセルを持つ。重複投入防止に `client_request_id` を使う。
- サーバー再起動時は `queued` / `running` のジョブを `interrupted` 扱いにし、自動で再開・再適用しない。再試行は明示的な要求でのみ行い、対象は `failed` / `cancelled` / `interrupted` のジョブに限る。
- 実モデルのイベントを SQLite へ記録し（各ジョブ 1,000 件・全体 20,000 件の直近イベントに制限）、UI・CLI・REST・MCP から状態・履歴・イベント・差分・候補ソースを取得できる。
- 開発計画（workflow）は最大 12 工程を事前定義し、成功した候補を次の工程に継承する。失敗時は事前指定された direct / patch の代替経路を 1 回試行し、それも失敗したら `blocked` と原因を保持する。未指定の権限・ファイル・工程を自動追加しない。

出典: `local-ai-studio/studio/jobs.py`（`Jobs.__init__`、`list`、`retry`、`run_timed`）、`local-ai-studio/studio/workflows.py`、`docs/archive/RELEASE_073.md`

## 3. 役割分担

**設計ID: C**

- 外部監督 AI（ChatGPT / Codex / Muse 等）は要件・設計・監査・難問を担当する。
- Qwen は計画、編集対象・修正範囲の選択、原因候補の整理を担当する（role: `planning`、`general`）。
- Gemma は独立した受入テスト条件の作成と差分レビューを担当する（role: `test_design`、`review`、`design`）。
- Mellum はコードの生成と正確な文字列置換を担当する（role: `code`）。コード実行は担当しない。編集は範囲内で一意に一致する置換だけを採用する。
- Python 側が権限・回数・終了状態・推論予算・ロックを制御する。モデルが提示したコマンドは実行しない。
- 実装モードは v0.7.3 時点で 3 つ。`auto`（Qwen 計画、Gemma テスト設計、Mellum 実装、必要に応じ Gemma レビュー）、`direct`（監督 AI が plan と acceptance と編集範囲を指定し Mellum へ直接委任）、`patch`（監督 AI が完全一致の置換アンカーまたは新規ファイル全文を指定し候補版のみ更新）。その後 4 つ目 `deterministic_patch` を追加し実装済みである（§8）。
- 1 ジョブは既存＋新規を合計 8 ファイルまで（決定的パッチのみ §8 の上限）。対象は相対 POSIX 形式、サイズ境界は設計ID Vを参照する。ファイル削除・任意コマンド・無制限の自律操作は提供しない。既存回帰試験、設定、DB、API キー、隠しフォルダ、外部へのリンクは編集対象から除外する。
- 検証は非実行構文検査（Python / JSON / TOML / XML・SVG）が基本で、他言語は `unavailable` として固定テストプロファイル等に委ねる。候補版の回帰試験実行は `development.allow_host_test_execution` と `LOCALAI_ENABLE_UNSANDBOXED_TESTS=1` の両方が必要で、自己ワークスペースは `python -m unittest discover -v` 固定、外部ワークスペースは固定テストプロファイルのみ（§7）。未実施の試験は skipped / partial と表示し、合格とは見なさない。

出典: `docs/DEVELOPMENT.md` §1・§3・§5、`docs/archive/RELEASE_073.md`、`local-ai-studio/studio/delegation.py`（`ROLES`、`apply_edits`）、`local-ai-studio/studio/verification.py`、`local-ai-studio/studio/test_runner.py`

## 4. MCP 公開範囲

**設計ID: D**

- `/mcp` は `initialize`、`ping`、`tools/list`、`tools/call` を実装した Streamable HTTP の簡易アダプタ。ローカル MCP クライアント用に標準入出力ブリッジ `mcp_bridge.py` を同梱する。
- MCP公開操作の詳細は [DEVELOPMENT.md](DEVELOPMENT.md) のMCP・Git・リモート開発操作を参照する。実際に公開されるツール名・引数は `tools/list` と実行環境の権限を正とする。チャット・Web UIのgit操作やGitHub固定出口操作を通常のMCP gitツールと混同しない。
- MCP から任意シェル実行はできない。本番反映は §1 の auto_promote 例外を除き MCP からはできない。実行許可（ホスト試験実行など）をリモート API から変更することもできない。
- 認証は Bearer。`/mcp` 専用の別キー（環境変数 `LOCALAI_MCP_API_KEY`）を設定でき、本番 API キーを外部 AI に渡さずに済む。外部接続には認証されたプライベート経路または対応する安全な MCP トンネルを使い、生の Ollama / API を公開しない。
- ローカルの作業履歴をクラウドに自動送信する処理はない。ジョブ結果の確認は接続したクライアント側の責務であり、サーバーが外部 AI の会話を自動再開することはない。

出典: `docs/DEVELOPMENT.md` §6・§7、`docs/archive/RELEASE_073.md`、`local-ai-studio/studio/integration.py`（ツール定義と `/mcp` ハンドラ）

## 5. ワークスペース登録方式

**設計ID: E**

- 開発対象はローカル設定の `development.workspaces` に名前とローカルパスの対応で登録する。`self` はアプリディレクトリ（local-ai-studio/）、`project` はその親のプロジェクトルート。別プロジェクトは必要なルートだけを指定する。設定の保存規約は DEVELOPMENT_PROCESS.md。
- ジョブ投入時はワークスペース名で対象を指定する。未登録の名前、存在しないパス、開発機能が無効な場合はエラーにする。リモートからワークスペースを登録・変更する手段はない。
- ソース一覧・読み取りは `development.allow_source_read` をローカルで明示許可した場合のみ可能。一覧は最大 500 件、読み取りは最大 400 行・24,000 文字。隠しフォルダ、除外対象、シンボリックリンク経由の外部参照は対象外。
- ローカルワークスペースは「この PC 上のローカルパス」である。別 PC 上のプロジェクトへの接続はリモート開発方式 A/C/B で扱い、実装済みである（§10、有効化はローカル設定依存）。

出典: `docs/DEVELOPMENT.md` §3・§9、`local-ai-studio/studio/jobs.py`（`workspace_root`、`workspace_files`、`read_source`）、`local-ai-studio/studio/test_runner.py`、`local-ai-studio/config.json` の `development`

## 6. ソース構成

**設計ID: F**

- `studio/` 内でコンテキスト計画、Ollama 転送、IDE 変換、旧互換アダプタ、SQLite 初期化、資料抽出、RAG 検索、Markdown 変換、開発ジョブ、ワークフロー、実測評価、イベント保存、検証、Git 履歴を分離している。`app.py` は既存 API・チャットのオーケストレーションを保持する。ディレクトリ名は v0.7 由来の `studio07` から `studio` へ改名した（2026-12-13）。互換シムは置かないため、改名前に作られた候補（旧パスを参照する manifest を持つもの）は改名後に正式反映しないこと。全面リファクタリングはしていない。

出典: `docs/archive/RELEASE_073.md`、`docs/DEVELOPMENT.md` §1

## 7. 外部プロジェクト汎用化（実装済み）

**設計ID: G**

- Local AI Studio は自己改修専用ではない。`development.workspaces` に登録した他プロジェクトも同じ候補方式で対象になる。対象プロジェクトの `CLAUDE.md` / `AGENTS.md` / `Agents.md`（ルートと編集対象の親ディレクトリ）を読み、計画・実装・レビューのプロンプトへ注入し、SHA-256 を manifest と結果に記録する。見つからない場合はその旨を明示する。Local AI Studio 専用の文書を対象プロジェクトへ生成せず、指示ファイルは安全原則を上書きできない。
- 編集対象は PHP・TypeScript・SQL・Makefile 等の一般的なテキストソースに対応する（`EXTS` / `SPECIAL_NAMES`）。秘密ファイル等の除外は従来どおり。
- テストは `development.test_profiles` の固定コマンド列（argv 形式、シェル不可）だけを実行でき、ジョブは `test_profile` 名で選択するだけ。実行には二重の明示許可が必要で、プロファイル未設定では skipped と理由を明示する。候補は対象プロジェクトの限定スナップショット（秘密ファイル・DB・.git・シンボリックリンク除外、5000 ファイル/100MB 上限）を使う。
- `delegate_*` も `workspace`（任意で `files`）引数で対象プロジェクトを指定でき、指示ファイルを注入して SHA-256 を結果に記録する。ワークスペース明示時は指示ファイルが取得できない・切り捨てられる・同一ディレクトリで内容が異なる場合に、モデルを呼ばず停止する（ジョブ経路の「見つからない旨を明示して続行」とは異なる）。省略時は従来どおり注入なし。
- git ツールは `workspace` 引数で登録済みワークスペースを指定できる。パスはワークスペースルート相対で、ワークスペースがリポジトリのサブディレクトリ（`self` = `local-ai-studio/`）でも変更検証・秘密スキャン・表示がその基準で統一される（porcelain のリポジトリ相対出力との基準ずれを修正）。`git_fetch` / `git_pull` は `development.allow_git_pull`（初期値 false）の明示許可が必要で、remote・ブランチ・オプション引数を受け付けず、`git_pull` は fast-forward のみ・作業ツリー完全クリーン時のみ。

出典: `docs/DEVELOPMENT.md` §9、`local-ai-studio/studio/project_instructions.py`、`local-ai-studio/studio/jobs.py`、`local-ai-studio/studio/git_tools.py`、`local-ai-studio/tests/test_external_workspace.py`

## 8. 監督 AI 決定的パッチ（実装済み）

**設計ID: H**

- 監督 AI の正確な編集（完全一致アンカー置換／新規ファイル全文）をローカルモデルを介さず候補へ適用し、構文検査と設定済み回帰試験まで回す経路。正式反映の原則と例外は§1（設計ID A）を参照する。`submit_supervisor_patch` または `mode: "deterministic_patch"`。v0.7.3 の `patch` モードとは別経路。
- 有効化は `development.allow_deterministic_patch`（初期値無効）の明示許可制。ファイル数上限は `supervisor_patch_max_files`（初期値 32、1〜64）、1 ファイルの編集は最大 64 件。`local_review: true` は拒否し、結果の `model_used` は `false`。
- `parent_job_id` は `needs_review` 候補に加え、候補が残っている `failed` ジョブも指定できる。基準ずれ時は編集対象を現在の実ソースへ適用（アンカー完全一致 1 回が条件、満たさなければ明示エラー）、編集対象でない継承は落として巻き戻さない。結果は `parent_reconciliation` に記録する。
- ワークフローのステージとしては未対応（単発ジョブのみ）。

出典: `docs/DEVELOPMENT.md` §10、`local-ai-studio/studio/integration.py`、`local-ai-studio/tests/test_deterministic_patch.py`

## 9. タイムアウト・待機・失敗分類とバージョン管理（実装済み）

**設計ID: I**

- Ollama ストリームの無通信タイムアウトを 90 秒に一元化し、モデル状態（GPU 待ち／準備・入力処理／生成中／無応答）と最終活動からの経過を表示する。GPU 待ちをモデル無応答と誤分類しない。
- 失敗原因を `model_idle_timeout` / `step_timeout` / `job_timeout` / `step_error` に分類し、原因と手動復旧の案内を日本語で表示する。自動再試行・再起動後の自動再開はしない。
- バージョンは `studio/version.py` の `APP_VERSION` を唯一の定義とし、変更履歴は `local-ai-studio/CHANGELOG.md` に候補・未リリースを明記して残す。稼働版は状態取得で確認する。

出典: `docs/DEVELOPMENT.md` §11、`local-ai-studio/studio/inference.py`（`MODEL_IDLE_TIMEOUT_SECONDS`）、`local-ai-studio/studio/jobs.py`、`local-ai-studio/studio/version.py`、`local-ai-studio/CHANGELOG.md`

## 10. 外部プロジェクト開発 A（SSH）・C（エージェント）と Web UI 設定（実装済み、2026-12-13）

**設計ID: J**

- 詳細設計は [REMOTE_DEVELOPMENT_DESIGN.md](REMOTE_DEVELOPMENT_DESIGN.md)（確定時の契約・配布方式を含む）、出口は§15。設定保存の操作仕様は [DEVELOPMENT.md](DEVELOPMENT.md) §12、認可は [MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md)。実装状況は IMPLEMENTATION_STATUS.md、実機確認は VERIFICATION.md。

出典: `docs/DEVELOPMENT.md` §12、`local-ai-studio/studio/remote_ops/`、`ssh_executor/`、`remote_agent/`、`agent_server/`、`remote_service.py`、`remote_settings.py`、`agent_bundle.py`、`local-ai-studio/agent/`、`local-ai-studio/static/remote.html`、テスト `test_remote_ssh.py` / `test_ssh_worktree_cleanup.py` / `test_agent.py` / `test_agent_resident_bundle.py` / `test_remote_job_verification.py`

## 11. 指示矛盾検出とデータ所有者分離（実装済み、2026-12-13）

**設計ID: K**

- 指示ファイルの肯定/否定・必須/禁止・数値・形式の決定的な矛盾を機械検出し、ジョブ/delegate/リモート検証はモデル呼び出し・適用前に停止する。同義語や文脈依存の意味的矛盾は検出保証の対象外として明示する。
- データ所有者分離は設計ID M（[MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md)）の後続設計を正とし、旧admin例外を現行契約として扱わない。

出典: `local-ai-studio/studio/instruction_conflicts.py`、`project_instructions.py`、`ownership.py`、`user_auth.py`、テスト `test_instruction_conflicts.py` / `test_ownership.py`

## 12. 運用の当たり前品質（2026-12-13 ユーザ指示）

**設計ID: L**

- `start.bat` 実行時にウインドウを開かない（Ollama・uvicorn・MCPゲートウェイとも非表示起動、ログは `runtime/logs`、エラー時だけ原因とログ場所が分かる）。
- ログには日時情報を必須とし追跡可能にする。起動のたびに前回ログを消さない。
- バージョン表記は実態と一致させ、表示側にハードコードしない。`APP_VERSION` を唯一の定義とし UI はサーバ応答から表示する。

出典: `start.bat`、`local-ai-studio/start.bat`、`local-ai-studio/tools/start-studio.ps1`、`start-ollama.ps1`、`local-ai-studio/studio/version.py`

## 13. マルチユーザー情報空間

**設計ID: M**

詳細設計・権限契約は [MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md) を正とする。候補履歴・検証結果は VERIFICATION.md に移管。

## 14. 外部プロジェクト開発画面のUX

**設計ID: N**

確定詳細設計は [REMOTE_UX_DESIGN.md](REMOTE_UX_DESIGN.md)（登録済み対象の管理・日常操作を優先する情報構造、バックエンドAPI・権限・固定操作の確認条件を維持）。進捗・候補履歴・実機確認は実装管理と動作確認管理を参照する。

## 15. GitHub直接編集方式の出口設計

**設計ID: O**

Web UI から git 状態・差分・コミット・revert を操作できるようになった
ことを前提に、出口を次の固定手順とする。機械可読な計画は
`GitHubSource.exit_plan(branch, base_sha, job_id)` が dry-run で返す
（実行はしない）。

1. **ブランチ作成**: 基底SHAを固定し、プロジェクト固定の作業ブランチ
   1本（ソース設定 `branch`、例 `feat/work`）を作る。機能ごとに
   ブランチを切らない。基底ブランチ（main等）への直接編集はしない。
   同名ブランチがあれば上書きせず停止する。
2. **編集**: 決定的パッチで編集し、機能ごとにコミットする。コミット
   メッセージにジョブIDと検証範囲を記録する。戻し方はコミット単位の
   revert とする。
3. **検証**: 先端SHAを `fetch_sha` で取得・一致検証し、独立worktreeで
   固定テストを実行する。検証記録はSHA+job_idに束縛し、not_run を
   合格と扱わない。不合格SHAはPRに進めない。
4. **PR**: 作業ブランチから基底ブランチへのPRを作成し、検証記録を
   添付する。PR作成に失敗したらブランチを残したまま明示エラーにする。
5. **レビュー**: 差分と検証範囲（none/related/full）を確認する。
   形式承認にしないため、未実行の検証は未実行と明示する。
6. **マージ**: レビュー後に人がマージする。**競合は自動解決しない**。
   競合したら停止して人の判断を仰ぎ、解消後のSHAを再検証してから
   マージする。
7. **ブランチ削除**: マージ完了後に作業ブランチを削除する。削除失敗は
   明示し、残存ブランチを確認できるようにする。
8. **再検証**: マージ後SHAを再取得して独立worktreeで再検証する。
   対象PCへの反映（デプロイ）はマージと分離し、別途承認する。
   再検証不合格なら revert PR で戻す。

## 16. 監査ログ保持

**設計ID: P**

監査ログに日時を記録する。日次分割と保持期間90日、期限切れ自動削除。旧形式ファイルは保全する。長期の実効確認は VERIFICATION.md。

## 17. 文書運用・実装規約

**設計ID: Q / R / S**

日本語コメントと機能単位の分割、文書体系の確定規約は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) を正とする。既存ソース・既存文書への適用進捗は IMPLEMENTATION_STATUS.md を参照する。

## 18. ソース・文書サイズ境界

**設計ID: V**


- 判断: `MAX_FILE=200,000` バイト（`studio/jobs/paths.py`）は引き上げず維持する。docsは分割して上限未満に保つ運用とする。
- 単純引き上げを採らない理由: 上限は候補生成・差分・検証・モデル提示の全経路の境界であり、上げると候補サイズと検証時間が際限なく増え、docs肥大化そのものも再発する。候補スナップショット側の別上限（5MB）とは役割が違う。
- 一時引き上げ→分割→戻す案も採らなかった。理由は前提が誤認で、対象2ファイルは上限未満でMCP編集可能だったため、一時的に境界を緩める必要がなかったこと。真に上限超過した場合はこの案が候補になるが、その際は引き上げ幅を実サイズ直上までとし、分割完了と同じ変更で上限を戻し、期間中は決定的パッチのみに限ること。
- git経由（MCP外）で直接分割・pushする案も採らない。候補検証・正式反映・監査の経路を迂回し、古いローカル複製からの上書き事故を招くため。
- 再発防止: 読み取り・投入時のエラーを「存在しない（workspace取り違えの可能性を含む）」と「上限超過（実サイズと上限を明示）」に分離した。docsは本体が上限の半分（約100,000バイト）を超えたら旧節を `docs/archive/` へ原文のまま移す目安とする（今回AGENT_HANDOFFが該当）。

## 19. 設定・公開物の分離

**設計ID: W**

利用環境固有の値はローカル設定で管理する。配布物や公開文書に転記しない。設定変更の権限・許可ネットワークは実際のローカル設定を正とし、文書中の旧実値を運用根拠にしない。具体的な手順は DEVELOPMENT_PROCESS.md と所管設計を参照。

## 20. バックアップ、モデル更新、添付、チャット、IDE、回帰

**設計ID: AA / AB / AC / AD / AE / AF**

所管設計は [BACKUP_RESTORE.md](BACKUP_RESTORE.md)、[STUDIO.md](STUDIO.md)、[VSCODE.md](VSCODE.md)、[DEVELOPMENT.md](DEVELOPMENT.md)。個別機能の詳細は所管文書を正とし、本節は関連設計IDとの参照を管理する。

## 21. AI主導調査・推論基盤 第1段階（delegate文脈・期限・訂正ループ）

**設計ID: T**（第1段階。読取専用コマンド環境・チャットAI主導ループ・取得基盤拡張・専門モデル自律委譲は DESIGN_IN_PROGRESS.md のTに残し、第2段階以降で確定する）
利用要求: US-02・US-03・US-06・US-07・US-12。原則は PRODUCT_PRINCIPLES.md のAI活用設計。

### 目的と根拠

委任が「文脈不足・期限切れ・訂正不能」で部分回答のまま終わり、監督AIが最初からやり直す状態を解消する。実測（2026-12-18）: delegateの役割固定deadline（計画90秒・レビュー120秒・設計180秒）超過が通常の設計・計画委任で再現し、2,000字以内の依頼でも90秒で本文が途中で切断された。files引数は指示書探索用でファイル本文はモデルへ渡らないことも実測した。部分回答保持は実装済みだが、続き・訂正・再開の経路がない。単純な上限数値変更ではなく、文脈・予算・訂正を一つの委任セッションとして設計する。

### 1. 委任セッション

- delegate_* の1回の委任を「委任セッション」として記録する。セッションID、役割、モデル、thinking、予算、フェーズ、試行履歴、文脈manifest、部分回答、最終状態を保持し、監督AIが後から参照・継続・却下理由の付与を行える（US-06・US-07）。
- 同期呼び出しは予算まで待って結果エンベロープを返す。予算切れ・失敗でもセッションは残り、継続（continuation）と訂正再試行の入口になる。
- 状態は complete / partial（予算切れで本文あり）/ budget_exceeded（本文なし）/ model_idle / waiting_resource / format_error / cancelled / failed を区別する。予算切れとモデル故障、資源待ちと無応答を混同しない。

### 2. 文脈パッケージ

- 委任時に文脈manifestを作る: 目的、受入条件、ワークスペース、指示書（ファイル名とSHA-256）、供給ファイル（パス・取得範囲・文字数・SHA-256）、前回試行と却下理由（継続時）、制約、出力形式、予算。filesで指定されたファイル本文は、切り捨て明示のうえで実際にモデルへ供給する。
- 切り捨ては黙って行わない。指示書が注入上限で切れる場合は現行どおり停止する。供給ファイルの切り捨て・除外はmanifestに「何を・なぜ・どうすれば取得できるか」を明示し、モデルと監督AIの双方に見せる。
- 文脈量はモデルごとの実効コンテキスト長を実測して決める。入力は実効長の60%以内、出力予約25%以上、残りを指示書・訂正往復に充てることを初期配分とし、実測値が得られるまで絶対値は確定しない（未決事項参照）。
- モデルが情報不足と判断したら、構造化した追加取得要求（対象ファイル・範囲・理由）を返せる。ソフトウェアは登録ワークスペース内の読取専用取得だけを実行し（秘密・ルート外・symlink拒否は現行境界を維持）、結果を文脈へ追加して継続する。取得可否の安全判定は決定的処理、要否の意味判断はモデルが行う。
- 追加取得の往復は全体予算と往復上限（既定5回、呼び出し側変更可）で有界化し、同一要求の反復は無進展として検知して止める。上限は資源制約であり、調査範囲の意味的制限として使わない。
- 文脈予算は文字数ではなく推定トークンで数え、モデル上限（ceiling）を正しく参照する。filesは範囲指定（path:開始-終了）を受け付け、監督AIが対象範囲だけを供給できる。切り捨て時は先頭本文を残予算の半分までに抑え、定義・見出し索引（行番号付き）を添えて、モデルが追加取得の範囲を特定できる形にする。先頭で予算を使い切ると入力処理が重くなり追加取得分も残らないためである（2026-12-18実機実測で確定）。
- 入れ子ワークスペース（self＝アプリ本体）は、登録済み親ワークスペース（project＝プロジェクトルート）の指示書を継ぐ。探索起点は登録範囲内に限り、登録外の親へは広げない。

### 3. 期限予算

- 役割固定deadlineを廃止する。予算は呼び出し側（監督AI・利用者）が課題規模で指定し、ソフトウェアは上限の強制だけを行う。予算クラスを quick 120秒 / standard 300秒 / deep 600秒とし、既定は standard。根拠: 180秒でも設計委任が本文0字で終わった実測があり、既定はそれを上回る必要がある。上限600秒はMCPクライアント側の待機上限と整合させるための初期値で、実測で見直す。
- 予算は生成・入力処理の時間に充て、GPU待ち・モデル読込は waiting_resource として分離して計上する。資源待ちが予算を食って「期限切れ」になる形にしない。
- 無通信検知（model_idle、現行90秒）は予算と独立に維持する。生成が進展している限り、予算到達時に1回だけ最大50%まで自動延長できる（延長した事実と理由をエンベロープに記録）。進展がない場合は延長しない。
- 予算切れ時は部分回答を保持し、未完了であること、到達点、継続方法（セッションID指定の continuation）を返す。thinkingのみで本文0字の場合も「本文未到達」と到達フェーズを明示し、thinking=falseや予算クラス変更での再試行を案内する。部分回答を完了として扱わない。

### 4. 訂正ループ

- 形式検証の失敗は、回答を捨てずにモデルへ差し戻す。JSON解析失敗は位置と期待構造、スキーマ不足は欠落フィールド、編集アンカー不一致は対象箇所、根拠参照がmanifestに存在しない場合はその参照を示して、同一セッション内で訂正させる。コードフェンス除去のような一意に決まる修復だけ決定的処理で行う。
- 散文が成果物の委任（設計・計画・レビュー）にはJSON形式を必須にしない。JSON必須は機械が消費する出力（コード編集等）に限る。形式不一致でも本文が利用可能なら、原文と parse_error を併せて返す。
- 訂正再試行は同一セッション内で最大3回、全体予算の内側で行う。同一エラーの反復は無進展として2回目で打ち切る。試行ごとの入力差分・エラー・結果をセッションに記録する。
- 監督AI・利用者の却下は、理由（分類＋自由記述）をセッションに記録し、continuationや後続委任の文脈manifestへ自動で含める。却下理由なしの再委任で同じ誤りを繰り返させない（設計ID Uの却下理由活用と接続する）。

### 5. 固定役割・プロファイル

- 役割（planning/design/review/test_design/code）はモデルとプロンプト雛形の既定値であり、能力・調査範囲のゲートにしない。呼び出し側の model/thinking 上書き（実装済み）に加え、目的の自由記述で役割雛形を上書きできる。
- 役割プロンプトは結論や調査手順を固定しない。一次案/専門案の固定生成を必須工程にしない。役割とモデルの対応は設定で変更可能に保ち、未知役割・未設定モデルは黙って代替せず明示エラーとする現行挙動を維持する。

### 6. 進捗と資源制約の分離

- フェーズ（waiting_resource / loading / prefilling / generating / correcting / idle / done）と各フェーズの経過、予算残量、試行回数をセッション状態として取得できる。GPUロック競合は失敗ではなく待ちとして表示し、デッドロック・再入を防ぐ現行ロック規律を維持する。
- 資源制約（VRAM・同時実行・予算上限）による停止は、その制約名と解消方法を示す。所有者adminを含む正当な利用者が理由不明で使えない状態を作らない。

### 7. 根拠・完了判定

- 結果エンベロープ: 状態、本文、根拠参照（manifest内のファイル・範囲・SHA）、未確認事項、試行履歴、フェーズ別経過、モデル・thinking、文脈manifest要約。
- ソフトウェアが検証するのは参照の実在・形式・取得範囲との整合まで。根拠の十分性と完了可否の意味判断はモデルと監督AIが行い、資料名やキーワードの固定マッチで代行しない。

### 8. 意味判断代行の撤去範囲

判定基準: 決定的処理として残してよいのは、形式検証・安全境界の強制・検索・資源管理・状態記録に限る。質問の意味分類、資料の要否判断、結論の妥当性判定を正規表現・固定キーワード・固定資料選択で行うものは撤去対象とする。

- 第1段階: delegate経路内の該当箇所を棚卸し表（箇所・現行挙動・分類・処置）として確定し、撤去・置換を実装する。指示矛盾の機械検出（設計ID K）は安全境界として維持するが、意味的矛盾の判定に拡張しない。
- 第2段階: チャット経路（正規表現質問分類・固定資料選択・Blade直接回答・調査後の追加ツール封鎖）の撤去。棚卸し表は第1段階で確定し、撤去は認証後本番画面の通し確認とセットで行う。

### 9. 比較試験

- 同一モデル・同一課題で現行経路と改善経路を比較する。課題は US-02/03/06/07/12 に対応する実課題10件以上（表現違い・未知問題・異常系を含む）とし、完了率、部分回答率、根拠参照の正確さ、監督AIのやり直し量、所要時間を記録する。
- 製品回帰試験の合格と回答品質の実測を別々の合格条件とする。品質側の数値基準は現行経路のベースライン実測後に確定する（未決事項参照）。

### 受入条件（第1段階）

- AC-T1（US-06）: 設計・計画委任が既定予算で完了するか、予算切れでも部分回答・到達フェーズ・継続方法が返り、監督AIが最初からやり直さずに継続できる。比較試験課題で「本文0字かつ継続不能」の終了が0件。
- AC-T2（US-02/03）: 文脈切り捨て・除外がmanifestに明示され、モデルが追加取得を要求して根拠を補える。黙った切り捨てが0件。
- AC-T3（US-06/12）: JSON形式不一致・根拠参照不正が、回答破棄ではなく訂正ループで回復するか、原文＋エラーとして返る。形式起因の全損が0件。
- AC-T4（US-07）: 却下理由を付けたセッションの継続・後続委任で、却下理由が文脈に含まれ、同一誤りの反復が記録上確認できない。
- AC-T5（資源）: GPU待ち・読込・生成・無応答・予算切れが区別して返り、資源待ちが予算を消費しない。
- AC-T6（US-12）: 比較試験で改善経路の完了率が現行経路を下回らず、根拠参照の正確さと監督AIやり直し量が記録され、未確認事項が明示される。

### 未決事項

- モデルごとの実効コンテキスト長・生成速度（thinking有無別）の実測値と、それに基づく文脈配分・予算クラスの最終値。
- 予算上限600秒とMCP転送・クライアント待機上限の整合（実機確認要）。
- 訂正再試行3回・追加取得5回・自動延長50%の妥当性（比較試験で見直す）。
- 比較試験の品質合格基準の数値（ベースライン実測後）。
- チャット経路の意味判断代行の棚卸し結果次第で第2段階の範囲が変わる点。

## 旧文書の扱い

- `docs/v07_design.md`（v0.7 初期の機能設計案。`ModelRouter` / `AutoVerifier` / `VRAMManager` 等の未実装案を含む）は、実装が別形で確定し本記録と [DEVELOPMENT.md](DEVELOPMENT.md) に移ったため、2026-12-13 の文書整理で削除した。専門モデル委任・自動検証・VRAM 実測という目標自体は §3・§4 と DEVELOPMENT.md §1・§5・§8 に引き継がれている。
- `docs/RELEASE_073.md` と `docs/verification/` は、旧版記録が現行文書に混ざる状態を解消するため、2026-12-13 に `docs/archive/RELEASE_073.md` と `docs/archive/verification/` へ移動した。RELEASE_073 には `upgrade073.py` による v0.7.3 更新手順など現行文書に取り込まれていない固有情報があり、verification には当時の検証証跡があるため、削除せず旧版記録として保管する。旧版記録は `docs/archive/` 配下にのみ置き、`docs/` 直下は現行文書のみとする。
