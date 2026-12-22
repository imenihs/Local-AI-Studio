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

## 8. 移行スライス記録 §67 主体別grantの既存等価部分（主体×操作の明示拒否）（2026-12-20 確定）

設計ID: D（D-01）。DESIGN_RECORD.mdが候補パッチ上限（200KB）を超えたため、本節は個別詳細設計である本書へ置き、DESIGN_RECORD §55〜§66の後続として同じ通し番号で追う。§65第十一スライスの後続。確定契約は [CAPABILITY_AUTH_DESIGN.md](CAPABILITY_AUTH_DESIGN.md) §2・§2.1・§4.1・§7を正とし、本節は既存の主体解決（認証ミドルウェアのprincipal、個別ユーザーの割当・所有者判定、共有資格の区別）と等価な範囲で、主体×操作の明示拒否を共通判定へ置く移行スライスの範囲を確定する。新しい許可は発明せず、未設定時の既存実効を変えない。制限は事故防止（特定の主体だけ止めたいのに資格失効か全体スイッチしかないこと、誤記した無効設定が黙って無視されて止めたつもりになること、呼出し本文の申告で主体を偽装できること）の具体根拠があるものだけに置く。confirm付与・allow付与・単発/範囲承認は後続で置き換える。

- あるべき姿: 操作は主体・対象・操作の組で許可を設計でき、特定の主体に対する特定の操作だけを理由付きで止められる。主体は認証済み主体からサーバが導出し、呼出し本文からは受け入れない。AIと所有者が許可された操作を自分で選んで実行できることは維持し、許可済み操作へ追加確認を増やさない。明示拒否は§4.1どおり最優先である。
- 現状との差: §55〜§65で機能/操作スイッチと資源×操作の明示拒否は全入口へ配線されたが、主体の次元が共通判定に無く、止める単位は機能・操作・資源全体か、資格の失効・割当剥奪しかない。主体解決自体は認証ミドルウェア（mcp_key・api_key・gateway_key・gateway_user・user）とチャットscopeにあるが、共通判定は主体を受け取らない。
- 対策の判定: ローカル上書き（config.local.json）の`development.capability_principal_operations`に`{principal_id: {operation_id: 真偽または{"until": ISO8601期限}}}`を置けるようにする。配布configには書かない。未設定・定義なしは既存実効の維持であり、定義の欠如を拒否と解釈しない（既存のカテゴリ・割当・所有者判定が正であり、本節はその上への明示拒否のANDである）。明示`false`と期限内の期限付き拒否だけが、その主体×操作を共通判定で理由付きで止め、期限後は拒否なしとして既存実効へ戻る。`true`は新規付与ではなく無操作であり、既存ゲート・割当が無ければ従来どおり止まる。principal_idはサーバ導出のみとし、共有資格は`service:mcp_key`・`service:api_key`・`service:gateway_key`、個別ユーザーは不変user_idによる`user:<user_id>`とする。中継経由（gateway_user）と直接ログイン（user）は同一user_idで同一主体とし、入口channelの差を主体にしない。role別の主体は発明せず、既存カテゴリ判定を正とする。未知のprincipal_id・operation_idは無効化に使わずhealthへ出して落とさない。不正の粒度は資源版（§61・§64）と同型とし、主体側マップ不正は当該主体の全操作、操作値・期限不正は当該操作のみ、マップ自体不正は主体を指定した判定を理由付き実効無効とする。healthへ既知主体（service 3件とDB登録user全件。ユーザ名は出さずuser_idのみ）・明示拒否・期限切れ・不正・未知を出す。DB読取に失敗した場合はhealth等の診断を落とさず、user主体への拒否設定がある場合だけuser主体の操作を理由付きで止める。
- 強制範囲の判定: 認証ミドルウェアが確定したprincipalをPrincipalResolver状態（contextvar）へ入れ、共通判定（authorize_alias・authorize_operation）は明示principal_ids引数があればそれを、無ければResolver状態を読む。これによりMCP・REST・Web UI・IDE・データ操作の既存共通判定入口すべてへ同じANDが効く。チャット入口はscopeのowner_idから`user:<owner_id>`を明示し、共有資格（unrestricted）はResolver状態のservice主体を使う。状態読取（health・status）は§57どおり診断入口として対象外とし、認証・管理設定保存・エージェント内部配送（public・agent主体）も対象外を維持する。既存の所有者・割当・admin・実行前確認判定は置き換えず、必要条件ゲート（allow_*）の他入口での扱いは§58どおり変えない。Resolver状態はリクエスト単位で設定・復元し、バックグラウンド実行へ主体を持ち越さない（実行時再判定はD-02）。
- 受入条件: 未設定時は既存実効が変わらないこと。明示拒否で対象主体×操作だけが理由付きで止まり、他主体・他操作は継続すること。期限付き拒否が期限内で止まり期限後に既存実効へ戻ること。`true`で既存ゲート無効の操作が通らないこと。主体が呼出し本文の申告では変わらないこと。不正値・マップ不正が上記粒度で理由付き実効無効になること。未知キーがhealthに出て無効化に使われないこと。状態読取が読めること。関係テストが通り、再起動後healthで主体別状態が確認できること。
- 残り: confirm付与・allow付与、単発/範囲承認・失効（D-02）、既存テスト編集許可を戻す判断、改善連鎖出口条件、認証後本番画面の通し確認は未実施として分けて記録する。Local AIレビュー委任（gemma・thinking無効・quick）はモデル読込で予算超過し判定本文未到達のため不採用として記録し、判定は開発側で確定した。

## 9. 移行スライス記録 §69 単発承認の既存等価部分（チャット確認保留の束縛と失効）（2026-12-20 確定）

> 旧版（一部）: 会話の同意語で承認を成立させる手順と、保留を再起動で消す扱いは§12（§72）で置き換えた。300秒の期限、引数全体・候補差分への束縛、一回消費は§72でも有効。

設計ID: D（D-02）。§67・§68の後続。確定契約は本書 §5・§7を正とし、本節は既存のチャット確認フロー（confirmation_required提示→ユーザーの明示同意がある次ターンでのconfirm、同一ターン自己確認拒否、同意語判定、一回消費）を単発承認の既存等価部分として、§5の束縛・短命・一回消費へ寄せる移行スライスの範囲を確定する。新しい確認を許可済み操作へ増やさず、確認が既に要る入口の提示と実行の一致だけを強める。制限の根拠は事故防止（提示した内容と違う内容がconfirmで実行されること、古い提示を根拠に同意の鮮度が無いまま実行されること）であり、操作自体の禁止ではない。

- §68照合記録: 中核棚卸し（D-02・N-02・M-04・A-02・C-02・O-02・AK-01/T-15・AD-02・Y-02・認証後本番画面通し確認）と照合し、本スライスは中核D-02の第一スライスとして「進める」と判定する。Tの新規後続は立案せず、委任基盤の改善連鎖を最優先にしない。ユーザーの明示要求（中核優先・許可済み操作への追加確認を増やさない）と安全原則に反しないことを確認した。
- あるべき姿: 確認が要る操作は、提示した操作・対象・引数・候補差分と同一の内容だけが、同意の鮮度がある間に一回だけ実行できる。引数や差分が変われば確認からやり直しになり、時間が経てば再提示が要る。許可済み（allow）操作は呼出しごとの確認なしに連続実行できる現行を維持する。
- 現状との差: 保留記録は作成時刻を持つが期限判定が無く、古い提示でいつまでもconfirmできる（§5は単発承認を短命・既定300秒とする）。確認キーは入口ごとに粒度が違い、実行系は引数全体のdigestに束縛される一方、承認・却下は候補IDのみで候補差分（diff_hash）に束縛されず、operatorのジョブ投入・候補パッチはgoal/filesのみでパッチ本文等の引数全体に束縛されない。提示後に差分・引数が変わってもconfirmが通る経路がある。
- 対策の判定: (1) 保留へ§5既定の300秒期限を付け、期限切れのconfirmは保留を消して理由付きで拒否し、confirmなしの再提示を要求する。confirmation_required応答へ有効秒数を出し、提示側が鮮度を判断できるようにする。期限は固定件数上限ではなく確定設計§5の既定値であり、承認待ち時間は作業予算と独立に扱う。(2) 確認キーを引数全体（confirm自体を除く）のdigestへ統一する。承認・却下は候補IDと提示時点のdiff_hash、再試行は候補IDとgoal、テスト実行は候補IDとprofile、ジョブ投入・候補パッチは引数全体を束縛し、実行系の既存digest方式は同型として共通化する。本文はdigestにだけ入り、保留記録・要約・監査へ残さない。(3) 同意語不一致・否定発言では保留を消費せず、期限内なら同意を得て再実行できる現行を維持する。成功時は一回消費し、同じconfirmの再実行は提示記録なしとして拒否する。(4) 並行提示は内容digestが違えば別保留として共存し、古い提示のconfirmはその内容と一致する場合だけ通る。同一内容の再提示は最新提示を正とし、期限も再提示時点から数える。(5) 再起動で保留が消える現行は、再提示を要求する安全側の倒し方として維持し、永続化は承認証跡（approval_requests/receipts）の本実装と合わせて後続とする。
- 対象外の判定: 範囲承認（操作集合・固定対象・時間/資源合計の束縛）と、confirm付与・allow付与の設定次元は後続とする。満たす承認経路が全入口に無いまま設定次元だけを足すと、確認付き許可ではなく拒否の偽装になるためである。既存の範囲的例外（auto_promoteの対象・検証条件範囲、git_pushのconfirm=true、候補正式反映のローカル承認）は現行のまま変えない。状態読取・認証・管理設定保存・エージェント内部配送は対象外を維持する。
- 受入条件: 期限内のconfirmは従来どおり一回だけ実行できること。期限切れconfirmは理由付きで拒否され再提示で回復できること。提示後に引数・パッチ本文・候補差分が変わったconfirmが拒否されること。同一ターン自己確認・同意語なし・否定発言の拒否が維持されること。許可済み操作へ新しい確認が増えないこと。関係テストが通り、再起動後healthが正常であること。
- 残り: confirm付与・allow付与、範囲承認・失効の本実装（承認証跡の永続化・実行時再判定・予約）、既存テスト編集許可を戻す判断、認証後本番画面の通し確認は未実施として分けて記録する。Local AIレビュー委任（gemma・thinking無効・standard、partial到達・条件付き採用）は部分採用として記録し、並行提示・再起動・同意語不一致の挙動明示を本節へ反映した。

## 10. 移行スライス記録 §70 confirm付与の既存等価部分（主体×操作の確認付き許可）（2026-12-20 確定）

> 旧版（一部）: 満たす経路をチャットの明示同意だけとした部分（対策(3)(4)）は§12（§72）で置き換えた。設定値、判定順、理由の区別は有効。

設計ID: D（D-02）。§69の後続。確定契約は本書 §2.1・§4.1・§5・§7を正とし、本節は主体×操作grantのeffect=confirmを、満たす承認経路が既にある範囲（チャット確認フロー §69）で先に実効化する移行スライスの範囲を確定する。新しい確認を許可済み操作へ増やさず、設定した主体×操作だけを確認付きにする。制限の根拠は事故防止（特定の主体の特定操作だけ実行前に人の同意を挟みたいのに、全面拒否か無確認許可しかないこと、確認付きのつもりの設定誤記が黙って無視されること）であり、操作自体の禁止ではない。

- §68照合記録: 中核棚卸し（D-02・N-02・M-04・A-02・C-02・O-02・AK-01/T-15・AD-02・Y-02・認証後本番画面通し確認）と照合し、本スライスは中核D-02の第二スライスとして「進める」と判定する。Tの新規後続は立案せず、委任基盤の改善連鎖を最優先にしない。ユーザーの明示要求（中核優先・許可済み操作への追加確認を増やさない）と安全原則に反しないことを確認した。
- あるべき姿: 主体・対象・操作の組で「通常許可／確認付き／拒否」を設計でき、確認付きは提示した内容と同一の操作だけが、同意の鮮度がある間に一回だけ実行できる。§4.1どおり明示denyが最優先、次にconfirm、allowであり、複数許可をつないで1要求を合成しない。確認の成立は人の明示同意だけであり、AIのconfirm=true自己申告では成立しない。
- 現状との差: §67で主体×操作の明示拒否（false・期限付き拒否）は実効化されたが、confirmの次元が無く、止めるか通すかの二値しかない。§69でチャット確認保留は300秒期限・引数digest束縛・一回消費へ寄ったが、確認が要るかどうかは入口ごとの固定判定であり、主体×操作で設定できない。
- 対策の判定: (1) ローカル上書き（config.local.json）の`development.capability_principal_operations`の値に`"confirm"`と`{"effect": "confirm", "until": ISO8601期限}`を足す。配布configには書かない。既存値の意味は変えない（`false`=拒否、`{"until": ...}`=期限付き拒否、`true`=無操作で新規付与ではなく意図的な許可でもない）。期限付きconfirmは期限後、確認なしの既存実効へ戻る。不正なeffect・期限・余分なキーは当該操作だけ理由付き実効無効とし、未知キーとあわせてhealthのprincipalsへconfirm中・期限切れ・不正を区別して出す。(2) 共通判定（authorize_alias・authorize_operation）は明示拒否・スイッチ・資源拒否を最優先で止め、次にconfirm設定があれば`confirmation_required`と理由（主体・操作・期限）を返して`allowed=False`とする。共通判定は呼出し引数のconfirmフラグを一切読まない。理由は拒否・確認付き・期限切れ・不正を区別できる文面にする。(3) 満たす経路は既存チャット確認のみとする。チャット入口でconfirm判定が出たら、§69と同じ保留記録（同一の保留ストア・同一のサーバ時刻・300秒期限・引数全体digest束縛）へ提示を記録してconfirmation_requiredを返す。次ターンのユーザー発言に明示同意があり、同一引数で再呼出しされた場合だけ保留を一回消費して実行する。同一ターン自己確認・同意語なし・否定発言・期限切れ・引数変更では実行しない。confirm引数を持つ既存確認ツールでは、同意確認と保留消費と既存保留への引き継ぎを同じロック内で原子的に行い、二重消費・期限判定の不整合を作らない。既存確認が既に要る操作へ確認を二重に増やさない。(4) チャット以外の入口（MCP・REST・Web UI・IDE・データ操作）では、承認証跡の本実装が無いためAPPROVAL_REQUIRED相当の理由で止める。これは設定した主体×操作に限る明示の確認付きであり、healthで確認付き設定が見えるため拒否の偽装にはしない。状態読取（service.status）は診断入口として対象外を維持する。
- 対象外の判定: 資源×操作confirm・操作スイッチconfirm・allow付与、範囲承認・失効の本実装（承認証跡の永続化・実行時再判定・予約）は後続とする。既存の範囲的例外（auto_promoteの対象・検証条件範囲、git_pushのconfirm=true、候補正式反映のローカル承認）は現行のまま変えない。認証・管理設定保存・エージェント内部配送は対象外を維持する。
- 受入条件: 未設定時は既存実効が変わらないこと。confirm設定した主体×操作だけがチャットで提示→次ターン明示同意→同一引数で一回だけ実行でき、他主体・他操作は確認なしで継続すること。同一ターン・同意語なし・否定・期限切れ・引数変更で実行されないこと。明示拒否がconfirmより優先すること。期限付きconfirmが期限後に既存実効へ戻ること。不正値が理由付き実効無効になりhealthで区別できること。チャット以外の入口で理由付きで止まり、confirm=true自己申告で通らないこと。既存確認ツールで二重確認・二重消費が起きないこと。関係テストが通り、再起動後healthでprincipalsのconfirm状態が確認できること。
- 残り: allow付与、資源×操作confirm・操作スイッチconfirm、範囲承認・失効の本実装（承認証跡の永続化・実行時再判定・予約）、既存テスト編集許可を戻す判断、認証後本番画面の通し確認は未実施として分けて記録する。Local AIレビュー委任（gemma・thinking無効・standard、partial到達・条件付き採用）は部分採用として記録し、保留状態の共有・原子性、理由区別、同一時刻源、confirmソース識別を本節へ反映した。true無操作の明記は§67確定済みのため本節でも明示した。

## 11. 移行スライス記録 §71 操作対象の確定と共通認可の順序（2026-12-23 確定）

設計ID: D（D-01）。§2.2・§4.1を正とし、判定する対象と実際に作用する対象の不一致を直す。新しい許可は作らず、資源×操作の拒否が未設定なら既存実効を変えない。

- あるべき姿: 同じ対象・操作・主体には、明示指定・UI選択・省略・記録IDのどの形で指定しても同じ認可が適用される。
- 差と原因: 判定が、実行側の補完（選択中の接続先、既定値、記録にある対象）より前に引数だけを見ていた。修正前のコードで次を再現した。
  - チャット: UIでprojectやSSH対象を選んで引数を省略すると、拒否した対象でも実行に到達した。反対に、selfの拒否が選択中のprojectの操作を止めた。
  - MCPのgit操作: workspace省略時、判定はself、作用先はStudioのリポジトリ全体（本体の親フォルダ、標準構成ではproject）だった。
  - 作業セッションの継続: workspace省略時は記録の対象で動くが、対象別の判定が無かった。ワークフローの投入・取得・再開・取消と、チャットの実行結果照会も同じ。
- 対策: 実行用引数と対象資源IDを先に確定し、その引数だけを判定・確認・実行に使う。
  - チャットは、割当・所有者の照合、接続先と既定値の補完、対象の導出、共通判定、確認、実行の順にする。確認のdigestも確定後の引数で作る。引数と選択先の矛盾は、理由を付けて止める。
  - gitの省略時の対象は、名前ではなく実体で決める。本体の親フォルダを指す登録名をすべて判定し、登録が無ければprojectとして扱う。RESTのgit入口も同じ関数を使う。
  - ワークフローは、全段階のworkspaceとremoteの対象を判定する。IDだけの入口は記録から導出し、未知・壊れた記録では従来のエラーを変えない（§63と同じ）。
- 対象外: (1) 一覧（ジョブ・ワークフロー・セッション）は、拒否した対象の行も従来どおり返す。(2) 1つのGitリポジトリを複数のworkspaceが共有する場合（標準構成のselfとproject）、資源IDは別なので、projectのgit.pushだけを拒否してもselfからのpushは止まらない。両方を拒否すれば止まる。repo実体・branch・送信先を単位にする認可はO-02で扱う。
- 受入条件: [VERIFICATION.md](VERIFICATION.md) D-01。

## 12. 承認窓口 §72 単発承認の本実装（2026-12-23 確定）

設計ID: D（D-02）。§5・§6を正とし、単発承認を実装する。§69・§70のうち、会話の言葉を承認とみなす部分を置き換える。どの操作に確認が要るかは変えない。

- あるべき姿: 確認が要る操作は、その内容を見た本人の決定があるときだけ、見せた内容のとおりに1回実行される。
- 差と原因: 承認を、次の発言に同意語が含まれるかで判定していた。修正前のコードで、「実行するかどうか検討して」「まだ実行しなくていい」「「はい」と答えたらどうなるの？」のどれでも git push が始まることを再現した。言葉は依頼を解釈する材料で、どの操作を許可したかの証拠にはならない。語彙を足しても直らない。
- 決定できる人: ユーザー名とパスワードでログインした本人だけ。依頼に所有者がいればその本人、いなければ（共有キー・MCP）管理者。共有キー、MCPキー、AIのconfirm=true、会話の文面では決定できない。
- 流れ:
  1. 操作を呼ぶと、対象と引数を確定し（§71）、拒否・無効の判定を済ませてから承認要求を登録する。拒否が優先で、承認では解除できない。
  2. 画面のカードに、操作・対象・送り先・差分などの全文と残り時間を出す。全文を表示し終えるまでボタンは押せない。
  3. 承認されると、サーバが保持している引数で1回実行する。AIに呼び直させない。実行は依頼した主体の権限で判定し直す。
  4. 結果はカード、次の応答の文脈、`get_approval_request` で確認できる。
- 実行直前の照合: 期限（300秒）、チャットの有無、認可の版（開発設定・ロール・割当のハッシュ）、対象の状態。対象の状態は、候補操作ではジョブの状態と差分のハッシュ、git操作ではHEAD・ブランチ・送り先・コミットするファイルの中身。どれかが変わっていれば実行せず失効にする。
- 状態: 承認待ち、承認済み、実行中、実行した、失敗した、拒否した、期限切れ、失効、取消、再起動で未実行、再起動で結果不明。遷移はDBの条件付き更新で行い、同時に押されても1回しか進まない。
- 記録: DBに要求ID・主体・対象・引数のdigest・要約・状態・決定者・時刻・結果の抜粋（2000字）を残す。引数の本文はメモリだけに置く。監査ログに決定を書けなければ実行しない。
- 入口ごとの動作:

| 入口 | 確認が要る操作を呼んだとき |
| --- | --- |
| チャット | 承認要求を作り、カードを出す |
| MCP | 確認付き許可（§70）の操作は承認要求を返す。管理者が開発画面（/dev）で決める |
| REST・Web UIの個別ボタン | 確認付き許可の操作は、理由と依頼の経路を付けて403で止める。設定が無ければ従来の確認ダイアログのまま |

- API: `GET /api/v1/dev/approval-requests`、`GET /api/v1/dev/approval-requests/{id}`、`POST /api/v1/dev/approval-requests/{id}/decision`（`decision` は approve / deny、`digest` は表示した要求の値）。
- 採用しなかった案: 同意語の追加や、LLMによる同意の判定。誤って承認する余地が残る。承認後にAIへ同じ操作を呼び直させる案は、引数を変えて呼ぶと承認とずれ、呼び忘れると実行されない。
- 残り: 範囲承認、allow付与、資源×操作・操作スイッチのconfirm、RESTからの承認要求の作成、確認付き許可を設定する画面（N-02）、承認要求の記録の保持期限、既存テスト編集許可を戻す判断。1つのGitリポジトリを複数のworkspaceが共有する件は§71の対象外（O-02）のまま。
