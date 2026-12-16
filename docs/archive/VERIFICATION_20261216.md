# 実機確認 旧節アーカイブ（2026-12-16分）

> `docs/VERIFICATION.md` の肥大化対応（2026-12-17、タスクJ）で、2026-12-16分の旧節を原文のまま移した。現行の実機確認管理は本体 `../VERIFICATION.md` が正本であり、本書は履歴参照用である。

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
