# 実機確認

> 役割: 実機確認の項目・手順・結果の記録。**現行の実機確認管理**。
> 実装の状態は設計書（[DESIGN_RECORD.md](DESIGN_RECORD.md)、
> [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md)、
> [DEVELOPMENT.md](DEVELOPMENT.md) 等）で管理し、本書では扱わない。
> 文書一覧は [README.md](README.md)。

実装と実機確認は別に管理する（2026-12-13 ユーザ指示）。設計書には
実装が終わったことだけを書き、実機確認の項目・手順・結果は本書に書く。
実装済みであることは実機確認済みを意味しない。逆に、本書の未確認項目が
残っていても、設計書の実装完了の記述はそのまま正しい。

## v0.16.0最終full回帰（2026-12-17、担当AZ）

- 基準: HEAD 44755a0（担当AZの0.15.0→0.16.0版上げコミット8a814c7と担当BAのプレースホルダ一般例置換の一部を含む、push済み・再起動後health version 0.16.0確認済み）。版上げ候補9d17ed7fの関係回帰は227件pass・skipped=18（skipは未実施）。
- 全回帰（full）: 文書のみ候補0091cdefで実行し、864件・321.624秒・OK（skipped=49、失敗0、timeout_seconds=1800）で完走した。full候補は仕様どおりneeds_review（awaiting local review）で止まり正式反映していない。本節はその結果の確定記録である。
- skip49件はWindows実機では未実施であり合格として扱わない（内訳分類とLinux代替実行は担当Wの記録参照）。認証後本番画面の通し確認とmain統合も未実施。
- 本記録の投入時点で担当BAの後続コミット7860603等が後続しており、上記full結果は44755a0時点のものでそれ以降の実装分を含まない。

## v0.15.0最終full回帰（2026-12-17、担当AW）

- 基準: HEAD 1141231（担当AWの0.14.0→0.15.0版上げコミット1904a97と担当AY宣言を含む、push済み・再起動後health version 0.15.0確認済み）。版上げ候補25b22ceaの関係回帰は224件pass・skipped=18（skipは未実施）。
- 全回帰（full）: 文書のみ候補0c810c3eで実行し、851件・314.885秒・OK（skipped=49、失敗0、timeout_seconds=1800）で完走した。full候補は仕様どおりneeds_review（awaiting local review）で止まり正式反映していない。本節はその結果の確定記録である。
- skip49件はWindows実機では未実施であり合格として扱わない（内訳分類とLinux代替実行は担当Wの記録参照）。認証後本番画面の通し確認とmain統合も未実施。
- 本記録の投入時点で担当AX宣言（f09adb6、文書のみ）が後続しており、上記full結果は1141231時点のもので担当AX・AYの実装分を含まない。

## v0.14.0最終full回帰（2026-12-17、担当AT）

- 基準: HEAD 79c850e（担当ATの0.13.0→0.14.0版上げコミットb277cb4と担当AV宣言を含む、push済み・再起動後health version 0.14.0確認済み）。版上げ候補f0a5ac3bの関係回帰は224件pass・skipped=18（skipは未実施）。
- 全回帰（full）: 文書のみ候補e0a4d5c7で実行し、842件・336.375秒・OK（skipped=49、失敗0、timeout_seconds=1800）で完走した。full候補は仕様どおりneeds_review（awaiting local review）で止まり正式反映していない。本節はその結果の確定記録である。
- skip49件はWindows実機では未実施であり合格として扱わない（内訳分類とLinux代替実行は担当Wの記録参照）。認証後本番画面の通し確認とmain統合も未実施。
- 本記録の投入時点で担当AU宣言（c880493、文書のみ）が後続しており、上記full結果は79c850e時点のものでAU・AVの実装分を含まない。

## v0.13.0最終full回帰（2026-12-17、担当AP）

- 基準: HEAD a344c8b（担当APの0.12.0→0.13.0版上げコミット、push済み・再起動後health version 0.13.0確認済み）。版上げ候補378af812の関係回帰は224件pass・skipped=18（skipは未実施）。
- 全回帰（full）: 文書のみ候補3ee36985で実行し、828件・321.551秒・OK（skipped=49、失敗0、timeout_seconds=1800）で完走した。full候補は仕様どおりneeds_review（awaiting local review）で止まり正式反映していない。本節はその結果の確定記録である。
- skip49件はWindows実機では未実施であり合格として扱わない（内訳分類とLinux代替実行は担当Wの記録参照）。認証後本番画面の通し確認とmain統合も未実施。

## v0.12.0最終full回帰（2026-12-17、担当AH）

- 基準: HEAD 300da1d（担当AHの0.11.0→0.12.0版上げコミット、push済み・再起動後health version 0.12.0確認済み）。版上げ候補fa3f311bの関係回帰は211件pass・skipped=18（skipは未実施）。
- 全回帰（full）: 文書のみ候補d9945f8cで実行し、793件・321.853秒・OK（skipped=49、失敗0、timeout_seconds=1800）で完走した。full候補は仕様どおりneeds_review（awaiting local review）で止まり正式反映していない。本節はその結果の確定記録である。
- skip49件はWindows実機では未実施であり合格として扱わない（内訳分類とLinux代替実行は担当Wの記録参照）。認証後本番画面の通し確認とmain統合も未実施。
- 本記録の投入時点で担当AJ統合（0bbca29）が後続しており、上記full結果は300da1d時点のものでAJ分を含まない。

## main統合判断材料（2026-12-16、担当F: 文書整合）

対象は `feat/external-workspace` の v0.10.0（候補・未リリース）。main統合は未判断・未実施であり、本節は判断材料であって統合の実施記録ではない。merge・正式反映はユーザーの明示承認を必要とする（CLAUDE.md）。

### 統合条件チェックリスト

- [x] 作業ツリーclean（2026-12-16担当T確認時点、HEAD 85c43b1。担当S統合と担当T文書を含む。originへは担当Tがpush）。統合直前に再確認すること。
- [x] バージョン表記は v0.10.0（候補・未リリース）で統一され、healthでも version 0.10.0・audit_retention_days 90 を確認済み。
- [x] マルチユーザー第1段階・第2段階(1)〜(6)の関係回帰が本書「結果記録」とCHANGELOGに記録され、skipは未実施として明示されている。
- [x] skip16はLinuxで対象6モジュール163件合格・skip0を記録済み（Windows実機ではPOSIX専用等のためskipのまま）。
- [x] 最終HEADでの全回帰（full）完走。2026-12-16担当Tが担当S統合後のHEAD 85c43b1で再実行し、721件・286.523秒・OK（skipped=49、失敗0）で完走した（候補b9d06baf、timeout_seconds=1800）。skip49件は未実施であり合格扱いしない。統合直前にHEADが進んだ場合は再確認すること。
- [ ] 認証後本番画面の通し確認（/remoteの入口→登録→編集→保存範囲の明示→戻る、家族ユーザーでの実行入口、主体切替時の表示破棄）。未実施。
- [ ] PR #2 のCodexレビュースレッド処理。修正はpush済みだがスレッドは未解決。指摘内容を再確認し、resolveするか残課題として明記してから統合する。
- [ ] mainとの差分・競合確認（main側の進行有無、merge可否、コンフリクト箇所）。本担当ではmain refと未照合。
- [x] needs_review棚卸し（2026-12-16担当A: 表示242件=auto-promoted194+真の待ち48、真の待ちは統合済み19/破棄可28/要判断1）。要判断1件（26db5814）の処置と候補削除の同意は未了であり、削除は同意なしに行わない。
- [ ] 配布config既定値の最終監査（allow_*系の初期無効、ユーザ設定のconfig.local.json分離、秘密情報の混入なし）。
- [ ] 統合方式と版数の決定（merge commit / squash、0.10.0を正式版番号とするか付け直すか、CHANGELOGの「候補・未リリース」表記の解除）。
- [ ] 統合後手順の確定（pull→再起動→health・バージョン・MCP・ログイン・基本操作の再確認、統合前SHA保全によるロールバック手順）。

### 残リスク

- 認証後本番画面が未確認のため、UI導線・権限表示・保存範囲の実環境差異は統合後まで残る。
- 家族限定・悪意なし前提で同一OSユーザー実行を許しており、専用OSアカウント/ACL・送信遮断はない。前提が変わる場合は実行入口の再閉鎖が先に必要。
- Windows実機のPOSIX系skipはLinux実行で代替したもので、Windows上での該当経路自体は未実施のまま。
- 長期featブランチのためmain乖離とレビュー範囲肥大のリスクがあり、PRスレッド未解決のまま統合すると指摘の追跡が失われる。
- 候補番号（0.7.4 / 0.8.0 / 0.9.0 / 0.10.0）が並存し正式版番号は未確定。監査保持90日の期限切れ自動削除も長期実効は未確認。

### 推奨

条件付きで統合可。必須ゲートのうち (1) 最終HEADでの全回帰は担当Tの再実行で満たした。残る必須ゲートは (2) 認証後本番画面の通し確認、(3) PR #2スレッド処理とmain競合確認、の2点。これらを満たすまではfeat継続とし、満たした時点でユーザーの明示承認を得て統合する。文書のみの変更については回帰は not_applicable（未実施を合格扱いしない）。

## 第2段階(6) 家族限定・事故防止前提の実行解禁（2026-12-16）

- 前提変更（ユーザ決定）: 他ユーザーは家族限定、悪意ある侵入者は想定しない。意図せず壊す事故（ローカルAI含む）は想定する。専用OSアカウント/ACL/送信遮断は不要。
- 事故防止: 資源上限（Job Object/rlimit、既定メモリ4GB・64プロセス・CPU900秒）、候補方式維持（正式反映は承認後）、予約・終了証拠、実行前確認（confirm=true）、個別ユーザーのauto_promote/remote禁止。
- 解禁範囲: 割当済み資源を持つ個別ユーザー（operator/admin）のジョブ投入・再試行・本人ジョブ参照・割当資源読み取り・delegate。未割当・他人の資源/ジョブは404。正式反映・git・workflow・IDE・VRAM・remote・MCP・共有資格発行は閉じたまま。
- 認証後本番画面通し確認は未実施。

## 隔離実ブラウザ通し確認の拡充（2026-12-16、担当J）

- `tests/test_remote_browser.py`（隔離Edge/Chromium＋固定API fixture、実設定・鍵・実ネットワーク不使用）に家族限定解禁の画面導線を追加: 資源割当パネル表示（割当済みユーザーのチェック状態・revision・診断・「割当済み資源のみ可（実行前確認・資源上限あり）」）、割当なしユーザーの「不可（割当なし）」表示、保存時の実行前確認ダイアログ文言と取消時にPUTが送られないこと、承認時の初回帰属確認（confirmations発行→confirm）→PUT（confirm=true・expected_revision）の順序、全解除で不可表示へ戻ること、閲覧者（403）ではチェックボックスが出ずエラー表示になること。
- 結果: 候補3e8537fdの関係回帰で test_remote_browser 1件（admin/reader両role）合格し、5926c86として統合済み。初回候補f9fcb148は再読込GETを挟む順序assertの誤りで不合格となり、書込系のみの順序assertへ是正して再投入した（実装側の不具合ではない）。
- これは固定API fixtureでの隔離検証であり、実ログインを伴う認証後本番画面通し確認の代替にはならない。本番確認（/remoteの入口→登録→編集→保存範囲の明示→戻る、家族ユーザーでの実行入口、主体切替時の表示破棄）は未実施のままで、合格扱いしない。

## 第2段階(5) 予約接続・再起動照合と残隔離条件（2026-12-16）

- 実装・試験済み: 予約と実ジョブ投入の所有者付き原子接続（本文owner_id偽装拒否、予約・ジョブ・束縛・冪等キーの同一tx、claimとdispatchの同一tx、終端draining）、再起動時終了照合（queued+heldのみ解放、running系はdraining保持）。関係回帰316件合格・skip24（skipは未実施）。
- 当時未実施（その後(6)の家族限定方針で対象外。以下は前提が変わった場合の参考手順）: 専用低権限OSアカウント作成、候補・対象資源のみへのACL許可とStudio DB・鍵・設定・他ユーザー資源へのACL拒否、実行アカウントへのWindowsファイアウォール送信既定遮断＋許可リスト、Job Objectのメモリ・プロセス数・CPU時間上限。手順: (1) 管理者権限で実行専用ローカルアカウントを作成しログオン権限を制限、(2) 対象フォルダへ当該アカウントの必要最小限ACLを設定しStudio本体フォルダは拒否、(3) ファイアウォールで当該アカウントの送信を遮断し許可先だけ例外、(4) 上限値を設定して上限到達・ACL拒否・送信遮断を実機試験でassert。資源上限（Job Objectのメモリ・プロセス数・CPU時間）は(6)で接続済みであり、専用OSアカウント/ACL・送信遮断は家族限定方針では対象外。
- 認証後本番画面通し確認は未実施。

## 全回帰と needs_review 候補棚卸し（2026-12-16、担当A）

- 基準: v0.10.0、HEAD 4039206、origin 同期・作業ツリー clean、active_jobs 0。
- 全回帰の実行手段: health の test_profiles は空、GitHub 検証は無効のため、
  実機で全回帰を実行する手段は候補の verification_level=full のみ。
  auto_promote と full の併用は仕様で拒否され needs_review で止まる。
  skip は未実施であり合格として扱わない。
- 全回帰の結果（2026-12-16 21時台、候補 4b0f7b33、本節の文書差分のみ）:
  status=failed、regressions.status=timeout、経過約181秒で未完。
  既定タイムアウト180秒（studio/test_runner.py の run_regressions timeout=180）に
  到達したため、総件数・skip総数・失敗総数は取得不可であり、合格ではない。
  log tail は test_remote_job_verification の途中まで ok 表示が続くが、
  出力が切り捨てられているため「失敗0」とは断定しない。
  related 309件で約148秒かかった実績（6aa1d031）からも、全件は180秒に収まらない。
  全回帰を完走させるには full 時のタイムアウト延長等のコード変更が必要であり、
  本担当はコード変更をしない範囲のため未実施。要判断として残す。
- 棚卸し（list_development_jobs、status=needs_review、全ページ）: 表示 242 件
  = auto-promoted and committed 194 件（統合・コミット済み、対応不要）
  + awaiting local review 46 件 + awaiting local review (auto-promote failed) 2 件。
- 真のレビュー待ち 48 件の分類: 統合済み 19 件 / 破棄可 28 件 / 要判断 1 件。
  候補の削除は同意なしには行わない。本記録では削除していない。
- 統合済み 19 件: delegate model/thinking 上書きのファイル分割投入 5 件
  （c4bfafab、74b4893b、d67bd94b、0a69c730、c1eb9930。verification_level=none の
  分割投入で、最終形 6aa1d031 が related 309 件合格で auto-promote 済み）、
  a61ed9e8（5d2ffbf0 で同一差分統合）、ae30a988（b37a543c）、
  8e09ef24（3020136f）、c031ec57（e6da8871）、98c31cc5（d3c41768）、
  84e53f01（bd1f4723）、d9e5d03f（41556aef）、f8b41117（696d0d38）、
  063ee948（71d77d42）、7b2b31c0（auto-promote 失敗後 be565c6 再投入で取込。
  現行 release_guard.py に safe_print 有り）、e2fbbdb3（a3b9033a 統合反映）、
  9cbbdafb（f7b5632d 統合反映）、1c42b741・7c048aa3（2026-12-15 の照合で
  取込済み・破棄可と判定記録あり）。
- 破棄可 28 件: c26f17a3（a61ed9e8 の旧版、同日同分の投入で差分が大きい）、
  70f9049f・d2249b16（/remote UX 第2・第1候補。第3候補 84e53f01 統合で置換）、
  d2f3851e・485f6078（reboot.bat 追加。現行 project に存在）、
  78dd4cf1（CLAUDE.md 配置。現行 project に存在し gitignore のため手渡し管理）、
  2026-12-11〜12-12 の旧連鎖 22 件（1472bc93、3287c9c8、48cdd403、7edc8189、
  54f9a38c、2e7c415a、356edee1、93be07e3、9c8f3fce、8ec393fa、e9098d0b、
  50136f29、5ee8abc2、d38ee27d、c48bca07、905f8f0b、de35ace5、60039837、
  27e8d4d5、e84af7bd、5b01169b、023c5182。v0.7.2〜v0.8.0 候補で studio07
  旧パッケージ前提。2026-12-15 棚卸しで全件破棄可・要救出なしと判定。
  de35ace5 は疎通 smoke、27e8d4d5 は差分 0）。
- 要判断 1 件: 26db5814（資源割当の帰属履歴永続化）。2026-12-15 に
  「正式反映しない条件でレビュー結果を提示」と記録され、同一差分の統合記録は
  ない。後続の 98c31cc5・c031ec57 統合と重なる範囲があるため、削除同意時に
  「後続で充足済みとして破棄」か「差分を救出」かの判断が必要。
  これ以外に要救出の候補はないと判断した。
- 削除の判断材料: 同意があれば auto-promoted 194 件 + 統合済み 19 件 +
  破棄可 28 件 = 241 件が削除対象で、26db5814 のみ判断後。
  全回帰候補 4b0f7b33 は failed のため needs_review の増分はない。
  本節の最終文書候補は auto-promote され、表示上 needs_review に
  auto-promoted and committed として 1 件増えるが対応不要の側に入る。

## 全回帰タイムアウト延長と完走（2026-12-16、担当G）

- 実装: コミット 82540e8。`studio/test_runner.py` に範囲別タイムアウト
  `regression_timeout(config, scope, timeout)` を追加し、既定を
  related=180秒（現行維持）/ full=1800秒とした。従来経路が渡す
  `test_timeout_seconds` 既定180は related ではそのまま使い、full では
  1800秒を下限とする。`development.regression_timeouts`
  （`{"related": 秒, "full": 秒}`、10〜1800の整数）でローカル設定から
  上書きでき、不正な設定・scope・timeout は黙って既定へ戻さず
  ValueError で明示する。回帰結果に `timeout_seconds` を記録する。
- テスト: `tests/test_regression_scope.py` に RegressionTimeoutTest
  （既定値、従来180の扱い、設定上書き優先、不正設定拒否、full結果への
  timeout_seconds 記録）を追加。候補 32d2453b の関係回帰 222件合格・
  skip16（58.236秒）で auto-promote・コミット済み。push 後、21:33:06 に
  再起動し health 正常（v0.10.0、active_jobs 0）を確認。
- 全回帰完走: 候補 8577e855（空行整形のみ、verification_level=full、
  基準 HEAD e7a0143）で `timeout_seconds=1800` を確認し、
  Ran 683 tests in 267.863s、OK（skipped=49）、失敗0で完走。
  担当A記録の180秒 timeout 未完は解消。skip 49件は未実施であり
  合格として扱わない。候補自体は full のため needs_review
  （awaiting local review）で未昇格（空行整形のみで実ソースへの
  反映は不要）。

## 全回帰再実行と最終整合（2026-12-16、担当T）

- 基準: v0.10.0（候補・未リリース）、HEAD 85c43b1（担当S統合と担当T文書記録まで）、作業ツリーclean、health正常（active_jobs 0）。第1〜3波の統合（担当A〜S等）後の最終HEADで再実行した。先行実行（HEAD 7ed9603、718件・311.773秒・OK、候補6e245205）は担当S統合前のため本結果で置き換える。
- 実行: 候補 b9d06baf（文書コメントのみ、verification_level=full、timeout_seconds=1800）。結果は Ran 721 tests in 286.523s、OK（skipped=49）、失敗0で完走。候補自体はfullのためneeds_reviewで未昇格（コメントのみで実ソースへの反映は不要）。
- skip49件は未実施であり合格として扱わない。内訳の再分類は本担当では行っていない（既存記録のPOSIX専用等が中心）。
- main統合チェックリストの更新: 全回帰項目を完了にし、推奨の必須ゲートを残り2点（認証後本番画面通し確認、PR #2スレッド処理とmain競合確認）へ更新した。配布config最終監査・統合方式と版数決定・統合後手順確定も未了のまま残す。
- 認証後本番画面の通し確認は未実施。main統合自体も未実施でユーザーの明示承認待ち。

## skip49内訳分類とLinux実行（2026-12-16、担当W）

- 基準: HEAD 339c5a4（担当R統合Bまで）の全回帰728件・OK・skipped=49。
  skip49件はWindows実機では未実施であり合格として扱わない。
  本節はその内訳分類と、Linux複製での代替実行の記録である。
- 内訳（静的分類、合計49件）:
  (A) POSIX専用統合クラス32件: test_remote_ssh.RemoteAgentEndToEndTest
  13件、test_ssh_worktree_cleanup.SshWorktreeCleanupTest 11件、
  test_idempotent_resume.SshJobIdempotentResumeTest 8件
  （いずれも `skipUnless(os.name == 'posix')`）。
  (B) POSIX個別10件: test_codex_remote 7件（symlink/mode/信号/
  プロセスグループ）、test_agent 1件（プロセスグループ）、
  test_agent_resident_bundle 1件（POSIXワークスペースルート）、
  test_remote_ssh 1件（鍵ファイル権限、`skipIf(os.name == 'nt')`）。
  (C) symlink作成不可による動的skip 5件: test_agent 1件、
  test_remote_settings 2件、test_remote_ssh 1件、test_os_identity 1件。
  (D) 候補環境にプロジェクトルートのbatが無いため対象外2件:
  test_studio_control のルートstart.bat/reboot.bat確認。
  git・fastapi・node・Edge/Chromium条件のskipはこの49件に含まれない
  （実機では条件を満たして実行されている）。
- Linux実行: 同一SHA 339c5a4をLinux複製リポジトリ（venv、
  requirements導入済み）で `python -m unittest discover -v` 実行。
  結果は Ran 728 tests in 182.743s、725件合格・skipped=2・errors=1。
  上記(A)〜(D)の49件は全件Linuxで実行され合格した
  （(D)は複製がプロジェクト全体のためルートbatが存在して実行）。
  これはLinuxでの代替証跡であり、Windows実機での該当経路は
  未実施のままである。
- Linux側の残り: skipped=2はWindows junction専用1件
  （test_os_identity）と、複製環境にChromium/Edgeが無いための
  test_remote_browser 1件で、どちらも未実施として扱う
  （後者はWindows実機では実行・合格済み）。
  errors=1は test_restart_studio.test_start_studio_uses_replace で、
  os.nameを'nt'に差し替えるためLinuxではpathlibがWindowsPathを
  生成できず失敗する試験側の非互換であり、本体コードの
  Windows動作の不合格ではない。修正は本担当の範囲外（文書のみ）。
- 注意: 初回Linux実行では実行環境のproxy系環境変数
  （NO_PROXYの書式含む）がhttpxへ混入し23件が失敗したが、
  proxy系変数を外した再実行で上記の結果となり、コード起因では
  ないことを切り分けた。Linuxで回帰を回す際はproxy系環境変数を
  外すこと。
- 認証後本番画面の通し確認は未実施。

## 旧版記録 `archive/verification/` との関係

- `docs/archive/verification/` は v0.7.3 時点の検証証跡の保管場所（旧版記録）。
  当時のテスト結果・受入記録であり、現行候補の確認結果ではない。
  証跡ファイル自体は変更しない。
- 本書 `docs/VERIFICATION.md` は現行の実機確認項目と、その結果記録欄。
  新しい実機確認の結果は本書の「結果記録」に追記する。
- 名前が似ているが役割は別である。旧版証跡を本書へ移したり、
  本書の項目を `archive/verification/` へ書いたりしない。

## 記録の仕方

- 確認したら「結果記録」表に、日付・対象バージョン（候補の場合は
  コミット SHA も）・実施環境・結果・証跡（ログの場所等）を追記し、
  対応する項目のチェックを付ける。
- 未実施・失敗を合格として記録しない。失敗した場合は原因と
  切り分け結果を残し、項目のチェックは付けない。
- 秘密情報（鍵・トークン・パスワード等）は本書にも書かない。

## 確認項目

### 1. 配置・有効化（自宅 PC）

- [ ] CLAUDE.md を実機プロジェクトルート
  `D:\program\python\Local AI Studio\CLAUDE.md` に配置した
  （.gitignore 登録のため自動では届かない。手渡し済み）。
- [ ] SSH とエージェントを Web UI `/remote` で有効化し、SSH ターゲット
  登録・エージェント登録まで行った（初期値は無効）。
- [ ] 有効化後、`get_development_health` の `remote` が有効状態を返す。
- [ ] MCP 候補の正式反映を 1 回通しで確認した
  （候補 → テスト → needs_review → ローカル承認 → 反映 → 動作確認）。
- [ ] MCP 経由の適用（決定的パッチ投入から反映まで）を通しで確認した。
- [ ] 他プロジェクトを対象に、指示書（CLAUDE.md / AGENTS.md）を読んで
  開発する経路を実プロジェクトで確認した。
- [ ] 入口（登録・接続・投入）から出口（結果回収・後始末）まで
  通しで確認した。

### 2. A: SSH 方式（対象 PC: OfficeKeep の Linux PC）

- [ ] A0: SSH 接続・環境調査。対象 PC の SSH サーバー稼働、ホスト鍵
  フィンガープリント固定、専用（非 sudo）ユーザー、鍵認証で接続でき、
  `probe` 相当で OS・Git・Python・PHP・プロジェクト状態を確認できる。
  LAN 内限定が効いている。
- [ ] A1: リモートソース取得。指定ファイルと指示書を取得でき SHA が
  記録される。秘密ファイル・範囲外パス・シンボリックリンクが拒否
  される。指示書の矛盾・取得失敗で停止する。
- [ ] A2: 隔離作業領域。基準 SHA から独立 worktree を作れ、既存作業
  ツリーが不変である。未コミット変更・先行コミットがある状態でも
  既存ツリーを壊さない。
- [ ] A3: 差分適用・検査。候補を worktree へ適用し、対象 PC 上で固定
  テストプロファイルを実行して、差分・結果を回収できる。テスト未実施が
  合格扱いにならない。
- [ ] A4: 障害・復旧。通信断・キャンセル・再開（明示リトライ）を
  確認できる。状態不明な操作を再実行しない。
- [ ] A5: worktree自動破棄。期限切れcleanだけが消え、期限内/dirty/locked/
  未登録/実行中/現在ジョブが残ること、明示操作とcreate時自動実行の結果・
  監査記録が一致すること。forced-command方式では対象PC側スクリプト更新後に確認する。

### 3. C: クライアントエージェント方式

- [ ] C1: Python エージェント。`/remote` の登録と同時に生成した配置バンドルを
  対象PCへ展開し、install/start/status/stop/uninstallがユーザ権限で動き、
  既存設定を黙って上書きせず、トークンがログ・画面・監査へ出ないこと。
- [ ] C2: HTTPS 通信。外向き接続のみでジョブ配送・結果回収ができる。
  PC ごと認証・失効が効く。重複配送で再実行しない。
- [ ] C3: Linux 対象 PC で A と同じ試験（取得・隔離・適用・検査・障害）
  をエージェント経由で通過する。
- [ ] C4: Windows 対応。Windows 実機で起動・常駐（ログオン起動・失敗時再起動・
  二重起動防止）・キャンセル・復旧を確認できる。Job Objectで孫プロセスまで
  止まり、タスク登録・pythonw・icacls・mutexが実機で効くこと。
- [ ] C5: ジョブ本体の固定操作列。SSH/エージェント指定ジョブが候補生成から
  対象PC検査・差分回収・worktree後始末まで通り、不合格/未実施が合格扱いに
  ならず、`auto_promote` と併用できないこと。

### 4. B: GitHub 直接編集方式

出口実行（固定作業ブランチ1本の作成・PR・マージ・削除）は実装済み。
設計は [DESIGN_IN_PROGRESS.md](DESIGN_IN_PROGRESS.md)。以下は実機確認。

- [ ] B1: 指定 SHA の取得と一致検証を実リポジトリで確認した。
- [ ] B2: 独立 worktree での固定チェック実行と、結果の SHA 紐付けを
  確認した。
- [ ] B3: 実GitHubで固定作業ブランチ（例 feat/work）を作成し、同名が
  ある場合は上書きせず停止すること、基底SHA固定が効くことを確認した。
  前提: ソース設定 `allow_github_write` 有効、git認証（SSH鍵／資格
  情報ヘルパー）が実機で通ること。
- [ ] B4: 実gh（`gh auth login` 済み）でPR作成・マージを通しで確認した。
  検証不合格SHA・先端不一致・競合PRでは停止し、自動解決しないこと。
  マージ後SHAが返り、再検証できること。
- [ ] B5: マージ後に固定作業ブランチを削除でき、次回同名で作り直せる
  ことを確認した。削除失敗（保護設定等）は明示エラーになること。
  Web UI `/remote` の出口実行欄と設定項目も目視確認した。

### 5. Web UI

- [ ] `/remote` をブラウザで目視確認した（対象 PC・接続方式・ジョブ・
  検証結果・安全実行状態の表示、dry-run・固定操作・ジョブ投入/
  キャンセル・SHA 検証の操作）。
- [ ] `/remote` の設定セクションで設定を保存し、再起動なしで health に
  反映されることを確認した。許可ネットワーク外の未ログイン・
  operator/chat・キーセッションからは設定の表示・変更とも拒否される。
- [ ] 公開URL経由で admin ユーザでログインし、`/local-ai-studio/remote`
  の設定変更と、開発管理画面の正式反映・git操作ができることを確認した。
  operator ユーザとキー／ログインコードセッションでは同じ操作が
  拒否されることも確認した。
- [ ] chat/operatorユーザで他人のチャット/プロジェクト/添付/要約/生成ランが
  一覧にも直接IDでも見えず、所有者なし既存データはadmin/共有資格だけに見えること。
  ローカル管理CLIの引き継ぎ後だけ対象ユーザに見えること。
- [ ] トップ画面のバージョン表示が実態と一致する（Ctrl+F5 で再読み込み
  して確認。表示は `/api/status` の応答から取得する）。
- [ ] 接続確認表示が働く（Ollama 接続中／未接続の切り替わり。
  15 秒ごとの定期確認）。

### 6. 起動・停止・ログ（Windows 自宅 PC）

- [ ] `start.bat` 実行時にコンソールが完全に出ない（Ollama・uvicorn・
  MCP ゲートウェイとも非表示起動）。空白入りパス
  （`D:\program\python\Local AI Studio`）でも動く。
- [ ] `stop.bat` で非表示プロセスが確実に止まる（venv の python.exe が
  ベース Python に解決される環境でも停止対象になるか含む）。
- [ ] エラー時に原因とログの場所が分かる。
- [ ] MCP `studio_restart` の scope=gateway で、応答が返った後に
  MCP接続が切れ、再接続後に `studio_status` が返る（本体の
  started_at は変わらない、実行中ジョブは止まらない）ことを
  確認した。scope=all では本体・ゲートウェイとも入れ替わる。
  失敗時は `runtime/logs/mcp-restart.log` に理由が残る。
- [ ] ログ（`runtime/logs`）の全行に日時が入り、日次分割・保持上限
  （14 日）どおりに動く。起動のたびに前回ログが消えない。
- [ ] 監査ログ（`runtime/remote-audit-YYYY-MM-DD.jsonl` 等、日次分割・保持90日（2026-12-16確定、health実効90確認済み。期限切れ自動削除の長期実効は未確認））に日時が記録される。旧形式ファイルが消えていない。

### 7. 本体（チャット・推論）

- [ ] Windows 実機・GTX 1080・Ollama 実推論で動作する。モデルタグと
  Pascal での動作、モデルごとの num_ctx 上限 16384 を確認した
  （`ollama ps` と `nvidia-smi` で CPU/GPU 配置を見る）。
- [ ] 外部接続（公開 URL 経由の Web UI / MCP / IDE）で疎通する。
  Apache リバースプロキシ設定例（[MCP_REMOTE.md](MCP_REMOTE.md)）が
  実環境で動く。正式な MCP SDK・OAuth への準拠範囲を確認した。
- [ ] クラウド API の実接続とモデル個別パラメーター互換性を確認した。
- [ ] ブラウザで数式の実表示、モデルの画像認識精度を確認した。
- [ ] 実モデルの応答・速度・コンテキスト・JSON 形式への指示追従性を、
  小規模なジョブで評価した。

### 8. VS Code / Continue 連携

- [ ] Continue 実機の承認挙動を確認した（原因確定・解消済みとは
  扱わない。クライアントの承認ポリシーを無効化しない）。
- [ ] 設定例の Edit / Apply でコードの生成・変更が利用できる。
- [ ] 実 GPU・実際の Continue/Cline による Tool Calling、実モデルの
  性能を確認した。Cline 等の完全互換性は未確認として扱う。
- [ ] 小さなファイル読取 → 編集 → ビルドを段階的に確認した。

### 9. 候補の正式反映前

- [ ] 候補版の正式反映前に必要な機能・回帰試験を実機で確認した
  （Windows のプロセス停止、実 GPU を含む）。

## 結果記録

| 日付 | 対象バージョン / SHA | 実施環境 | 項目 | 結果 | 証跡・備考 |
| --- | --- | --- | --- | --- | --- |
| 2026-12-15 | 84e53f013e654bcc8861f3bceb9da3c7 | Windows候補環境 | 関連回帰 | 99件中85件成功、14件未実施、failure/error 0 | test_remote_browserを選定、旧候補から1件増えskip不変。試験個別ログは末尾切り捨て。POSIX専用・symlink条件等のskipあり。 |
| 2026-12-15 | 同上 | 隔離ブラウザ・固定API fixture | 管理者/閲覧者のDOM操作、遷移、保存取消/破棄、設定保持、対象別検証表示、狭幅 | 関連回帰合格 | 実設定・認証済み本番との通信なし。本番の通し確認は未実施。 |
| 2026-12-15 | 同上 | 監督AI V8 | remote.js / remote-settings.js 構文 | 合格 | new Functionによる非実行パース。ホスト専用構文検査器は未導入。 |
| 2026-12-16 | 0.10.0候補 | 実機Windows・静的照合 | 入口漏れ照合 | 漏れなし（Studio116ルート+gateway全登録をstage1判定と突合）。試験列挙漏れ5経路追加、ユーザ管理ゲートをgateway_key中継にも適用 | 実HTTPプローブ未実施。認証後本番画面通し確認未実施 |
| 2026-12-16 | 0.10.0候補 | 実機Windows関係回帰 | skip16分類 | POSIX専用統合13+POSIX権限1+POSIXパス1+symlink作成不可1と確定。全て未実施で合格扱いしない | 当時はLinux実行証跡なし（その後a0d5ada行でLinux実行163件合格・skip0を記録済み）。Windows junction/reparse逸脱試験は不在 |
| 2026-12-16 | eea7608 | 実機Windows関係回帰 | 第2段階(3) OS実体識別・終了証拠 | 238件合格・skip26・failure/error 0。junction拒否、Job Object全終了照会、証拠なし解放拒否を実assert | skipは未実施で合格扱いしない。孫プロセス包含・認証後本番画面通し確認・実行入口解禁は未実施 |
| 2026-12-16 | f55b207 | 実機Windows関係回帰 | 第2段階(4) 実行隔離検証 | tests/test_execution_isolation.py 2件合格・skipなし・failure/error 0。親終了後も孫残存で証拠不完全・解放拒否・解除RESOURCE_BUSY、guard停止で孫heartbeat停止・active=0・証拠付き解放、予約通しを実assert | OSアカウント/ACL・ネットワーク・資源上限の隔離は未成立のため実行入口解禁なし。認証後本番画面通し確認は未実施 |
| 2026-12-16 | 549517b | 実機Windows関係回帰 | 第2段階(5) 予約と実ジョブ投入の所有者付き原子接続・再起動時running予約終了照合 | 316件合格・skip24 | skipは未実施で合格扱いしない。当時は実行入口閉鎖、認証後本番画面通し確認未実施 |
| 2026-12-16 | d9a800f/49b7dd2/00107b4 | 実機Windows関係回帰 | 第2段階(6) 家族限定・事故防止前提の実行解禁 | 経路許可142件・割当183件・資源上限251件合格と記録。12:03:26再起動・version 0.10.0・active_jobs 0 | 専用OSアカウント/ACL・送信遮断は家族限定方針で対象外。認証後本番画面通し確認（家族ユーザー実行入口含む）は未実施で合格扱いしない。skip16 Linux実行は当時未実施、その後実施済み（下行参照） |
| 2026-12-16 | a0d5ada | Linux（Muse環境、複製リポジトリ、ユーザ承認済み） | skip16 Linux実行 | 対象6モジュール163件合格・skip0・failure/error 0（test_remote_ssh/test_codex_remote/test_agent/test_ssh_worktree_cleanup/test_idempotent_resume/test_agent_resident_bundle）。POSIX専用統合・権限・パス・symlink系を含む | 初回はfastapi不足とpythonコマンド不在で失敗し、venv構築とPATH整備後に合格。認証後本番画面通し確認は未実施 |
| 2026-12-16 | 0.10.0候補 | 設計確定・実機関係回帰 | 最終管理者保守復旧契約・監査保持期間 | 最後の管理者は削除・無効化・降格不可、復旧はローカルCLIのみ（Web UI/MCP不可）。監査保持は90日・期限切れ自動削除・拒否監査も90日、既定値を14日から90日へ変更し関係回帰152件合格 | その後9386026で配布config.jsonの明示値も90へ揃え、再起動後healthでaudit_retention_days=90の実効化を確認済み |
| 2026-12-16 | 4039206 + 候補4b0f7b33 | 実機Windows候補環境 | 全回帰（verification_level=full） | timeoutで未完（約181秒、既定180秒上限）。総件数・skip総数取得不可、合格ではない | log tailはtest_remote_job_verification途中まで。full完走にはtimeout延長のコード変更が必要。needs_review棚卸しは本節参照 |
| 2026-12-16 | 339c5a4 | Linux（Muse環境、複製リポジトリ） | skip49内訳分類とLinux実行 | 内訳はPOSIX統合32+POSIX個別10+symlink作成不可5+候補環境bat無し2=49と確定。Linux全件728件中725件合格・skip2・error1で、Windows skip49件は全件Linuxで合格 | Windows実機では49件とも未実施のまま。Linux skip2（junction専用・ブラウザ不在）とerror1（restart試験のWindowsPath非互換）は未実施/試験側非互換として明記。proxy系環境変数を外して実行 |
