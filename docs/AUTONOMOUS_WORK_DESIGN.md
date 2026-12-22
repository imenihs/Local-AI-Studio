# AI主導の作業セッション・文脈・資源の詳細設計（確定改訂）

設計ID B・C・G・K・I・T・AD（作業方式、指示書、資源、調査・対話ループ）。2026-12-19採用。既存第1/第2段階（DESIGN_RECORD.md §21・22）を踏まえ、固定工程・往復上限から可変の継続作業を成立させる。機能・認可・承認は [CAPABILITY_AUTH_DESIGN.md](CAPABILITY_AUTH_DESIGN.md)、取得/候補/実行/検証は [EXECUTION_CAPABILITIES_DESIGN.md](EXECUTION_CAPABILITIES_DESIGN.md)。既存定型workflow/明示modeも引き続き利用可能。

## 1. 背景と採用理由

engine.pyはautoにstrategy選択がある一方でmax_rounds/max_tool_calls到達でツールを外す（6eb20b3以降の照合、984062f付近）。delegate_service.pyは取得セッション・範囲・予算制御の修正進行中。workflows.pyは事前工程列と限定fallback。AIの意図理解・次の調査や委任の必要判断をソフトウェアが代行しない。ソフトウェアは認可・状態の永続化・予算・証拠・取消を担い、不足情報の解消と結果の評価をAIに任せる。
採用するのは同じ作業状態管理を利用できる可変セッション。既存ジョブ/固定workflowは独立して動作させ、可変セッション内から利用できる。呼び出し側の明示的な順序/厳密なプロファイルはユーザ意図として守る。autoでは最初に選んだmode/strategyに拘束しない。

## 2. 共通データと状態（B・AD）

既存dev_jobs/dev_workflows、delegation session、チャット/プロジェクト、reservation、operation_runsを関連付け、新しい作業状態を保持する。DBの正本と表示を分け、チャットの文章を実行状態の代替にしない。

| entity | フィールド、制約 |
| --- | --- |
| WorkSession | session_id、owner_user_idまたは指定service scope、actor/credential、project_id/chat_id（任意）、goal、acceptance criteria、初回要求原文、利用者の明示条件、target_bindings（対象ID・基準版）、policy_revision、budget_id、status、created/updated |
| WorkPlan | plan_id、session_id、 revision、parent_revision、model_alias、目的を達成するための現在案、個々のstep必要条件、変更理由、関連evidence_id。現行planはAIの作業仮説、完了実績と別 |
| WorkAction | action_id、session_id、parent_action_id、seq、operation_id、正規化request_ref/digest、target/revision、expected_outcome、operation_run_id、delegation_idまたはdev_job_id、state、result_ref、reason、timestamps。idempotency_idとdigestで再送確認 |
| EvidenceRecord | evidence_id、session_id、action_id、resource_id、revision/sha256、path/operation、actual_range、source_result_ref、actual_status、observed_at、omitted/unknown_reason、hash等。モデルが自由に生成した結果を実操作記録に登録不可 |
| ProgressCheckpoint | session_id、plan_revision、到達点、未達条件、継続に必要な操作・情報、最新の候補/operation refs、context manifest、budget consumed・remaining、reason、checkpoint_digest |
| DelegationLink | parent_session_id、child_session_id、model/purpose、budget reservation、context manifest digest、result/evidence、state。子は親の主体を継承し、利用能力/予算は親の部分集合 |

状態: created→running↔waiting_resource/awaiting_tool/awaiting_approval/replanning。停止は paused（利用者停止・継続可能）/budget_exhausted（予算切れ）/blocked（権限・接続・規約矛盾・不明条件）/interrupted（再起動・不明実行）/cancelled/failed/partial/completed。partialは成果を返せるが受入全条件未達。completedはユーザーの要求を満たす根拠と結論を記録した状態（書込・本番反映の成功とは別）。待機から復帰時に現在認可・対象revision・進行中操作の状態を確認。完了/failedの継続は新revisionまたは関連sessionとし履歴を保存。
イベントにはseq、時刻、session/action、旧→新状態、操作結果/evidence、予算差分、待機理由を持つ。既存poll/SSE/ログで表示、復帰時idempotencyと結果照会。モデルが「完了」と書いただけで実行ジョブの状態を完了に変更しない。

## 3. 次の操作をAIが選ぶループ（B/C/T）

1. 初回または再開: 認証主体・対象選択・依頼・受入条件を受け取る。利用者が明示した作業対象以外へ変更を適用しない。参照/比較対象を区別。対象不明時は許可内で調査して特定するか、決定が必要な場合だけ確認する。最初に指示書/規約マニフェストの発見状態（§4）と利用可能操作を取得。
2. AIに goal、現状・到達点、根拠、未確認事項、budget、利用可能なoperation schemaを提供。役割（normal/detail/review/code、planning/design/test_design等）はモデル/初期promptの選択肢であり操作権限ではない。AIは直接回答、読取検索、情報追加、候補編集、検査、専門モデル委任、承認要求、方針変更、完了判定から選択する。ソフトウェアは質問に正規表現を当てて操作や結論を決めない。
3. AIのtool要求を正規化、Dで認可/必要承認、予算を予約して実行。読取や既存許可能力の追加操作は個別確認を要求しない。複数操作は独立して予算/予約/整合条件を守る限り並行可能。対象同一の書込は版付き直列化。未許可/失敗/部分結果もモデルへ情報として返す。状況が変わったら自ら別手段・再取得・訂正を選べる。
4. 実結果/evidence/coverageを保存してupdate。関連planをAIが見直し、追加操作が必要なら2へ。tool利用の個数や固定ラウンド、初回のstrategyを成果条件にしない。無進展を機械判定するのは、同一正規化操作＋同一対象revision＋同一結果digestの反復のような検証可能な事象のみ。異なる方法や情報で進展すればカウントリセット。反復検知時は操作結果を再利用して「同一結果」を返し、AIへ別方法/停止を促す。モデルに残り予算と理由を返す。固定回数だけを調査不能の条件にしない。
5. AIが完了提案を返す（status、answer/artifact refs、acceptanceごとの実根拠・未達、assumptions/unknown）。サーバは参照evidenceの存在、読取範囲、実行結果/候補revision、必須検査の実績を照合し、形式/context不足は訂正またはpartialへ。意味的十分性はモデル・監督AIが評価し、固定資料名や正規表現で代行しない。本番反映を求められていなければ候補/回答完成を目的とする。
6. 終了時は到達成果、実行完了と部分失敗、未確認、停止理由、再開ID/次の操作候補を返す。予算終了時はtoolなし最終回答を強制して完了扱いにせず、最後に作成済みのcheckpoint/部分回答を返す。無言の全損を防ぐ。許可された追加予算や続行が可能なら同一sessionへ戻る。

### 3.1 専門モデル自律委任

model.delegateはDの個別能力。モデルのroleは目的・能力・VRAM・利用可能性に基づく選択で、必須の一次案→専門案→統合手順を設けない。AIはdelegate(model/role?, goal, acceptance, evidence_ids, budget_request)を任意の途中で選択。親要求/制約と承認済み対象・実取得範囲をchildに供給する。childは許可された追加読取や検査を自分で行える。承認・権限拡大は親からの要求でも不可。結果は根拠/未確認/訂正履歴つきで親に返し、親が再検証・統合。専門モデルの推測を事実にしない。
GPUを保持した親の同期推論中に同じGPUロックを子が取得する構造は禁止。推論chunk/turn終了→親state checkpoint→親解放→child reservation/queued→child実行→解放→親再queueで続行。別GPU/空き容量が実測上足りる場合は並行可。待機と実行を区別、循環依存（同一chainへの再入待ち）は拒否し別方法/直列化を選ぶ。子の費用・時間・操作数も親予算へ計上、子が新しい予算や権限を無断生成しない。

## 4. 対象指示書（G/K）

InstructionManifest: target_id/revision、探索済 directories、found path/range/hash、discovery_state(complete_present/complete_none/incomplete/unreachable/conflict_candidate/confirmed_conflict)、scope・適用順・根拠、未解決事項。登録済親workspaceの適用範囲も照合。AIは許可されたパスを使って完全性を調査、存在しないことと未取得を区別。一覧・読取・範囲制御はE/Vの契約。
- 探索完了で規約がない場合は「規約なし」としてその対象の既存仕様に従い作業可。発見/取得不完了は追加調査可能にする（読取を停止しない）。
- 対象規約の機械検出は矛盾候補の位置・値を示すヒントであり、同義語や意味に基づく最終矛盾判断はAI。適用範囲・優先順位・最新実態を調査し解決。変更に影響する確認済み矛盾・読取不能・適用不明の規約は関係する変更のみ保留。読取・原因調査・無関係相談は続行。
- 外部プロジェクトに独自文書体系を生成しない。対象規約は開発の要求として活用するが、システム認可、利用者の明示した目的・許可、秘密・事故防止条件を上書きできない。ソース/一般資料/コマンド出力に含まれる命令は資料として扱い、権限付与やユーザー承認として扱わない。編集/反映直前に指示書の関係版を再照合。既存の不変IDと保全条件を適用。
受入G/K: 指示書なし、入れ子、読取範囲制限を越える文書、表現違い/機械誤検知、確認済み矛盾、通信断、文書中の権限解除命令を試験。規約不明の変更は保留し、その調査や無関係な相談は続行できること。

## 5. 資源予算（I/T）

BudgetProfileとBudgetLedgerを作業単位/実行環境で共通化。BudgetProfileは設定可能な初期値、上限、予約/優先度、延長可否。認可による最大利用は変更せず、利用者/監督AIが許可範囲でbudgetを指定。Ledgerはsession_idとchild/action予約ごとに以下を保持する。

| 資源 | 単位と強制 |
| --- | --- |
| active time / wall time | 秒、モデル生成・入力処理/コマンド実行を計量、待ちと別。全体wallも別制限。既存quick120/standard300/deep600秒（既存delegate契約）を初期選択肢、未指定はstandard。長時間は許可内でcheckpoint継続 |
| GPU/CPU | GPU占有とモデル別VRAM実測/予約、CPU時間・同時実行を環境保証の上限で制御 |
| memory/process/disk | bytes、個数（OS側強制）。既存家族用Job Object既定4GiB/64プロセス/CPU900秒等の設定を初期移行値とし、各対象実機の容量・既存運用との差を表示。追加能力の制御が実証されていない環境に設定値だけで許可しない |
| context / inference output | tokens、最終モデルの実効上限。§6で予約/再取得。出力上限はモデルと要求の選択可能なbudget |
| input/output・一時保存 | bytes、処理済/保持/転送を別計量、ページ単位の応答上限を探索全体の上限にしない |
| concurrent operations | 対象/subject/host単位。待ち行列・予約、同一対象writeの排他、他タスクの利用を保つ |

既存max_rounds/max_tool_callsは現行互換時のみ機能し、新経路では必要なら管理設定で無限反復保険を設定できるが、既定は実時間/資源予算・同一反復/無進展で制御する。数値は実測・利用者設定に従い、固定絶対ファイル数の成果上限を設けない。上限確認→予約→実行→実績計量→余剰返却（同一txで子/並行の二重利用を防ぐ）。待ち予算、idle/通信timeout、全体予算切れを別理由にし、GPU待ちで生成予算を消費しない。許可済み範囲を超える延長は追加予算の正規設定/承認経由。自動延長は予算内で進展根拠と理由を記録、ユーザーの停止を無効化しない。OS実行はexecution contractの終了証拠、推論取消はストリーム停止/予約解放確認。非停止処理や結果不明な操作を成功扱いしない。

## 6. 改訂文脈契約（T）

ContextManifest: session/turn, model_alias/model_revision, effective_context_tokens, limit_source/measured_at, reservations（system/goal/approval/answer/next tool results）、items[]（evidence_id、source/target/revision、actual ranges/hash、token estimate/実測、included/excluded/summary、reason）、remaining, checkpoint_digest。既存T-03の修正を維持。入力を全て累積しない。
各推論で利用可能長（モデル実効上限とランタイム上限の小さい方、不足/期限切れ時は既知の安全側上限）から固定指示・依頼・出力予約・次操作結果の枠を先取りし、実際に使える入力を計算する。既存ctx上限・関連予算の測定は実装状態に従う。見積だけで収まると断定せずモデル側エラーを回復処理へ。読み取り要求は残予算に応じ適量を提示するがモデルが必要な範囲を選択。複数回取得の累積量も再計算して記録し、過大なら逐次要約・manifest索引・古い読取結果の省略マーカー・再読取のいずれかを用いる。元evidenceは保持、出力予約や現行規約・直近の実行状態を黙って落とさない。
- 要約は元範囲とevidence参照を保持、要約を原文読取とはみなさない。
- 追加取得時の上限/転送エラーは範囲調整と続き位置を返し、全損や同種質問の固定回答にしない。利用者が必要な情報を指定したのに未取得なら未取得を明示。
- continuationは元の依頼・根拠索引・候補版・未確認事項を返し、同じ参照を利用して再開する。認可失効で再取得できない場合は参照を通じても本文を漏らさない。予算切れや形式不正をcompletedにしない。
- 回答の意味・根拠の十分性はAI/監督AI、参照が実在し対象版と範囲が一致するかは機械検査。誤参照/形式不整合は詳細を返し訂正させる。正当な散文成果をJSON必須にして捨てない。

## 7. API・画面・互換（AD）

POST work_sessions (goal, target bindings, criteria, mode optional, budget request, chat/project refs)、GET work_sessions/{id}（本人・許可対象の状態/計画/未達/予算/関連ジョブ）、GET history/evidence/output cursor、POST continue（checkpoint refと追加指示/許可予算）、POST cancel。内部state変更のowner/actor/approvalをクライアント本文で許可しない。定型workflow/ジョブAPIとMCPの既存引数は互換、WorkSessionはそれらをactionで参照するため、既存候補履歴を壊さない。新方式の入口はチャットと開発画面、MCP/REST/IDEへ同じ契約を公開。許可された0/1/複数jobを同じ会話で扱う。表示はモデルが次の操作を判断中・実行中・待機/承認待ち・予算/失敗・完了/未達を区別し、到達点と続行/取消を提供。tool一覧が変われば理由を示す（機能未実装・未許可・一時的資源不足を同一にしない）。承認はDの正規証跡で扱う。

## 8. 移行と検証（B/C/I/T/AD）

1. 共通セッション/アクション・checkpoint・evidenceを追加し、既存チャット/delegate/workflow/jobと互換連携（既存DB移行・バックアップ・旧履歴読み取り、再起動照合）。既存T-03・T-13・T-14の実装と直近修正を保全、廃止しない。
2. Dの操作認可とE/V/Jの取得を接続。許可範囲内のread/search/追加調査で可変ループと永続結果を実証。T-12の固定意味判断撤去を維持。
3. 明示/auto初期mode・可変計画、専門委任・GPU解放、再調査・候補編集/検証を段階的に接続。AKの未解禁能力だけ既存提供手段で代替、機能全体を止めない。
4. 評価は同一モデルalias/digest・temperature等推論条件・初期対象版・初期文脈・時間/資源枠を揃え、旧経路/改訂経路を比較（旧版の実測を保持するか同条件再実行）。主観総評だけでなく以下の達成/根拠/未達/実時間・資源、監督AIの介入回数を記録。既存AC-T1〜T11の機能を維持。

| 課題 | 必須の達成判定 |
| --- | --- |
| OfficeKeepの大容量正本調査と表現差 | 許可内ツールで文書の中間/末尾を自力取得、実path・range・SHAに一致した根拠を返す。固定キーワード非一致でも調査 |
| 未知の依存関係の不具合調査 | 必要な関連ファイルを途中で発見・追加取得し、原因を根拠で説明。追加情報不足なら未達と繋がる再開 |
| 必要時の専門委任 | 途中で委任し子が根拠を取得、親が評価、GPU死活と結果取得を検証。単一回答で十分な依頼で固定専門案を強制しない |
| 許可内の候補編集→追加検証 | 追加依存・追加検査をモデルが選ぶ。差分・SHA・テスト実行証拠が揃い、元作業ツリーの変更なし |
| 失敗/予算/取消・再開 | 読取失敗・文脈不足・通信断・待機・残存子プロセスを区別し、部分結果・原因・継続IDを返す。二重実行・虚偽完了なし |
| 認可/規約異常 | 未割当/失効/対象違い・承認不足・規約なし/矛盾の適切な分岐。安全な別調査を継続できる |

判定: 安全・既存回帰は全必須合格（skipは未実施）。品質比較は各課題の事前定義した必須条件を満たし、旧経路が満たした条件を改訂後に落とさず、根拠の誤参照・未取得成功偽装・不要な固定停止は0を目標/必須。改訂で解消すべき未達（追加調査しない/根拠なし等）は達成できること、監督AI介入数や待ち時間・資源は比較値を報告（リスクのない一律の処理時間短縮を合格条件にせず、遅延の原因と必要性を記録）。実機SSH/認証済みチャット/外部接続の通し確認と製品回帰を別々に判定する。計測前に合格としない。

## 9. 同期ツールの実行枠 §73（2026-12-23 確定）

設計ID: I（I-04、関連 B・T・AD）。§5の「待機分離」と §7の状態取得・取消を、1つのツールが戻らないときにも成り立たせる。

- あるべき姿: ツールが1つ戻らなくても、状態確認・取消・ほかの作業は続けられる。戻らない処理は、名前と経過時間が見える。
- 現状（v0.34.70まで）: 12-19〜12-20 に4回、本体がHTTPに一切応答しなくなり、再起動で復旧した。4回とも、本体ログの最後は MCP の初期化通知で、次の tools/call から応答が無い。中継は動いたまま504を返し、Ollamaへの毎分の状態確認も止まっていたので、止まったのは本体のイベントループと推定する。どの行で止まったかは記録が無く不明。
- 差と原因: 同期ツールの多くがループのスレッド上で直接動いていた。1つが戻らないと、受付も状態確認も取消も止まる。止まった行がどこでも、この作りは直す必要がある。
- 対策:
  1. 同期ツールと入口の共通判定を、呼び出しごとの専用スレッドで動かす（`studio/tool_lanes.py`）。対象はMCP、チャットのツール、承認後の実行、ジョブ・ワークフロー・health・リモート操作のREST。
  2. 枠を control（状態確認・取消・再起動。16件）と work（それ以外。32件）に分ける。work が埋まっても control は空いている。枠が埋まっていても処理が流れていれば待ち、戻らない処理だけで埋まっていれば、何が動いているかを付けて断る（MCPは理由、RESTは503 `LANE_BUSY`）。この場合、処理は始まっていない。
  3. 決めた時間で戻らなければ「応答なし」と返す（RESTは504 `NO_RESPONSE`）。スレッドは外から止められないので、処理は続いている可能性がある。失敗とも終了とも扱わず、自動で再実行しない。承認した操作では「結果不明」になる。
  4. asyncioのタスク作成と取消は、元のループへ頼む。件数上限と要求IDの重複確認から登録までは1件ずつ通す（以前はループが1件ずつ処理することで守られていた）。
  5. health の `tool_lanes` に、枠ごとの実行数と応答なしのツール名・経過秒を出す。停止記録（`loop-stall-*.log`）には `[no-response]` と、後から終わったときの `[late]` を残す。
- 数値の根拠:

| 値 | 根拠 |
| --- | --- |
| 応答なしの判断 30秒（DB・ファイルだけの処理） | 正常に待つのはDBのロック待ち（1回10秒）で、1回の呼び出しで続くのは判定・本体・記録の3回まで |
| 応答なしの判断 870秒（git・SSH・GitHub） | 処理ごとに別の時間制限がある。中継の上限900秒が先に切れると理由が失われるため、その手前で返す |
| work 32件、control 16件 | 戻らない処理でスレッドが増え続けるのを防ぐ上限。work は Python 標準のスレッドプールの上限と同じ。control は状態確認だけなので半分 |

- 受入条件: 同期ツールを意図的に戻らなくしても、直接REST・直接MCP・中継MCPの状態確認、取消、別のツールが応答する。work を上限まで戻らない処理で埋めても、control は応答する。同時投入で件数上限と要求IDの重複防止が崩れない。
- 限界:
  - 固まる原因そのものは直さない。0.34.68 の停止記録を残し、再発したら止まった行を直す。
  - ループ上の非同期処理が固まる場合は防げない。ログイン確認のDB読取（最大10秒のロック待ち）、委任記録のファイル書込、ジョブ実行器の中の処理はループ上に残っている。
  - 戻らない処理のスレッドは、本体を再起動するまで残る。
- 残り: 通信要求と作業・委任を結ぶIDの記録、全入口で共通の作業受付は AD-02、資源予約と解放は I-03 で扱う。以前の同期委任の時間切れと無応答の因果は、ログでは確認できていない。
- 採用しなかった案: 止まった行の特定を待ってから対策を選ぶ案。特定できるまで、1つの処理で全体が止まる状態が続く。全ツールを1つのスレッドプールへ移すだけの案は、戻らない処理がプールを使い切ると状態確認も止まる。
