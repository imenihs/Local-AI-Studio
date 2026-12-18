# 実装管理

> 確定設計の実装チェックリストの正本。LEGACYの状態は移管元の時点の記録であり、現在のソースを再検証した結果ではない。
> 設計IDの採番・工程間の引継ぎは [INDEX.md](INDEX.md) から参照する開発規約に従う。
> ドラフトの候補投入など既存作業の移管も含む。設計未確定の項目は、確定設計として実装を指示するものではない。

## 実装チェックリスト

完了欄は現行版の根拠を照合して更新する。旧記録の完了・未完了・後続変更の可能性は状態欄に保持し、未照合を完了扱いしない。
旧21項目の番号と根拠、後続の残作業を引き継いだ。旧文書の原文は移管前のGit履歴を参照できる。

| 完了 | 設計ID | 対象・項目 | 詳細設計への参照 | 状態・根拠・残作業 | 動作確認への引継ぎ |
| --- | --- | --- | --- | --- | --- |
| 未照合 | A-01 | MCP候補方式維持、正式反映はローカル承認 | A（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；submit_supervisor_patch、候補→テスト→needs_review；旧#12、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | C-01 | 修正はどんどん、操作を止めない、Claude主導、委任時のみ細かい確認 | C（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：完了（運用ルール）／現行再照合未実施；CLAUDE.md、DEVELOPMENT_PROCESS §7；旧#11、2026-12-13の照合。残: なし（継続運用） | VERIFICATION.md |
| 未照合 | G-01 | 他プロジェクトにもCLAUDE.md/AGENTS.mdを読んで開発 | G（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；`studio/project_instructions.py`、jobs経路とdelegate_*経路へ注入、test_external_workspace・test_delegate_workspace；旧#1、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | G-02 | delegate_*ワークスペース引数 | G（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；delegate_*へworkspace/files引数、指示書注入とSHA記録、取得失敗・矛盾時は停止（test_delegate_workspace）；旧#18、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | H-01 | GitHub経由不要、MCP直接 | H（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；deterministic_patch / git_pull、git_commitパス解決修正（test_git_tools）；旧#13、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | I-01 | バージョン表記一致（UI含む） | I（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；version.py APP_VERSION=0.9.0、index.htmlは/api/statusから取得、check()コメント化バグ修正；旧#16、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | I-02 | 候補管理・回帰・失敗原因特定、バージョン番号再考 | I（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；v0.9.0候補リベース、回帰288件、失敗原因特定済み；旧#17、2026-12-13の照合。残: バージョン番号再考、安定候補保全と採用判断 | VERIFICATION.md |
| 未照合 | J-01 | A(SSH)→C(エージェント)→B(GitHub)、作業ブランチはプロジェクト固定1本 | J（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；ssh_executor / agent_server / github_source（exit_ops含む）、test_github_exit；旧#2、2026-12-13の照合。残: 実GitHub・実ghでの実機確認（VERIFICATION B3〜B5） | VERIFICATION.md |
| 未照合 | J-02 | 安全実行機構、入口と出口、見切り発車禁止 | J（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；remote_ops固定操作・dry-run・監査ログ、ジョブ本体の固定操作列（SSH/エージェント）；旧#3、2026-12-13の照合。残: なし（実機確認はVERIFICATION） | VERIFICATION.md |
| 未照合 | J-03 | 異常条件対応が一人前の条件、当たり前品質 | J（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；A/C異常監査、worktree自動破棄（A/B/C）、DNS検出、冪等再開、Windows Job Object；旧#4、2026-12-13の照合。残: なし（実機確認はVERIFICATION） | VERIFICATION.md |
| 未照合 | J-04 | エージェントクライアントの形（専用フォルダ、標準ライブラリ、外向きのみ） | J（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；機能分割した標準ライブラリのみのzipapp（client_agent.pyz）・外向きHTTPS polling・配置バンドル・常駐登録；旧#19、2026-12-13の照合。残: なし（実機確認はVERIFICATION） | VERIFICATION.md |
| 未照合 | J-05 | SSHとエージェントを有効にしたい | J（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；Web UI `/remote` で有効化・ターゲット登録・エージェント登録ができる。config初期値は無効；旧#20、2026-12-13の照合。残: なし（有効化と接続の確認は [VERIFICATION.md](VERIFICATION.md)） | VERIFICATION.md |
| 未照合 | J-06 | worktree自動破棄、DNSリバインディング、冪等再開、エージェント停止・常駐 | J（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／実機確認待ち； 監査で対応済み・今回実装した項目は [DESIGN_RECORD.md](DESIGN_RECORD.md) §10 へ移動した。残りは次のとおり。  - worktree保持期限・期限切れ自動破棄はA/B/Cとも実装済み。Aは固定操作 `cleanup_expired_worktrees` とcreate時自動実行で、既定7日（SSHターゲット個別→全体設定→既定）、dirty/locked/未登録/実行中/現在ジョブを除外し、削除失敗・判定不能は失敗として明示する。 - A: DNSリバインディング検出とジョブ冪等再開は実装済み。 - C: Windows Job Objectによるプロセスツリー停止、タスクスケジューラ常駐登録、配置バンドル生成は実装済み。残りはWindows/Linux実機確認のみ（VERIFICATION C1/C4）。 | A4〜A5/C1/C4 |
| 未照合 | L-01 | start.bat非表示起動 | L（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；start.bat / start-studio.ps1 / start-ollama.ps1 Hidden化；旧#14、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | M-01 | Web UIユーザ別ログインと権限設定（他PC制御の管理権限を与えるか、ただのAIチャットにするか） | M（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み（残課題あり）／現行再照合未実施；`studio/user_auth.py`、ロール admin/operator/chat、チャット/プロジェクト/タスク所有者分離；旧#21、2026-12-13の照合。残: ユーザ管理UI、監査連携（下記） | VERIFICATION.md |
| 未照合 | M-02 | 独立権限、ユーザー管理UI、所有者分離、資源割当、横断参照 | M（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧候補では未完了。その後の記録では一部実装済み。現行範囲の再照合要；MULTIUSER_DESIGN.md §6.3、VERIFICATION.md の2026-12-16試験結果。旧候補v0.10.0〜v0.14.1の記録は同書に移管。 | Mの関連動作確認 |
| 未照合 | M-03 | ログイン・ユーザー変更監査、個別IDE/MCP資格、パスワード再設定 | M（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：未実装・未検討混在／現行再照合要；旧権限設計の残課題。共有資格と利用者主体の分離は詳細設計を参照する。 | Mの関連動作確認 |
| 未照合 | N-01 | 外部開発画面UX 第3候補 | N（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：候補作成・関連回帰合格／認証済み本番未確認；84e53f013e654bcc8861f3bceb9da3c7、VERIFICATION.md 2026-12-15記録。正式反映状況は照合要。 | Web UI通し確認 |
| 未照合 | O-01 | GitHub出口実行（作業ブランチ・PR・マージ・削除） | O（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／実GitHub確認待ち；実装状態: 指定SHA取得・一致検証・独立worktree検証・検証記録・出口計画 （dry-run）に加え、出口実行（`studio/github_source/exit_ops.py`）を実装済み。 ブランチ作成・削除は git push（lease付き。認証はSSH鍵／資格情報ヘルパー）、 PR作成・マージは gh CLI（gh 自身のログイン。トークン環境変数は渡さない）で 行い、PATは保存も受け取りもしない。書き込みはソース設定 `allow_github_write`（初期無効）+ `confirm=true` の二重ゲート、`dry_run` は事前条件確認のみ。PR・マージは検証合格記録（SHA+job_id+profile）と 束縛し、先端が動いた・競合・ドラフト・ブロック時は停止する。削除は マージ済み証拠がある場合だけ行い、失敗は明示する。MCPツール5件 （`github_exit_status` 他）と Web UI `/remote` の出口実行欄、設定項目 （`base_branch` / `allow_github_write` / `github_repo`）も追加済み。 出口操作は成否とも記録（`runtime/github-exit-<ソース名>.json`）へ残す。  残りは実機確認のみ（[VERIFICATION.md](VERIFICATION.md) B3〜B5: 実GitHub・実gh・Windowsでの通し確認）。編集そのもののpush経路は 監督AI側の担当で、本実装の範囲外。 | B1〜B5 |
| 未照合 | P-01 | ログ日時必須・追跡可能 | P（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；tools/run_logged.py、日次分割・14日保持、テスト6件。監査ログはts付き；旧#15、2026-12-13の照合。残: 監査ログのローテーション未実装 | VERIFICATION.md |
| 未照合 | P-02 | 監査ログローテーション・保持上限 | P（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 後続記録：実装・health実効90日確認済み／長期実効未確認；旧#15の未実装記録から更新。VERIFICATION.md 2026-12-16、9386026。 | ログ保持・期限切れ削除 |
| 未照合 | Q-01 | 日本語コメント（既存ソース全体） | Q（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：未完了／残作業確認要；新規ファイルは対応済み。既存は並行作業中で、app.py・jobs.py・git_tools.py・project_instructions.py・test_runner.py・workflows.pyは日本語コメントほぼ0；旧#6、2026-12-13の照合。残: 既存全ファイルへの追加完了と件数確認 | VERIFICATION.md |
| 未照合 | R-01 | 1ファイル1000行上限、機能分割、階層整理、Web UIも同様 | R（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：未完了／残作業確認要；app.py 1138行で上限超過。client_agent.py 997行・github_source.py 975行は上限近傍。Web UIはremote系分割済み、index.html 532行にJS内包；旧#7、2026-12-13の照合。残: app.py分割。index.htmlのJS/CSS分離検討 | VERIFICATION.md |
| 未照合 | R-02 | app.py・chat_agent.py等の機能分割、Web UI階層整理 | R（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 未完了の旧棚卸し／現行再照合要；2026-12-18棚卸しではchat_agent.py 1588行。現行行数は未確認。 | 関係回帰 |
| 未照合 | S-01 | docs古い記述の統合整理 | S（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；DEVELOPMENT.md正本化、v07_design.md削除（ローカル）、docs/README.md索引；旧#8、2026-12-13の照合。残: v07_design.md削除がリポジトリ未反映（削除push未実施） | VERIFICATION.md |
| 未実装 | S-02 | CLAUDE.md の導入概要化とGit管理 | S（INDEX.md / DESIGN_RECORD.md） | 旧#9の除外運用を2026-12-18ユーザー指示により改訂。最新概要候補 eaca72771e0b4418b00e2d6536174245。ローカルGit除外のため自動反映できず、除外解除・候補反映・Git登録が残作業。以前の短文候補は後継案で置換。 | 実装完了時に VERIFICATION.md に確認項目を登録 |
| 進行中 | S-03 | 既存文書の参照一元化・旧複製整理 | S（INDEX.md / DEVELOPMENT_PROCESS.md） | 2026-12-18：プロジェクト直下およびアプリ内の文書を照合し、導入・設計・操作・状態・履歴の責務を整理。統合ジョブ 13c6e1b5d55944759de7feb4cbb8cfbd、0576a945a9604e1798493b87b93be5fc、e3197576bdaf444c8614a04ad300a64c。残: S-02のGit管理化、各旧操作仕様と現行実装の未照合値、全体の最終重複監査。 | VERIFICATION.md |
| 未照合 | T-01 | AI主導調査・推論基盤の6段階 | T（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | ドラフト検討・候補投入済み／現行再照合要；旧記録: v0.33.2 HEAD 825bf38、候補12171844b1224fe4a6f2bb275c4228f3、21ba91840b7e47c39f1f0cf7e5e9cd9f。詳細設計確定済み範囲と未決を照合する。 | 比較試験の設計待ち |
| 未照合 | U-01 | 候補の棚卸し、不要候補の判断 | U（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 棚卸し記録あり／削除・判定未完了；VERIFICATION.mdの2026-12-17棚卸し。削除は明示許可が必要。 | 棚卸し・保持確認 |
| 未照合 | V-01 | サイズ境界の維持、分割、エラー理由の提示 | V（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧設計判断・実装記録あり／現行再照合要；DESIGN_RECORD.md §18。 | 容量・継続取得検証 |
| 未照合 | W-01 | Web UI管理と許可ネットワークによる制限 | W（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；`/remote`設定画面、remote_settings.py、DEFAULT_ALLOWED_NETWORKS、テスト17件；旧#5、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | W-02 | 配布configのallow_git_push・鍵パス、環境固有値の正本分離 | W（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧棚卸し：未確認・保留；実値は稼働設定で管理。CLAUDE.md と旧文書の数値は運用根拠としない。 | 安全設定実効検証 |
| 未照合 | X-01 | ブランチ1本、分かれたら合流 | X（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；feat/external-workspaceへ合流済み、CLAUDE.md・DEVELOPMENT_PROCESS §8に明記；旧#10、2026-12-13の照合。残: PR #1クローズ、mainへの合流判断 | VERIFICATION.md |
| 未照合 | X-02 | main統合・PR #1の処理 | X（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧棚卸し：判断待ち；mainに自動反映しない。 | 統合後回帰 |
| 未照合 | Y-01 | 固定テストプロファイルの実効確認 | Y（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧棚卸し：未確認；test_profiles が空との2026-12-18指摘。現在のhealthと設計照合要。 | 実行プロファイル確認 |
| 未照合 | Z-01 | CHANGELOG版順序・候補番号管理 | Z（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧棚卸し：未完了；2026-12-18棚卸し。 | 版数・リリース記録照合 |
| 未照合 | AA-01 | バックアップ・復元 | AA（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AB-01 | モデル更新 | AB（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AC-01 | 画像・ファイル添付 | AC（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AD-01 | 実モデル・チャット・推論・外部接続 | AD（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AE-01 | IDE連携 | AE（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AF-01 | 全回帰・環境差検証 | AF（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |

設計確定時と実装完了時の登録は同じ変更に含める。正式反映・実機確認の結果を混同しない。
