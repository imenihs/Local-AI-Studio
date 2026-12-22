# 開発対象・実行・検証能力の詳細設計（確定改訂）

設計ID A・C・E・H・J・O・V・Y・AK（作業対象・実行・編集・検証）。2026-12-19採用。機能・許可の正本は [CAPABILITY_AUTH_DESIGN.md](CAPABILITY_AUTH_DESIGN.md)。作業状態・計画・文脈・予算の正本は [AUTONOMOUS_WORK_DESIGN.md](AUTONOMOUS_WORK_DESIGN.md)。本書は採用設計であり稼働版の可否は実装/動作確認管理で確認する。現行固定操作を改訂検証完了まで利用する。

## 1. 目的と構成（E/J/AK）

Local AIに課題に必要な調査・編集・検査・実行の手段を提供する。接続方式を能力の上限にせず、登録対象の実際の提供能力・認可・環境に従う。既存 remote_ops/models.py の固定スキーマとjobs/workspace.pyの固定読取、固定profileは最初に提供される実装であり、コマンド能力を恒久的に否定しない。
共通サービス SourceService/CandidateService/ExecutionService/GitService/ReleaseService → capability認可 → Adapter。Adapterはlocal、SSH（A）、クライアントagent（C）、GitHub SHA取得（B）の実装方式。Bはソース/リポジトリ操作と、SHA取得・実行可能なテスト対象の紐付けを提供する。GitHubそのものがホスト実行器になるわけではない。A/Cの既存probe/read/apply/check/diff等を各共通操作へ接続する。

### 1.1 対象・環境

TargetDescriptor: resource_id、adapter_id、endpoint_identity、project_root_identity、repository_identity（該当時）、config_revision、allowed_environment_ids。接続時にOS/ランタイム/リポジトリ/実行能力・制限・検証世代を取得。認証に必要な秘密は接続層で扱いAIに渡さない。
SourceRevision: target_id、snapshot_id、base_ref、base_sha（git）、manifest_digest（非git/未コミットを含む許可済みスナップショット）、observed_at。実行時のパス・Git共通実体・基準SHA照合、未コミット/未追跡保全を維持。liveの読取は版変化を検知し、整合性が必要ならsnapshotを作る。
EnvironmentDescriptor: environment_id、target_id、mode（inspect/candidate/operational）、runtime image/OS識別、root mapping、readable_scope/writable_scope、temp_dir、network_policy_ref、credential_policy_ref、budget_profile_id、enforcement_version、verified_capabilitiesと証拠。環境実装が約束した副作用制約を満たすことが確認できない場合はその能力をavailable=falseにするが既存安全な操作・他環境を無効にしない。

## 2. 情報取得（E/V）

AIが許可された情報全域を探索できるよう以下を共通化する。局所的な応答上限は探索全体の打切りではない。既存T-14のread_file_page/search_textを互換入口とし、新規local/agent等に同じ意味を提供。
- source.list(target, revision?, directory?, cursor?, page_limit?): items（相対path/kind/size/revision情報）、next_cursor、省略理由、has_more、snapshot_id。総数を確定できる場合のみtotal_count、未走査なら不明。件数上限を越える後続ページが取得できる。隠しファイルの一括拒否を設計目的にせず、秘密/実体越境/対象設定で除外。除外対象の個別pathの存在は非許可主体へ返さない。
- source.search(target, revision?, query, paths?, mode, cursor?, page_limit?): literal/regex等の検索方法はAIが選ぶ（regexは検索機能として用いる）。hits（path、byte_start/end、line_start/end、snippet、file_revision、encoding）、searched_ranges、unsearched_reason、cursor。模式が不正・処理資源不足の場合は明示エラー/部分結果。検索エンジンの内部規則で質問の意味や対象資料を選ばない。
- source.read(target,path,revision?,offset?,max_bytes?,cursor?): content/encoding、byte_start/end、requested_range、actual_range、file_size、full_sha256（算出できた場合のみ）、range_sha256、next_offset/cursor、more、truncated_reason。UTF-8の文字を途中で切らない。位置はバイト基準、行番号索引は補助。バイナリは許可能力に応じメタ情報・安全な抽出を返しUTF-8と偽らない。変更検出時にSOURCE_CHANGED、版の混在を禁止。Git blob/ファイルのSHAの意味を分ける。
- cursorはopaque、対象/版/検索条件/主体/権限世代をサーバ側で束縛し、期限・失効後は再検索。ページ終端は全取得完了の証拠ではなく、走査と読取のcoverageを別に記録。既存全量APIは互換として範囲を選び、切捨てと続行位置を返す。秘密保護は実行時に検査。
- 個々の読取/候補編集への既存200KB・400行等は現行の制約として残し、順次ストリーミング・ページ処理へ移す。単一変更の安全な差分/ハッシュ計算・保存時IO量は予算内。候補スナップショットサイズは転送上限とは独立し、容量不足時に増量・分割・対象の再選択をできる。全件取得前の成功報告はしない。

受入E/V: 既存上限超の後半を含む一覧・検索、大容量文書の中間/末尾とUTF-8境界、SHA整合、途中変更、カーソル改変/権限失効/別対象、検索資源超過、非テキスト、切捨て理由を試験。OfficeKeep等実機でsource.read/search/listから正本箇所を復元する。1ページの上限を探索全体の上限にしない。

## 3. 自律コマンド実行（AK）

### 3.1 実行レベル別契約

操作能力はコマンド名ではなく副作用により次表。read-onlyと判断されたコマンド文字列を無制約ホストで実行する方式は採らない。任意の解析・テストプログラムを許された環境内で動かせることが目的。

| 能力 | 実行可能な処理 | 対象・副作用境界 |
| --- | --- | --- |
| inspect（exec.inspect） | AIの選んだOSコマンド、検索/解析、必要な複数処理の連結、既存読取 | 許可されたsource viewのみread、作業用tempのみwrite。鍵・本番設定・Studio/他対象DB・許可外のホストパスへの到達なし。既定外部通信不可 |
| candidate（exec.test、candidate.edit等） | コンパイル、テスト、静的解析、候補の作成/編集、実験用データ生成 | 候補workspace、検証専用DB/一時ディレクトリのみwrite。readは許可ソースと検証用依存物。既存作業ツリー・本番DB/サービス/設定への副作用なし。外部通信は別の明示能力 |
| operational（release.apply、service.*、git.push等） | 目的別の本番変更・反映・データ変更・管理操作 | 別の操作Descriptor・対象/承認・相応の前提条件・復旧を持つ。一般inspect/candidateから迂回不可。汎用無制約ホストシェルは提供しない |

コマンドは正規化argvとcwd(relative)を基本とし、read-only/候補環境内でシェルスクリプト等も選択可能な能力として実装する。その場合も実行環境のwrite/read/network/資源条件は同じで、シェルや子プロセスの有無では許可を決めない。実行主体は登録環境が割り当て、利用者の管理者資格・SSH鍵・APIキーを環境へそのまま継承しない。システムの根本設定/パッケージ導入/外部送信は別登録操作で必要な場合に許可を設定する。

### 3.2 APIと結果

exec.startの正規要求: request_id（idempotency）、task_id、target_id、environment_id、source_revision/candidate_revision、operation_class、command_spec（kind: argv|script|profile、argvまたはscriptまたはprofile_idのどれか一つ、cwd、必要な設定は登録した非秘密変数参照のみ）、requested_budget、必要なdata/dest参照。認証由来principal・許可/approval・予約・実行環境identityをサーバ側で付与。実際の範囲と予算はサーバが検査・確定する。対象側Adapterも登録環境・動作許可・予約・世代を照合し、呼出し元に接続先OSの汎用シェルを渡さない。
exec.status/get_output(exec_id,cursor): state、command_digest、実行環境/実行版、started/finished、stdout/stderrの取得範囲・次offset、exit_code（実値のみ）、termination_reason、副作用記録（候補差分/一時データ/許可送信）、resource_usage、cleanup_state、evidence_ref。秘密を除外・マスクした事実と出力打切りを示す。exec.cancel(exec_id): accepted/stopping/terminated/unknownと終了証拠。長時間処理を同期待ちで切り捨てず実行IDを返す。
queue→reserved→running→succeeded/failed/cancelled/timed_out/interrupted。結果回収とcleanupは別状態。通信断はunknown/drainingで保持し状態照会、未終了予約を解放しない。taskや接続クライアントの切断だけで完了にしない。再接続時は同一IDの結果を回収し重複実行しない。子処理が続く場合は終了証拠まで追跡。

### 3.3 事故防止と能力解禁条件

| 想定事故 | 制御点 | 受入試験 |
| --- | --- | --- |
| 誤破壊・誤書込 | read-only source view、tmp/candidate以外write不可、基準固定 | 調査用コマンドが書込/削除を試みても元データ変更なし、候補のみ変更 |
| 実データ/秘密の誤参照・送信 | 秘密を環境に持ち込まない、許可情報のread view、通信は既定外部不可・登録先を別許可、出力検査 | 対象外・鍵・環境・本番DB・他対象へアクセス/外部送信できず、登録destのみ意図した送信 |
| CPU/メモリ/ディスク/プロセス枯渇 | Iの予算、OS側資源制御、キューと実行の独立、子孫含む停止・回収 | 上限到達後停止、Studio/別作業を維持、終了証拠後だけ予約解放 |
| 誤対象・基準ずれ | target/identity/revisionの照合、明示選択、サーバ側検査 | 同名対象・symlink/実体変更・別SHA・再割当の誤適用なし |
| 通信断/二重実行 | request_idとdigest、状態保存・再照会・終了証拠 | 同一要求の再送は同一結果、異なる引数は競合、途中断で成功偽装なし |

家族同士の悪意前提の完全隔離を要求しない。一方、生成された命令の意図しない破壊・枯渇・送信を防げる実行環境であることは解禁の受入条件。具体的なOS・コンテナ/VM/専用実行主体/ファイルアクセス制御の組合せは対象実機の能力調査に従う（未検証のOS方式を確定実装とみなさない）。本体PCでの選定結果は §3.4。既存の使えるsandbox/コンテナがある場合は優先評価し、Windows Job Object等の既存資源制御を再利用。各制御の成立は、対象ごとに §3.4 の確認で実assertする。固定操作で可能な調査は新実行器の完成前も継続可能。制限の強弱は操作ごとに対応し、実装可能な特定能力から解禁する。

### 3.4 実行方式の選定（2026-12-23 確定）

設計ID: AK（AK-01・T-15）。

- 決定: 本体PC（Windows 11）では、導入済みの WSL2（Ubuntu）の中に、呼び出しごとの Linux 名前空間（ユーザー・マウント・PID・ネットワーク・IPC）を作って実行する。追加のソフトウェアも管理者権限も要らない。
- 環境の作り方:
  1. 新しい空のルートに、`/usr` と対象ソースを読取専用で置く。書けるのは容量を決めた一時領域だけにする。candidate では、候補フォルダだけを追加で書込可にする。元のルートは切り離すので、ホーム・Windowsドライブ・ネットワークドライブは見えない。
  2. ネットワーク名前空間を分け、外部にもStudio本体にも接続できない状態を既定にする。
  3. 特権を捨て、新しい特権を得られない状態で命令を始める。環境変数は引き継がない。
  4. プロセスごとのメモリ上限をかける。PID名前空間の先頭を止めると、子孫もすべて終わる。
- 実証（2026-12-23、使い捨てのファイルで実施）:

| 条件 | 結果 |
| --- | --- |
| 対象ソースの読取、検索とPythonの実行、一時領域への書込 | できる |
| 対象ソースの書込・削除、書込可能への再マウント | 遮断 |
| ホーム、Windowsドライブ、Windowsの実行ファイル | 遮断（隔離なしの対照では、同じ実行ファイルが動いた） |
| 外部への通信、Studio本体（8765）への接続 | 遮断 |
| 一時領域の容量超過（64MB）、メモリの上限超過（512MB） | 遮断 |
| 正常終了後・強制停止後に残る子プロセス | なし |
| 準備から終了まで | 約0.4秒 |

- 有効にする条件: 実行器は対象ごとに、上の表と同じ確認を最初に行う。1つでも成立しない対象では、この能力を「利用不可」と表示し、隔離なしの実行へ切り替えない。SSH・常駐エージェントの対象も同じ規則で判定する（対象側での確認は未実施）。
- 限界:
  - Windows専用のテスト（本プロジェクトの `.venv` など）は動かせない。これまでどおり、固定テストプロファイルと Job Object で行う。
  - この PC の WSL は、利用者権限で合計メモリ・CPUの上限をかけられない（cgroup v1）。上限はプロセス単位と時間で管理し、合計はWSL全体の設定に従う。
- 採用しなかった案: Windows Sandbox・Hyper-V・コンテナ機能は、PC全体の機能追加と再起動が要る。Windowsの制限付き実行主体と Job Object だけの構成では、読取専用の見せ方と通信の遮断に、管理者権限でのアカウント・ファイアウォール設定が要る。
- 実装の前提: プロジェクトの `CLAUDE.md` は「任意コマンド実行を提供しない」と定めている。§3 の契約と食い違うため、この規則を改めるかを利用者が決めるまで、実行器は実装も解禁もしない。

## 4. 候補編集と正式反映（A/C/H）

CandidateRevision: candidate_id、task_id、owner、target_id、parent_revision、source_revision、manifest_digest、changed_paths（add/update/delete/rename）、sha256_before/after、created、state。可変作業で許可内の関連ファイルを見つけたら候補の対象範囲へ追加でき、追加時に基準を照合する。候補は実環境と別の書込領域、秘密/実DBを含めない。既存shadow/worktree/候補履歴を再利用。
candidate.editはpatch/完全一致アンカー/新規内容/候補内コマンドの選択を含む。全操作は認可範囲内、size/IO/ディスク予算を満たし、適用前hashと適用後hash、差分を記録。アンカー曖昧・hash変化なら再取得/再作成し推測適用しない。任意のファイル削除/renameも候補内の変更セットとして扱い、元環境削除とは分ける。既存回帰試験の削除・意味変更はcandidate.edit_testの許可と確認を別にし、検証弱体化をレビュー。新規テスト追加は通常候補操作。候補破棄にはcandidate.discardと保全・参照確認が必要。
PromotionPlan: target_id、base_revision、candidate_revision、changed_manifest_digest、verification_requirement_id、実証結果参照、expected_live_hashes、backup/rollback plan、所要停止、影響、approval要求。release.planは副作用なし。release.applyは信頼済みrelease_guardで権限/承認・検証・実体・最新base・未保存状態を再照合し、予約→バックアップ→置換→Git commit（設定対象の場合）→検証/health→結果確定。重大な変更の承認を検証種別で代替しない。検証証拠と必要条件によって判断、noneは検証未実施。現行auto_promote例外はDの互換範囲（追加許可なし）として保持。途中失敗はjournalに記録してrollbackまたは要復旧、結果が不明なら反映成功扱いしない。release.rollbackも対象・副作用・基準を検査。Local AI Studioのmainへの統合・デプロイは現行別承認。
受入A/C/H: 許可された候補で追加依存ファイル、追加テスト・候補削除を処理可能、元作業ツリー変更なし。アンカー重複、base/hash違い、テスト弱体化の未許可、承認済み差分変化、検証不足、失敗時復旧を試験。既存自動反映の許可範囲と結果が不意に変わらない。

## 5. Git/GitHub（O）

各操作はDの独立ID。リポジトリ、ref、送信先は登録実体に束縛。workspaceがサブディレクトリなら許可path集合をその親git rootに正規化。確認時点と適用直前にbranch・HEAD・index/dirty・upstream/remote URLを照合し、他者の未保存変更を巻き込まない。
git.status/log/diffは読取、fetchは登録済みremote refs取得のみ（作業ツリー変更なし）、pullは別認可、原則fast-forward、競合は候補で調査・解消案を作成し再検証。branch_create/checkoutは対象refとclean/保全、commitは明示変更集合と秘密検査、未許可ファイルをstage/commitしない。pushは実ref・dest・expected remote SHA・ローカルSHAの一致、保護refと承認、非forceを既定; force相当の能力は必要時別設計・許可（通常操作から上書きさせない）。PR作成/mergeは別認可、正確なbase/head SHAと検証記録、競合/移動/ブロックを明示、merge後SHA再検証。branch_deleteは指定refとlease、保存/統合済み証拠を検査、未統合変更保全。revertは候補作成と対象承認を分ける。対象プロジェクトのブランチ規約を尊重し、Bの現行固定work branch方式も設定された定型ワークフローとして残す。
受入O: fetchだけ許可・pull拒否、A branchのcommit可/main不可、別dest push不可、他人の変更・秘密のcommit拒否、diverge/dirty/lease不一致/PRのhead変化、merge後再検証を実機で確認。

## 6. 選択可能な検証（Y）

TestSpec: command_ref（固定プロファイルまたはAKのcommand_spec）、candidate/source_revision、environment、required_checks（設計の受入条件とテストID）、evidence_requirement。AIがテスト・再現条件・必要追加検査を選ぶ。固定profileは既存の安定した再現可能な選択肢。none/related/fullも利用者が選ぶ検証範囲の選択肢として保持。
検証実行結果: check_id、test_spec_digest、source/candidate_SHA、environment_id/revision、start/end、actual_command_digest、exit_code、実行テスト名/件数/run/skipped/fail/error、不実施理由、出力evidence、required_conditionとの対応。statusはpassed/failed/not_run/skipped/partial/unavailable/unknown/cancelledを区別。exit_code=0だけで必要条件が全部合格としない。モデルは結果・根拠を評価するが、実行証拠や状態は生成文で代替しない。既存試験保護、実DB/実サービスへの副作用制御はA/C/AK。実行前にprofile/command/対象/予算に対する権限を確認。
受入Y: 同一SHA/環境で既存profileとAI選択追加検査の実施、失敗/未実行/skip/timeout/環境異常を区別できる。必要テストの欠落は明示。認可範囲外の本番DB/既存作業ツリーに書けない。

## 7. 移行分割・受入J

まず既存操作をSourceService/CandidateService/ExecutionService/GitServiceの正規契約へ薄く変換し、Dの認可へ接続。既存機能は互換adapterで温存。T-14の実機確認を実施した後、local/agentのページング互換を順次揃える。対象OSの能力を調査しinspect→candidate→operation個別の順に実証。既存固定profileは既存検証を崩さずexec.testの選択肢へ。無制約ホスト実行に切替えず、各環境の副作用条件が成立した操作だけをavailability trueにする。B/GitHub出口はD・Oとの接続を実機検証。
受入Jは登録された各方式で接続・対象取得・追加調査・候補編集・AI選択テスト・結果回収・取消/失敗/再接続・後始末。対象差異、権限不足、未対応能力を明示し、認証情報の外部送信・誤対象・二重適用なし。稼働版で利用できる範囲は実装管理・実機証拠で確認。
