# 実装管理

> 確定設計の実装チェックリストの正本。LEGACYの状態は移管元の時点の記録であり、現在のソースを再検証した結果ではない。
> 設計IDの採番・工程間の引継ぎは [INDEX.md](INDEX.md) から参照する開発規約に従う。
> ドラフトの候補投入など既存作業の移管も含む。設計未確定の項目は、確定設計として実装を指示するものではない。

## 実装チェックリスト

完了欄は現行版の根拠を照合して更新する。旧記録の完了・未完了・後続変更の可能性は状態欄に保持し、未照合を完了扱いしない。
旧21項目の番号と根拠、後続の残作業を引き継いだ。旧文書の原文は移管前のGit履歴を参照できる。

| 完了 | 設計ID | 対象・項目 | 詳細設計への参照 | 状態・根拠・残作業 | 動作確認への引継ぎ |
| --- | --- | --- | --- | --- | --- |
| 部分確認 | A-01 | MCP候補方式維持、正式反映はローカル承認 | A（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18現行照合・同日更新: 候補方式は実働。auto_promote有効化（config.local.json）により、related/none検証の候補は承認なしで正式反映・コミットされるのが現行の確定運用。full検証はneeds_reviewで止まりローカル承認が要る。旧記述「正式反映はローカル承認」はfull分にのみ当てはまる | VERIFICATION.md |
| 未照合 | C-01 | 修正はどんどん、操作を止めない、Claude主導、委任時のみ細かい確認 | C（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：完了（運用ルール）／現行再照合未実施；CLAUDE.md、DEVELOPMENT_PROCESS §7；旧#11、2026-12-13の照合。残: なし（継続運用） | VERIFICATION.md |
| 確認済み | G-01 | 他プロジェクトにもCLAUDE.md/AGENTS.mdを読んで開発 | G（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；`studio/project_instructions.py`、jobs経路とdelegate_*経路へ注入、test_external_workspace・test_delegate_workspace；旧#1、2026-12-13の照合。残: なし | VERIFICATION.md |
| 確認済み | G-02 | delegate_*ワークスペース引数 | G（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18更新: T-03でfiles本文供給・manifest・追加取得ループを実装し実機確認済み。指示書注入・SHA記録も確認。残: なし | VERIFICATION.md T-03 |
| 確認済み | H-01 | GitHub経由不要、MCP直接 | H（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；deterministic_patch / git_pull、git_commitパス解決修正（test_git_tools）；旧#13、2026-12-13の照合。残: なし | VERIFICATION.md |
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
| 確認済み | P-02 | 監査ログローテーション・保持上限 | P（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 後続記録：実装・health実効90日確認済み／長期実効未確認；旧#15の未実装記録から更新。VERIFICATION.md 2026-12-16、9386026。 | ログ保持・期限切れ削除 |
| 未照合 | Q-01 | 日本語コメント（既存ソース全体） | Q（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：未完了／残作業確認要；新規ファイルは対応済み。既存は並行作業中で、app.py・jobs.py・git_tools.py・project_instructions.py・test_runner.py・workflows.pyは日本語コメントほぼ0；旧#6、2026-12-13の照合。残: 既存全ファイルへの追加完了と件数確認 | VERIFICATION.md |
| 部分確認 | R-01 | 1ファイル1000行上限、機能分割、階層整理、Web UIも同様 | R（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18現行照合: app.py 329行（分割済み）、client_agent.py 485行、github_sourceはパッケージ分割済み、index.html 13行＋index-*.js分離済み。Pythonで1000行超過はintegration.py・user_auth.pyの2件のみでR-02で解消。2026-12-18 R-02でremote.js・remote-settings.js・各CSS・dev.htmlインラインscriptを分割し全て1000行未満。2026-12-18に600〜764行のPython 9件も分割済み（v0.34.4）。 | VERIFICATION.md R-02行 |
| 進行中 | R-02 | app.py・chat_agent.py等の機能分割、Web UI階層整理 | R（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18 chat_agent分（v0.34.1）＋app.py等分（v0.34.2、4bbf2b5）: integration.py 1146→651行（MCPツール定義をmcp_tools.py 80行、専門家委任・Web取得をdelegate_service.py 477行へ）、user_auth.py 1010→928行（ローカルCLIをuser_auth_cli.py 100行へ、_cliは互換ラッパ）。モーダル送信文言を実態化（GPU計測は非表示、ログイン、資料は選択を反映）。関係回帰703件合格・skip20、再起動後health 0.34.2。認証後本番画面の通し確認は未実施。2026-12-18 Web UI分（v0.34.3）: dev JSON直書き3欄を意味欄化、remote設定全体保存を上部バナー1入口化（編集欄は一覧反映・未保存）、remote.js 2074→686+659+732行、remote-settings.js 1285→895+161+232行、dev.htmlインラインscript→dev-core/jobs/workflows.js、各CSSを3分割、UI_LAYOUTボタン全量更新。関係テスト423件合格・skip4（ローカル環境）。認証後本番画面の通し確認は未実施。2026-12-18 Python分（v0.34.4）: 600〜764行の9件（resource_grants・fixed_operations・git_tools・engine・resident・chats_api・exit_ops・model_updates・remote_settings）を機能分割し全て600行未満、agent_bundle収録追加。基準失敗2件（remote.js分割後の単体読込テスト）修正とlog_tail失敗要約保持を含む。関係テスト427+316+257+248件合格。認証後本番画面の通し確認は未実施。残: なし（R-02対象範囲）。 | 関係回帰（VERIFICATION.md R-02行） |
| 未照合 | S-01 | docs古い記述の統合整理 | S（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；DEVELOPMENT.md正本化、v07_design.md削除（ローカル）、docs/README.md索引；旧#8、2026-12-13の照合。残: v07_design.md削除がリポジトリ未反映（削除push未実施） | VERIFICATION.md |
| 未実装 | S-02 | CLAUDE.md の導入概要化とGit管理 | S（INDEX.md / DESIGN_RECORD.md） | 旧#9の除外運用を2026-12-18ユーザー指示により改訂。最新概要候補 eaca72771e0b4418b00e2d6536174245。ローカルGit除外のため自動反映できず、除外解除・候補反映・Git登録が残作業。以前の短文候補は後継案で置換。 | 実装完了時に VERIFICATION.md に確認項目を登録 |
| 進行中 | S-03 | 既存文書の参照一元化・旧複製整理 | S（INDEX.md / DEVELOPMENT_PROCESS.md） | 2026-12-18：プロジェクト直下およびアプリ内の文書を照合し、導入・設計・操作・状態・履歴の責務を整理。反映コミット 50f196b、d64a07a、c2e1375、f928d4c、a1d153b（導入・旧資料・本体側文書・IDE仕様・定量条件と操作契約）。残: S-02のGit管理化、各旧操作仕様と現行実装の未照合値、全体の最終重複監査。 | VERIFICATION.md |
| 未照合 | T-01 | AI主導調査・推論基盤の6段階 | T（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18: 第1段階をDESIGN_RECORD §21へ確定移動し、T-02〜T-11を登録。実測: delegate既定thinkingで120〜180秒deadline超過・部分回答なし〜切断、files本文未注入。第2段階以降はドラフトに残る | 比較試験の設計待ち |
| 未照合 | U-01 | 候補の棚卸し、不要候補の判断 | U（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18時点: 直近needs_review 50件中、統合済み破棄可28件・レビュー待ち22件（auto-promote失敗2件含む）。破棄判定は明示許可待ち | 棚卸し・保持確認 |
| 未照合 | V-01 | サイズ境界の維持、分割、エラー理由の提示 | V（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧設計判断・実装記録あり／現行再照合要；DESIGN_RECORD.md §18。 | 容量・継続取得検証 |
| 未照合 | W-01 | Web UI管理と許可ネットワークによる制限 | W（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；`/remote`設定画面、remote_settings.py、DEFAULT_ALLOWED_NETWORKS、テスト17件；旧#5、2026-12-13の照合。残: なし | VERIFICATION.md |
| 未照合 | W-02 | 配布configのallow_git_push・鍵パス、環境固有値の正本分離 | W（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18照合: 配布config.jsonはMCP読取不可のためallow_git_push明記・鍵パス一般例化は未確認。コード既定False、設定分離（local_config）と実値検査テストの存在は確認。許可ネットワーク既定値のコード直書きと鍵パス入力の根本修正が残点 | 安全設定実効検証 |
| 未照合 | X-01 | ブランチ1本、分かれたら合流 | X（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧記録：実装済み／現行再照合未実施；feat/external-workspaceへ合流済み、CLAUDE.md・DEVELOPMENT_PROCESS §8に明記；旧#10、2026-12-13の照合。残: PR #1クローズ、mainへの合流判断 | VERIFICATION.md |
| 未照合 | X-02 | main統合・PR #1の処理 | X（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 旧棚卸し：判断待ち；mainに自動反映しない。 | 統合後回帰 |
| 確認済み | Y-01 | 固定テストプロファイルの実効確認 | Y（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18確定: 固定テストプロファイルは外部プロジェクト用で仕組みは実装済み。外部ワークスペース未登録のためhealthのtest_profilesが空なのが正常な状態であり、不具合ではない。未設定時はskippedと理由を明示し合格と偽らない。自己ワークスペースは固定コマンド経路で成立し、全回帰1361件・skip49と無関係。ダミープロファイル定義は自己検証を弱めるため行わない。外部プロジェクト登録時は登録手順の一部としてconfig.local.jsonへプロファイル定義し実ジョブで確認する（DEVELOPMENT.md §9）。OfficeKeepはSSH改修で外部プロジェクト登録に当たらない | VERIFICATION.md Y-01 |
| 確認済み | Z-01 | CHANGELOG版順序・候補番号管理 | Z（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 2026-12-18実施（v0.34.6）: 旧候補節0.7.4・0.8.0を末尾アーカイブ直前へ版数降順で移動し、版運用注記を実態へ合わせた。履歴削除なし。関係248件合格・skip18 | VERIFICATION.md Z-01 |
| 未照合 | AA-01 | バックアップ・復元 | AA（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AB-01 | モデル更新 | AB（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AC-01 | 画像・ファイル添付 | AC（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AD-01 | 実モデル・チャット・推論・外部接続 | AD（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AE-01 | IDE連携 | AE（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |
| 未照合 | AF-01 | 全回帰・環境差検証 | AF（DESIGN_RECORD.md / DESIGN_IN_PROGRESS.md） | 既存所管設計あり／実装範囲再照合要；DESIGN_RECORD.md §20、VERIFICATION.md既存項目 | 該当する設計IDの動作確認 |

| 実装済み | T-02 | 委任セッション記録（状態・試行履歴・部分回答・継続入口） | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定。部分回答保持は既存、セッション化が残作業 | T-02 |
| 実装済み | T-03 | 文脈manifestと切り捨て明示、files本文供給、追加取得要求ループ | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定・実装。2026-12-18残務修正（v0.34.5）: ceiling未importとトークン予算の文字数換算を修正、files範囲指定、切り捨て時索引、入れ子ワークスペースの指示書継承、追加取得結果の積み上げ。実機で大きなファイルの未供給範囲を索引から特定し追加取得2往復でcomplete確認 | T-03 |
| 実装済み | T-04 | 期限予算（役割固定秒廃止・予算クラス・進展連動延長・資源待ち分離） | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定。実測根拠はDESIGN_RECORD §21 | T-04 |
| 実装済み | T-05 | 訂正ループ（JSON・根拠参照・編集アンカーの差し戻し、最大3回） | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定 | T-05 |
| 実装済み | T-06 | 却下理由の記録と継続・後続委任への文脈注入 | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定。Uと接続 | T-06 |
| 実装済み | T-07 | 固定役割の既定値化（目的自由記述による雛形上書き） | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定。model/thinking上書きは既存 | T-07 |
| 実装済み | T-08 | 進捗フェーズと資源制約の構造化表示 | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定 | T-08 |
| 実装済み | T-09 | 結果エンベロープ（根拠参照・未確認・試行履歴） | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定 | T-09 |
| 実装済み | T-10 | 意味判断代行の棚卸し表確定とdelegate経路の撤去 | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定。チャット経路は第2段階 | T-10 |
| 実装済み | T-11 | 比較試験（課題10件以上・現行/改善経路・ベースライン実測） | T（DESIGN_RECORD.md §21） | 2026-12-18設計確定。品質基準数値は実測後確定 | T-11 |

| 実装済み | T-12 | チャットSSH調査経路の意味判断代行撤去（正規表現分類・固定資料選択・Blade直接回答・追加ツール封鎖・mode/thinking/生成上限固定） | T（DESIGN_RECORD.md §22） | 2026-12-18実装（v0.34.7）: engine固定調査経路を撤去しモデルが通常ツール経路で調査。ssh_researchは廃止明記。関係273件合格。認証後本番画面の通し確認は未実施 | T-12 |
| 未実装 | T-13 | auto固定工程（一次案→専門案→最終統合）の既定値化と専門モデル自律委譲 | T（DESIGN_RECORD.md §22） | 2026-12-18設計確定。品質比較実測が未決事項 | T-13 |
| 未実装 | T-14 | SSH取得基盤拡張（バイト単位ページ取得・全文検索・取得範囲/続き位置明示・SHA互換） | T（DESIGN_RECORD.md §22） | 2026-12-18設計確定 | T-14 |
| 未実装 | T-15 | 読取専用コマンド環境（隔離実証後に確定） | T（DESIGN_RECORD.md §22未決事項） | OS隔離の実機実証と隔離範囲のユーザ判断待ち。実証まで任意コマンド禁止を解除しない | T-15 |

設計確定時と実装完了時の登録は同じ変更に含める。

2026-12-18 T第1段階実装記録（v0.34.0）: T-02: 2026-12-18実装: studio/delegation_session.py SessionStore（runtime永続・直近200件）、get_delegation_session追加。実機でセッション取得確認 / T-03: 2026-12-18実装: files本文供給・manifest（SHA・範囲・切り捨て理由・取得方法）、fetch_requestsループ（上限5）。実機で本文供給と切り捨て明示を確認 / T-04: 2026-12-18実装: quick120/standard300/deep600、進展時1回50%延長、waiting_resource分離。関係テスト合格 / T-05: 2026-12-18実装: JSON/根拠参照検証の差し戻し、同一エラー反復で打ち切り、原文+parse_error返却。単体テスト合格 / T-06: 2026-12-18実装: reject_delegation_session、継続時に前回依頼・前回回答・却下理由を注入。実機で却下記録確認 / T-07: 2026-12-18実装: purpose/acceptance自由記述、model/thinking上書き維持 / T-08: 2026-12-18実装: phase（waiting_resource/generating等）をエンベロープとセッションに記録 / T-09: 2026-12-18実装: status/answer/evidence_refs/unconfirmed/attempts/context_manifest/continuation / T-10: 2026-12-18実装: MEANING_JUDGMENT_INVENTORY確定、役割固定deadline・temperature固定・URL自動取得切り捨て・本文破棄を撤去。チャット経路は第2段階 / T-11: 2026-12-18実施: 改善経路10件全件complete（thinking=false・quick、12.7〜118.0秒）。ベースラインは旧経路実測（既定thinkingで120〜180秒超過・部分回答なし〜切断、files本文未注入）。同一条件A/Bと品質基準数値は未確定。認証後本番画面の通し確認は未実施のため、実機確認済みとは扱わない。正式反映・実機確認の結果を混同しない。2026-12-18現行照合では42件中、確認済み3件（G-01・H-01・P-02）、部分確認25件、残作業・未確認14件であり、全件を完了扱いしない。
