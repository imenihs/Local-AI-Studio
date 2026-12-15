# 設計中

> 役割: 検討中・実装中の設計と工程チェックリストの管理。**現行の進捗記録**。
> 完了分は [DESIGN_RECORD.md](DESIGN_RECORD.md) へ移動する。文書一覧は [README.md](README.md)。
> 実機確認は本書では扱わず [VERIFICATION.md](VERIFICATION.md) で管理する。

検討中・実装中の設計と、その工程の管理ファイルである。実装が完了した項目は、内容を [DESIGN_RECORD.md](DESIGN_RECORD.md) へ移動し、ここからは削除する。やめた設計は [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) へ移す。進め方は [DEVELOPMENT_PROCESS.md](DEVELOPMENT_PROCESS.md) を参照。

実装と実機確認は別に管理する（2026-12-13 ユーザ指示）。本書の状態は
実装を基準とし、実機確認の項目・手順・結果は
[VERIFICATION.md](VERIFICATION.md) に書く。

## ユーザ指示の洗い出しと実装照合（2026-12-13 再照合）

ユーザ（清水）の指示について、実装の状態を照合した表。

状態の定義: **実装済み**＝コードとテストがある。
**未完了**＝実装のいずれかが欠けている。
**完了（運用ルール）**＝進め方のルールとして確定し運用中。

| # | 指示（2026-12-13） | 状態 | 根拠 | 残作業（実装） |
| --- | --- | --- | --- | --- |
| 1 | 他プロジェクトにもCLAUDE.md/AGENTS.mdを読んで開発 | 実装済み | `studio/project_instructions.py`、jobs経路とdelegate_*経路へ注入、test_external_workspace・test_delegate_workspace | なし |
| 2 | A(SSH)→C(エージェント)→B(GitHub)、作業ブランチはプロジェクト固定1本 | 実装済み | ssh_executor / agent_server / github_source（exit_ops含む）、test_github_exit | 実GitHub・実ghでの実機確認（VERIFICATION B3〜B5） |
| 3 | 安全実行機構、入口と出口、見切り発車禁止 | 実装済み | remote_ops固定操作・dry-run・監査ログ、ジョブ本体の固定操作列（SSH/エージェント） | なし（実機確認はVERIFICATION） |
| 4 | 異常条件対応が一人前の条件、当たり前品質 | 実装済み | A/C異常監査、worktree自動破棄（A/B/C）、DNS検出、冪等再開、Windows Job Object | なし（実機確認はVERIFICATION） |
| 5 | Web UIで見えて管理、config手編集禁止、許可NW localhost+192.168.1.0/24+10.8.0.0/24 | 実装済み | `/remote`設定画面、remote_settings.py、DEFAULT_ALLOWED_NETWORKS、テスト17件 | なし |
| 6 | 日本語コメント（既存ソース全体） | **未完了** | 新規ファイルは対応済み。既存は並行作業中で、app.py・jobs.py・git_tools.py・project_instructions.py・test_runner.py・workflows.pyは日本語コメントほぼ0 | 既存全ファイルへの追加完了と件数確認 |
| 7 | 1ファイル1000行上限、機能分割、階層整理、Web UIも同様 | **未完了** | app.py 1138行で上限超過。client_agent.py 997行・github_source.py 975行は上限近傍。Web UIはremote系分割済み、index.html 532行にJS内包 | app.py分割。index.htmlのJS/CSS分離検討 |
| 8 | docs古い記述の統合整理 | 実装済み | DEVELOPMENT.md正本化、v07_design.md削除（ローカル）、docs/README.md索引 | v07_design.md削除がリポジトリ未反映（削除push未実施） |
| 9 | CLAUDE.md設計ルールのみ・.gitignore・プロジェクトルート配置 | 実装済み | ローカルに存在、.gitignore登録済み、ユーザへファイル手渡し済み | なし（配置の確認は [VERIFICATION.md](VERIFICATION.md)） |
| 10 | ブランチ1本、分かれたら合流 | 実装済み | feat/external-workspaceへ合流済み、CLAUDE.md・DEVELOPMENT_PROCESS §8に明記 | PR #1クローズ、mainへの合流判断 |
| 11 | 修正はどんどん、操作を止めない、Claude主導、委任時のみ細かい確認 | 完了（運用ルール） | CLAUDE.md、DEVELOPMENT_PROCESS §7 | なし（継続運用） |
| 12 | MCP候補方式維持、正式反映はローカル承認 | 実装済み | submit_supervisor_patch、候補→テスト→needs_review | なし |
| 13 | GitHub経由不要、MCP直接 | 実装済み | deterministic_patch / git_pull、git_commitパス解決修正（test_git_tools） | なし |
| 14 | start.bat非表示起動 | 実装済み | start.bat / start-studio.ps1 / start-ollama.ps1 Hidden化 | なし |
| 15 | ログ日時必須・追跡可能 | 実装済み | tools/run_logged.py、日次分割・14日保持、テスト6件。監査ログはts付き | 監査ログのローテーション未実装 |
| 16 | バージョン表記一致（UI含む） | 実装済み | version.py APP_VERSION=0.9.0、index.htmlは/api/statusから取得、check()コメント化バグ修正 | なし |
| 17 | 候補管理・回帰・失敗原因特定、バージョン番号再考 | 実装済み | v0.9.0候補リベース、回帰288件、失敗原因特定済み | バージョン番号再考、安定候補保全と採用判断 |
| 18 | delegate_*ワークスペース引数 | 実装済み | delegate_*へworkspace/files引数、指示書注入とSHA記録、取得失敗・矛盾時は停止（test_delegate_workspace） | なし |
| 19 | エージェントクライアントの形（専用フォルダ、標準ライブラリ、外向きのみ） | 実装済み | 機能分割した標準ライブラリのみのzipapp（client_agent.pyz）・外向きHTTPS polling・配置バンドル・常駐登録 | なし（実機確認はVERIFICATION） |
| 20 | SSHとエージェントを有効にしたい | 実装済み | Web UI `/remote` で有効化・ターゲット登録・エージェント登録ができる。config初期値は無効 | なし（有効化と接続の確認は [VERIFICATION.md](VERIFICATION.md)） |
| 21 | Web UIユーザ別ログインと権限設定（他PC制御の管理権限を与えるか、ただのAIチャットにするか） | 実装済み（残課題あり） | `studio/user_auth.py`、ロール admin/operator/chat、チャット/プロジェクト/タスク所有者分離 | ユーザ管理UI、監査連携（下記） |

### 今回新たに見つかった漏れ（前回照合との差分）

- #6 コメント: 新規ファイルのみで「対応済み」としていた。既存ファイルが未対応。
- #7 分割: app.pyが上限超過のまま「ルール化済み」としていた。
- #13 git_commitパス解決バグと#18 delegate_*ワークスペース引数は実装済み（作業ツリー）。#15 監査ログ無ローテーション、#8 削除未反映は未完了として明記した。

## 今やること（未完了のみ）

### B: GitHub 直接編集方式（出口実行を実装、2026-12-13）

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

実装状態: 指定SHA取得・一致検証・独立worktree検証・検証記録・出口計画
（dry-run）に加え、出口実行（`studio/github_source/exit_ops.py`）を実装済み。
ブランチ作成・削除は git push（lease付き。認証はSSH鍵／資格情報ヘルパー）、
PR作成・マージは gh CLI（gh 自身のログイン。トークン環境変数は渡さない）で
行い、PATは保存も受け取りもしない。書き込みはソース設定
`allow_github_write`（初期無効）+ `confirm=true` の二重ゲート、`dry_run`
は事前条件確認のみ。PR・マージは検証合格記録（SHA+job_id+profile）と
束縛し、先端が動いた・競合・ドラフト・ブロック時は停止する。削除は
マージ済み証拠がある場合だけ行い、失敗は明示する。MCPツール5件
（`github_exit_status` 他）と Web UI `/remote` の出口実行欄、設定項目
（`base_branch` / `allow_github_write` / `github_repo`）も追加済み。
出口操作は成否とも記録（`runtime/github-exit-<ソース名>.json`）へ残す。

残りは実機確認のみ（[VERIFICATION.md](VERIFICATION.md) B3〜B5:
実GitHub・実gh・Windowsでの通し確認）。編集そのもののpush経路は
監督AI側の担当で、本実装の範囲外。

### A/C 異常条件の残課題（2026-12-13 監査）

監査で対応済み・今回実装した項目は [DESIGN_RECORD.md](DESIGN_RECORD.md) §10 へ移動した。残りは次のとおり。

- worktree保持期限・期限切れ自動破棄はA/B/Cとも実装済み。Aは固定操作 `cleanup_expired_worktrees` とcreate時自動実行で、既定7日（SSHターゲット個別→全体設定→既定）、dirty/locked/未登録/実行中/現在ジョブを除外し、削除失敗・判定不能は失敗として明示する。
- A: DNSリバインディング検出とジョブ冪等再開は実装済み。
- C: Windows Job Objectによるプロセスツリー停止、タスクスケジューラ常駐登録、配置バンドル生成は実装済み。残りはWindows/Linux実機確認のみ（VERIFICATION C1/C4）。


### Web UI ユーザ別ログインと権限設定（2026-12-13 設計・実装）

従来は単一 API キー保有者が全権限だった。ユーザ単位ログインを追加し、
機能カテゴリで絞る。設計の正本は `studio/user_auth.py` 冒頭。

ロール（カテゴリの包含で強弱が決まる）:

| ロール | chat | dev（開発） | remote（他PC操作） | settings（設定） | MCP・未知経路 |
| --- | --- | --- | --- | --- | --- |
| chat | ○ | × | × | × | × |
| operator | ○ | ○ | ○ | × | × |
| admin | ○ | ○ | ○ | ○ | ○ |

- chat＝ただのAIチャット（チャット/プロジェクト/添付/OpenAI互換/タスク）。
- operator＝他PC制御の「操作」（SSH固定操作・エージェントジョブ投入・
  GitHub検証）と開発系はできるが、信頼の根（SSH対象登録・エージェント
  登録/失効・許可ネットワーク・全体ルール・ユーザ管理・ログインコード/
  Continue設定の配布）は変えられない。
- admin＝全部。分類に無い経路は admin 必須（既定拒否）で、新 API 追加時に
  低権限ユーザへ自動で開かない。

認証の優先順位: エージェント固有トークン ＞ MCP専用キー（/mcp）＞
APIキー Bearer（従来互換・全権限）＞ ユーザセッション Cookie。
Bearer が違う場合はセッションへフォールバックせず 401。中継
（mcp_gateway）経由のユーザログインは、署名付きユーザ申告ヘッダで
Studio へ伝え、APIキー全権限に降格させずロール判定する。中継側でも
同じ判定で止める（二重化）。ログインコード発行と OAuth 承認は
キーセッション/admin のみ（コードや MCP 承認は全権限になるため）。

remote 設定変更・候補の正式反映・Web UI git 操作は、許可ネットワーク
直接アクセス、または admin ロールのユーザセッション（直接ログイン／
中継経由の署名付きユーザ申告）の場合だけ許可する。プロキシ経由の
operator/chat とキーセッションは、中継マーカーで直接アクセスと区別して
拒否する。監査ログには admin 経由の場合ユーザ名を残す。

ユーザ管理はローカル管理のみ: admin 主体かつ許可ネットワーク
（localhost + 192.168.1.0/24 + 10.8.0.0/24、
`development.remote.config_allowed_networks`）からの直接アクセス
（中継・転送ヘッダ付きは不可）で `POST/PATCH/DELETE /api/auth/users`
（confirm=true 必須）、または設置PCで
`python -m studio.user_auth add <name> --role chat|operator|admin`。
自己登録は無い。パスワードは scrypt ハッシュのみ、セッション
トークンも SHA-256 ハッシュのみ保存（平文禁止）。直接接続セッションは
既定12時間（`auth.session_ttl_hours`、config.local.json で変更可）、
Cookie は HttpOnly + SameSite=Strict、書き込み系は Origin 照合併用。
ログイン失敗は回数制限付き。ロール変更・無効化・パスワード変更・削除で
既存セッションは全失効し、最後の有効 admin は消せない。

残課題:

- **データ所有者分離は実装済み**: ユーザ不変IDでチャット/プロジェクト/
  タスク所有者を記録し、非adminは自分のデータだけにアクセスできる。
  所有者なし既存データはadmin/共有資格だけが見え、引き継ぎはローカル
  管理CLIの明示操作のみ。IDE接続キーはユーザ特定不能な共有資格のまま。
- ユーザ管理の Web UI 画面が無い（API と CLI のみ）。`/remote` 設定画面への
  組み込みは未実施。
- ログイン成功/失敗・ユーザ変更の監査ログ連携が未実装（監査ログ基盤は
  並行作業中のため未接触）。
- IDE 接続キー・MCP キー・Web UI キーは従来どおりロール外の共有資格で、
  保有者はその経路の全権限を持つ。ユーザ単位化は未検討。
- パスワード再設定の自己サービス（メール等）は無い。admin/CLI が再設定する。

### 汎用化・運用の残課題

- 指示ファイル矛盾の機械的検出は実装済み（肯定/否定・必須/禁止・数値・形式の決定的ルール）。同義語や文脈依存の意味的矛盾は未検出として残り、`none_detected` は矛盾なしの保証ではない。
- app.py の分割（1000行上限超過。回帰を起こさない範囲で機能ごとに分ける）。
- バージョン番号の再考（候補番号を正式版として扱わない。安定候補の保全と採用判断を含む）。
- ジョブ本体への固定操作列は実装済み（任意 `remote` 指定でSSH/エージェントの標準列を実行し、結果をジョブへ束縛。GitHub方式はpush済みSHA検証の既存経路を使う）。
- 既存ソース全体への日本語コメント追加の完了（app.py・jobs.py等が未対応）。
- 監査ログのローテーション・保持上限と、A/B/Cのworktree自動破棄は実装済み。
- v07_design.md削除のリポジトリ反映。

## マルチユーザー情報空間（2026-12-14 確定方針・実装中）

- 管理者・開発者・チャット利用は独立した複数選択権限。管理者は他ユーザーの内容を自動的に閲覧できない。
- 所有者の不変 user_id を情報分離の単位とし、同一所有者のチャット・開発・資料・プロジェクトを必要に応じ横断参照する。別ユーザーの情報を検索・推論・候補・ログへ混入させない。
- 既存の admin / operator / chat はそれぞれ全3権限 / 開発＋チャット / チャットへ互換移行する。旧データの所有者は推測で割り当てない。
詳細設計: [MULTIUSER_DESIGN.md](MULTIUSER_DESIGN.md)。以下は候補番号であり正式版ではない。

- [ ] v0.10.0: 独立権限、本人情報、ユーザー管理UI、機能別メニュー、開発のみの利用者の入口。候補 a62436661f68433388a394c41b47d1a5 は回帰不合格（142件、15 errors、2 skipped）。
- [ ] v0.11.0: 開発ジョブ・workflow・候補・差分・ログ・冪等キー・親継承・再試行の所有者分離。候補 1b116143a40148059c0252d364fde947 は回帰終了・不合格（297件、14 failures、27 errors、4 skipped）。未反映。既存不具合と仕様変更に伴うテスト差分を切り分ける。
- [ ] v0.11.1: 稼働版相当の全件診断候補 4d3fb6abbd9f41d380c084fa2f412786 はタイムアウトで不合格。途中ログから既存のリモート検証・正式反映関連にも障害があることを確認。POSIX専用SSH統合試験のWindows未実施明示とテスト用指示書の改行統一を提案したが、既存回帰テスト保護（Existing regression tests protected）で候補受付拒否。製品のパス・ハッシュ検査は緩和していない。既存テストの修正許可（設置PCの config.local.json の development.allow_existing_test_edits）とLinux上でのPOSIX試験が必要。追加候補 266752ee96894ef4a9b10090808aad70 では、最終管理者の同時降格防止、主体切替時のブラウザ情報破棄、個別ユーザーによる監督用MCPの迂回防止を修正し、新規試験を追加。当該候補は関連回帰のタイムアウトで不合格。2026-12-14 16:59に利用者が既存テスト編集を許可して再起動し、MCPから既存試験の編集候補を受理できることを確認した。環境修正の独立候補 60814199566f439e8e6a1fe8719e587f は57件中1 failure・1 error・15 skipped。LF固定の追加とAgentServerのDB接続の明示解放で修正した子候補 9cbbdafbee0b46dfbdc526cc4d314da6 は57件中42件成功・15 skipped・失敗なし。POSIX統合13件・POSIX権限1件・リンク1件はWindows上では未実施。製品コードのパスやSHA検査は緩和していない。統合候補 3a7cfe20aef94e39a2e0ca65eabf5908 にこの修正、同様の正式反映用バイト列固定、POSIX再開試験の明示未実施、旧権限試験の厳格化、回帰の失敗名収集を組み込んだ。統合候補 3a7cfe20aef94e39a2e0ca65eabf5908 は301件、5 errors・25 skipped・failureなしで終了し不合格。残りはAgent zipappテストのstdout未取得、異OSパス検証、候補configのworkspaces欠落、Agent管理試験のDB接続解放、関連試験選定が存在しないtests.test_runnerを選ぶ問題。候補側test_runnerのログ改善は稼働中の試験実行器にはまだ反映されていないため、結果のfailure_namesは未取得。正式反映は回帰・権限境界検証後とする。
- [ ] v0.12.0: ローカルワークスペース割当基盤を独立候補 24df5c5b883247859363d5ffebd4dc2b として作成。studio/resource_grants.py と tests/test_resource_grants.py を追加し、Python構文検査は両方合格。関連試験129件は15 errors・2 skippedで不合格（既存SSH試験のWindows/POSIXパス不整合をログで確認）。新規6試験の個別結果は末尾ログ切り捨てで未確認。2026-12-15、解除後の旧資源名・実体パスの帰属履歴を永続化し、別所有者への再割当を拒否する子候補 26db58141b9d4d6da617bb8244c72930 を投入した（検証結果待ち）。旧データ削除は行わない。API/UIとの統合、初回内容帰属確認、SSH/agent/GitHub割当、実行隔離は未実装。未反映。
- [ ] v0.13.0: 管理者を含む情報分離、共有資格とユーザー主体の分離、セッション・IDE/MCP・監査経路の見直し。ローカルAIへ scope_from_principal() の89-108行と新規単体試験だけを指定した独立候補 582df5be3d0844758b8f4ee3584d61de を投入。共有資格は今回維持し、個別管理者も本人のScopeへ束縛する。128件の回帰は1 failure・17 errors・2 skipped。実装の所有者制限は意図どおりだが、新規試験5件がpassのみで検証しておらず採用不可。監督AIが重複分岐の整理、実assert付き試験、旧仕様のHTTP試験の厳格化を子候補 722b69b279094de79399998f70a32fc2 に投入。設計文書の前候補はCP932で表現できないダッシュ文字により正式反映失敗したためASCIIへ修正。資源再割当は旧所有者の実ファイル・実行中処理を新所有者へ露出させない条件が未設計。ローカル専門レビューは期限超過のため結果なし。
- [ ] v0.14.0: 同一所有者のチャット・開発プロジェクト間の明示的な参照と検索。モデルへの参照は権限・関連性・必要量で絞る。
- [ ] v0.14.1: 複数ユーザー・全経路の回帰検証、DB移行・ブラウザUI・復旧・正式反映・再起動確認。

未完了段階は正式なマルチユーザー分離完了と扱わない。既存の外部プロジェクトに設計文書を作成しない。

## 外部プロジェクト開発画面のUX再設計（2026-12-15 ユーザー直指示）

- [ ] 登録済み対象の管理・日常操作を優先する情報構造へ変更。詳細設計 [REMOTE_UX_DESIGN.md](REMOTE_UX_DESIGN.md)。最新第3候補 84e53f013e654bcc8861f3bceb9da3c7。旧候補から詳細設定保持、未保存変更破棄、権限喪失時の表示、ブラウザ操作回帰を追加。検証結果は VERIFICATION.md。ユーザーの実装指示をMuseへ伝達し正式反映依頼済み。バックエンドAPI、権限、固定操作の確認条件は維持。認証済み本番画面の通し確認は未実施。

## 運用

- 工程が完了したらチェックを付け、実装が終わった設計の内容は [DESIGN_RECORD.md](DESIGN_RECORD.md) へ移動する。移動した項目は本ファイルから削除する。
- 部分的に完了した場合は、完了部分だけを設計記録へ移し、残りの範囲を本ファイルに明記する。
- 設計方針を変更した場合は、旧方針を [REJECTED_DESIGNS.md](REJECTED_DESIGNS.md) に理由つきで記録してから本ファイルを更新する。
- 実機確認の項目・手順・結果は本書に書かず、[VERIFICATION.md](VERIFICATION.md) に書く。
