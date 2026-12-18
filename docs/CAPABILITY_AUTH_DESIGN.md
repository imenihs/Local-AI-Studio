# 機能別認可・利用者・承認の詳細設計（確定改訂）

設計ID D・M・N・AD（認可・承認・設定UIの部分）。2026-12-19採用。目的・合意は [PRODUCT_PRINCIPLES.md](PRODUCT_PRINCIPLES.md)、利用要求は [USAGE_SCENARIOS.md](USAGE_SCENARIOS.md)、管理IDと工程の正本は [INDEX.md](INDEX.md)。
対象は機能別公開・認可。機能の実行契約は [EXECUTION_CAPABILITIES_DESIGN.md](EXECUTION_CAPABILITIES_DESIGN.md)、自律作業は [AUTONOMOUS_WORK_DESIGN.md](AUTONOMOUS_WORK_DESIGN.md)。既存の権限を本書の採用で即時変更しない。各機能は移行・検証終了後に新認可へ切替。

## 1. 目的と採用理由

現行（984062f付近の静的照合）は studio/mcp_tools.py、integration.py、user_auth.py、chat_agent_definitions.py、git_tools.py、resource_grants.py、remote_service.py に公開・許可・確認の判定が分散。git_fetchとgit_pullの設定が共通、operator/adminによる一括閉鎖、入口ごとの確認方法の相違がある。一意の機能IDで公開設定と実行可否の根拠を管理し、AI・ユーザーが許可された操作を任意に組み合わせられる構造を採る。ロール廃止や無条件解禁ではなく、役割による入口資格と操作・対象への許可の分離。必要な操作を使えないことも不具合として検証する。

## 2. 境界と構成

入口（MCP/REST/Web UI/CLI/IDE/チャット/外部agent）→ PrincipalResolver → RequestNormalizer → CapabilityRegistry → AuthorizationService → ApprovalService（必要時）→ Reservation/Dispatcher → Adapter → EvidenceStore。
owner_id/role/credential_id/authorization結果は認証済み主体からサーバが導出し、呼出し本文から受け入れない。入口は必要最小限の変換だけを行う。ツール一覧・UIは同じ認可サービスの閲覧用評価を通すが、実行前は必ず実引数・対象実体・現在世代で再評価する。互換APIを残す場合も変換後の正規化操作を通す。内部委任・agent配送・再実行も同じ主体・実行範囲に従う。未知操作は未登録として拒否し、adminにも暗黙の許可を与えない。

### 2.1 登録データと関係

SQLiteの既存ユーザー/資源割当/予約/監査を使用し、追加情報は正規化した別テーブルで管理。概念名を以下に固定、実装ファイル・マイグレーションは対応する既存DB設計に沿う。IDは不変、名前と分離。

| データ | キー、必須属性、制約 |
| --- | --- |
| Principal（既存認証から導出） | actor_id、owner_user_idまたは明示的service_scope_id、credential_id、credential_generation、independent_categories、authenticated_channel。AIそのものを管理者にしない。委任元actorとexecutorを両記録 |
| CapabilityDescriptor（コード正本） | operation_id（不変）、feature_id、action_schema_version、resource_kind、required_category、effect_class、scope_fields、approval_floor、adapter_ids、available_predicate、params_schema、normalize/resolve関数、handler。操作ごとに実装とテストを対応 |
| capability_features | (feature_id, instance_id)、enabled、revision。instance_idはglobalまたは登録済み接続/サービスID。未設定は§4の既定。機能提供設定は権限付与とは独立 |
| capability_operations | (operation_id, instance_id)、enabled、revision。機能groupと別の操作個別スイッチ。未対応の能力ではenabled=trueでもavailability=false |
| registered_resources | resource_id、kind、display_name、adapter_id、identity_hash、config_revision、state。登録実体の正本は既存workspaces/remote target/GitHub source等。参照IDを対応づけ、パス・ホスト名・branch名だけで本人権限を判断しない |
| capability_grants | grant_id、principal_kind（user/service/credential）、principal_id、operation_id、resource_id、constraints_json、effect（allow/confirm/deny）、budget_profile_id、valid_from、expires_at（永続はnull）、enabled、revision、issued_by。scopeは操作のschemaで検証。resource種類とoperation不一致を拒否。対象・操作ごとに独立行で設定 |
| capability_profiles | profile_id、改訂番号、表示名、実際に付与する個別operation_idsと対象制約のテンプレート。適用内容を展開し、明示的に保存したgrant行を正とする。後から操作追加しても既存利用者へ自動で増えない |
| authorization_revision | global_revision、resource_idのgeneration、principal/credentialのgeneration。認可変更・失効・割当変更・実体変更を原子的に反映 |
| approval_requests / approval_receipts | request_id/receipt_id、principal/credential generation、operation_id、resource_idとidentity_hash、正規化引数digest、対象基準（SHA等）、許可範囲、policy_revision、予算、expires_at、状態、human_actor_id、発行・消費時刻。承認はサーバ生成の証跡のみ |
| operation_runs | operation_idempotency_id、actor_id/owner_id、operation_id、resource_id、identity_hash、request_digest、policy_revision、grant_id、approval_receipt_id（該当時）、reservation_id、execution_id、timestamps、state、result_ref。処理の意図と実結果を分離 |

既存dev_workspace_grants/claim_history/grant_revisions/reservationsは対象への割当・排他・実体束縛の正本。grantだけで他者に割当された資源を使えない。既存dev_grant_confirmations（資源帰属用）と操作承認を混同しない。所有者が不要なシステム操作は管理権限と登録されたservice_scopeで明示。新規ユーザに共有キーを配布しない。

### 2.2 スコープの正規化

対象は登録ID（workspace、SSH/agent target、GitHub repository、model/server、個人project、job/candidate、設定範囲等）。操作ごとに必要な全scopeをDescriptorで指定。repoはrepo実体＋完全なref（src/dst/upstreamを別属性）、pathは登録ルート相対正規化＋実体検査、candidateはownerとrevision/hash、送信は登録dest_id＋送信データ種別、実行はenvironment_idと副作用クラス。利用者が許可設定で対象集合を指定すると保存時に登録済みIDへ展開する。未登録の将来資源を暗黙に許可しない。
scopeは許可行ごとにAND（全条件一致）で評価。異なる許可行からbranch/path/destの断片を組み合わせて許可を作らない。パスprefixはセグメント単位、refは完全一致または登録した明示パターン（wildcardの意味を表示）、変更前後の対象を検査。basename・文字列部分一致で安全性を判定しない。秘密/ルート外/所有者違いは既存保護を保持し、読み取り可能な実際の対象だけ返す。

## 3. 操作レジストリ（正規IDと互換入口）

操作IDを定義し、それぞれ個別に公開・付与・承認を設定できる。以下の集合を初回登録する。feature列は表示/提供グループ、各IDのenabledも独立設定する。カンマ区切りは独立操作。将来追加はDescriptor・schema・handler・認可テスト・移行表に登録してから公開。既存tool名は互換aliasとして維持し、汎用toolの内部operationまで正規化する。

| feature | operation_id | 対象、既存入口の例 |
| --- | --- | --- |
| source | source.list, source.search, source.read, source.instructions | workspace/remote target、list_workspace_files/read_workspace_source、SSH list_files/read_files/read_file_page/search_text/read_instructions |
| candidate | candidate.create, candidate.read, candidate.edit, candidate.delete_path, candidate.diff, candidate.discard, candidate.edit_test | owner/task/base/candidate、submit_development_job/submit_supervisor_patch/submit_candidate_patch/read_candidate_source、apply_files |
| task | task.start, task.read, task.continue, task.cancel, task.retry, task.workflow, task.reject | owner/project/task、list/get jobs/events/diff、workflow/start/resume/cancel、delegateセッション |
| model | model.infer, model.delegate, model.diagnostics, model.benchmark, model.update | model/server/owner、delegate_*、VRAM測定/モデル更新 |
| execution | exec.inspect, exec.test, exec.cancel, exec.cleanup, exec.status | target/environment/candidate、probe/repo_state/run_checks/collect_diff/cancel_checks/remove_worktree/cleanup（各aliasの副作用に応じsource/git/candidateへも対応） |
| git | git.status, git.log, git.diff, git.fetch, git.pull, git.branch_create, git.branch_delete, git.checkout, git.commit, git.push, git.revert, git.pr_create, git.merge, git.verify | repository/ref/target/remote、Gitツール、github_*、Web UI Git |
| release | release.plan, release.apply, release.rollback | candidate/target/environment, exact SHA/manifest, approve/promotion |
| data | data.chat_read, data.chat_write, data.document_read, data.document_write, data.memory_read, data.memory_write, data.export | 本人project/chat/document、添付・検索・記憶。各削除・インポート・共有は別IDとして登録 |
| external | external.web_read, external.send, external.cloud_infer | dest/data_class、read_web_page/summarize/fetch_url_raw、モデル外部転送を含む |
| service | service.status, service.restart, service.backup, service.restore, service.agent_register, service.agent_revoke | 登録済みservice/agent、studio_status/restart、バックアップ |
| admin | admin.user_manage, admin.credential_issue, admin.credential_revoke, admin.resource_assign, admin.feature_set, admin.grant_set, admin.audit_read | 設定・登録・割当、保存先はローカル管理面 |

「probe/repo_state等」の複合操作は取得される全情報に必要な権限を照合する。複数副作用を伴う便利操作は要求された原子操作の集合を事前展開し全て許可される場合に実行。現在あるoperationで未マップのものは旧経路の機能単位移行対象として洗い出し、黙って消したり新経路で許可しない。任意コマンドをgit/設定/本番変更の認可迂回に利用できないよう実行環境を分離する（AK）。

## 4. 初期値、付与・確認規則

実装済み・検証済み能力の公開スイッチは管理者が対象ごとに変更可。新しい機能・対象・資格は初期付与なし（implicit deny）。登録画面で次の既定プロファイルを選べる。本人操作は認証と対応カテゴリ、本人所有の範囲を条件に付与。外部対象は割当と明示設定により付与。権限付与と別に実行時確認の初期値を決める。未登録/非対応/未検証能力はavailable=falseであり、grantがあっても実行できない。

| 操作群 | 新規対象への推奨付与時の確認 | 理由・個別設定 |
| --- | --- | --- |
| 本人状態・本人資料、対象読取・検索・git読取、実行状況 | allow | 読取り・内部閲覧、対象/所有者制約。本人データの日常保存も明示された本人機能内でallow |
| 候補作成・編集・差分・候補内削除、定型/選択検証、内部モデル委任、task操作 | allow | 候補/対象/予算の境界内。既存回帰試験の変更・候補丸ごと破棄は別操作でconfirm |
| git.fetch, git.branch_create, git.commit, git.checkout | 個別付与時allow（対象・候補を固定し破壊しない場合） | fetchの登録先限定、commitの差分・秘密検査、checkoutは未保存保全。pullは別設定 |
| git.pull, git.revert, git.branch_delete, git.pr_create, git.push, git.merge | confirm | 他の変更・消失・外部送信を防ぐ。許可したref/destと事前確認。特定dev branchへのpush等は個別設定で事前包括許可を選べるがmain/保護refの承認床は維持 |
| release.apply/rollback、service.restart/restore/revoke、データ削除・外部送信・外部モデル利用 | confirm | 実環境・不可逆/外部副作用。対象/操作/範囲の明示同意。release.applyの既存認可済み例外のみ移行時に保持 |
| admin.*、資格発行・失効・操作許可変更 | confirmかつ管理者の認証された設定操作 | 自己権限の拡張・誤付与防止。通常MCP/AI操作からの権限変更を既定提供しない。登録済みの人間承認窓口・管理セッションを使用する。管理設定経路の既存条件は現行維持 |

明示許可されていない操作は許可プロファイルに含まれない。表のallowは「全員へ自動で付与」ではない。許可範囲の承認床はリスク（保護対象・外部公開・利用者設定）で決める。保護refのmerge/本番deploy、ユーザ管理等の既存明示承認を弱めない。高リスク操作の承認床緩和は別の採用設計/明示設定。現在の設定値の移行は§7を正とする。

### 4.1 判定アルゴリズム

1. 認証/credential世代/入口カテゴリ/独立権限・状態を照合。不明は認証失敗。正規化成功、操作Descriptor登録、feature＋operationのglobal/instance提供確認（明示無効優先）。
2. 登録資源、所有者/割当、期限、実体、入力schema、要求された全scopeを検査（他人/非公開対象は同一非存在応答）。認可障害は安全側停止。
3. 所有者本人または明示service scope、操作、対象、全scope、期限が一致するgrantを抽出。明示deny最優先、次にconfirm、allow。不一致はimplicit deny。承認床とgrantのうち厳しい方を採用。複数許可をつないで1要求を合成しない。カテゴリ許可だけでは実行不可。
4. 予算・同時実行数・予約・基準/競合・候補/検証条件を検査。承認が必要ならrequest_idを生成して待機。実行時には再認証・現revision・対象・承認証跡・予約を原子的に検査/消費後にdispatch。接続先側でも実行許可と実体を再検査。
5. 全結果を監査・状態管理へ返す。利用者向け拒否コード: AUTH_REQUIRED、CATEGORY_DENIED、FEATURE_DISABLED、OPERATION_UNAVAILABLE、RESOURCE_NOT_AVAILABLE、OPERATION_DENIED、APPROVAL_REQUIRED、BUDGET_EXHAUSTED、RESOURCE_BUSY、BASE_CHANGED、AUTHORIZATION_UNAVAILABLE。表示・一覧では非許可対象の存在/パスを漏らさず、認可済み管理画面では理由・変更方法を提示。

## 5. 承認と失効（AD・M）

- 許可済みallowは呼出しごとの確認を行わず、AIが連続実行可能。confirmはAIのconfirm=true、会話中の「はい」等の文字列だけでは成立しない。信頼済みUI/API/CLIで本人が、操作・対象・ref・外部送信先・差分/副作用・予算・有効期限を確認して発行する。MCPクライアントは承認待ちと操作IDを受け取り、正規管理画面への導線を提示できる。AIに管理者の資格を渡さない。
- 単発承認は正規化引数digest、リソース実体、基準SHA/候補digestに束縛する。短命（既定300秒）、一回消費、同じidempotency_idの照会を再実行と扱わない。範囲承認は操作集合・固定対象/branch/dest、時間・資源合計・終了条件で束縛し、判定済み候補操作等の許可を繰り返し利用可。具体内容を事前確認すべき本番/保護ref操作は単発の署名済み差分へ限定する。承認時間も予算と独立の待機状態。
- 権限・資格・対象割当を変更→revision/generation更新→未開始の予約/承認は無効化→新規受付拒否。実行中は再評価し、許可を失った操作の新たな副作用を止め、abort可能なものは停止要求、原子的操作は完了/復旧まで状態監視。失効後の停止・回収は監督サービスの限定されたcleanup/stop能力で行い、通常の認可失効を理由に実行中処理の停止を妨げない。未終了で再割当しない。終了証拠、作業ツリー回収、結果回収の既存予約契約を保持。既に発生した副作用を未実行に書き換えない。
- 管理者も他者データを自動閲覧しない。個別利用者の開発・チャット・管理カテゴリは独立、チャット権限のない開発者が開発内推論を利用可。横断参照は本人user_id/project_idと対象機能を両方照合。資源再割当後の旧チャット/ジョブ/差分は元所有者の履歴であり、新所有者に自動移転しない。実体スナップショット・残存一時ファイル・キャッシュ・索引を再割当前に回収/隔離。監査・保守は個別権限で最小限のメタデータ、秘密本文は返さない。

## 6. API/画面契約（N・AD）

API名は実装時のモジュール構成に合わせるが契約を固定。GET capabilities（本人が利用可能な操作と対象、理由を返せる範囲）、GET admin/features/grants（管理者認証）、更新はrevision付きPATCH/PUT（競合409、dry-runで差を表示）、POST approval_requests/{id}/decision（人間のセッション専用）、GET operation_runs/{id}、POST operation_runs/{id}/cancel。管理者の設定保存は既存保存・ネットワーク条件を保持し、サービス資格からの自己付与不可。設定の正本はDB/登録設定、配布configには実値を保存しない。
画面は従来の設定パネルに「機能」「操作」「対象・branch/送信先」「主体」「許可（未付与/拒否/通常許可/確認付き）」「実効理由」を表示。機能全体無効と個々の操作を区別。接続先の選択で登録対象・実効能力と予算が見える。会話中は次の操作・承認カード・実行結果、停止/続行を同じ作業文脈に表示。開発権限だけのユーザには開発画面提供、チャットを必須にしない。既存の入口・戻る・保存単位はREMOTE_UX_DESIGN/UI_LAYOUTの契約を維持。

## 7. 移行と受入

1. 登録表の全操作対応（全入口・内部handlerのcoverage表）を作成し、旧ルートの実際のfeature/権限/確認/対象を机上とテストで採取（秘密値を読み出さない）。legacy matrix＋新認可のshadow評価を比較する。既定値と明示設定、共有資格と個別認証、入口差を識別。
2. 既存ユーザーと明示設定の許可を資源・操作別に変換。旧allow_git_pullはfetch/pullにそれぞれ同じ現行許可と確認条件を生成、allow_auto_promoteは現行対象・モード・検証条件の範囲という互換属性に限定。曖昧な主体/未登録対象は新grantを生成しないで差を提示。旧全体閉鎖を個別許可付与の候補にするが自動許可しない。既存監督資格の利用を壊さないよう、同等権限の明示サービス主体へ移行してshadow一致を確認。個別利用者に暗黙admin付与しない。
3. 全入口の同一operationで認可・確認・監査が一致する機能単位に切替。切替済みに旧判定のOR許可を残さない。切替前は現行を保つ。設定/DBをバックアップ、世代と機能切替状態を永続化、ロールバックで新grantを旧境界に加算しない。必要な操作を許可し忘れていないことも試す。

受入 D/M/N/AD: (a) 同一ユーザー・repoのfetch可/pull不可、branchA commit可/B不可、別repo不可、push先違い不可をMCP/REST/UI/IDE/チャット/agentで確認、(b) 無効化した一操作だけ拒否し他は継続、(c) actor/owner/branch/dest/候補digest偽装・別入口・期限切れ/世代不一致・承認再使用が拒否される、(d) 利用者A/B/C/Dの組合せ、owner adminの他者参照不可、本人横断可、既存実効権限と移行差が明示、(e) 操作完了前の失効・再割当・再起動で予約と副作用が失われず、(f) UIから単発/範囲承認・拒否・取消・続行ができ連続allowで追加確認なし。機能別の正常系/異常系/実機認証後画面を記録する。
