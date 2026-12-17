"""チャット画面アクセシビリティ（aria・フォーカス・コントラスト・モバイル）の回帰テスト。"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
              for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(fg, bg):
    hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class AccessibilityUiTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = (ROOT / "static" / "index.css").read_text(encoding="utf-8")

    def test_icon_only_controls_and_regions_have_accessible_names(self):
        # 記号だけのボタンは読み上げ名が無いと用途が伝わらない。
        self.assertIn('id="addProject" aria-label="プロジェクトを追加"', self.html)
        self.assertIn('id="toggle" aria-label="チャット一覧を開閉" '
                      'aria-controls="sidebar"', self.html)
        self.assertIn('<aside id="sidebar" aria-label="チャットとプロジェクト">',
                      self.html)
        # ラベル要素の無い select・状態表示・モーダルにも名前と通知経路を付ける。
        self.assertIn('id="scope" aria-label="添付の共有範囲"', self.html)
        self.assertIn('id="status" role="status" aria-live="polite"', self.html)
        self.assertIn('<dialog id="modal" aria-labelledby="modalTitle">', self.html)

    def test_keyboard_focus_is_visible(self):
        # dev.css / remote.css にある :focus-visible が index.css に欠けていた。
        self.assertIn(":focus-visible{outline:2px solid var(--accent)", self.css)
        # 入力欄自体は outline:0 のため、枠側の focus-within で位置を示す。
        self.assertIn("form:focus-within{border-color:var(--accent)}", self.css)

    def test_mobile_tap_targets_and_input_zoom(self):
        mobile = self.css.split("@media(max-width:700px){button,select{", 1)[1]
        self.assertIn("min-height:44px", mobile)
        # 16px未満の入力欄は iOS Safari がフォーカス時に自動ズームする。
        self.assertIn("#chatSearch{font-size:16px}", mobile)
        self.assertIn("@media(prefers-reduced-motion:reduce)", self.css)

    def test_dev_tabs_and_deadline_progress_are_accessible(self):
        # dev画面のタブは role/aria-controls/矢印キー移動を持ち、
        # 制限時間バーは progressbar として割合が読めること（タスクN）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for name in ("live", "events", "diff", "verify", "request"):
            self.assertIn(f'role="tab" id="tabbtn-{name}"', dev)
            self.assertIn(f'aria-controls="tab-{name}"', dev)
            self.assertIn(f'id="tab-{name}" class="tab" role="tabpanel" '
                          f'aria-labelledby="tabbtn-{name}"', dev)
        self.assertIn("e.key==='ArrowRight'", dev)
        self.assertIn("b.tabIndex=on?0:-1", dev)
        self.assertIn('id="deadlineProgress" role="progressbar"', dev)
        self.assertIn("setAttribute('aria-valuenow'", dev)
        self.assertIn('<th scope="col">役割</th>', dev)

    def test_dev_workflow_table_and_git_panel_are_accessible(self):
        # 開発計画表の caption/scope と、Git操作の対象明示・二重実行防止・
        # 結果の live 通知（タスクO）。revert の英語だけ表示へ戻さない。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertIn('id="workflowStageTable"', dev)
        self.assertIn('<caption class="muted subtle">開発計画の工程と状態</caption>', dev)
        self.assertIn('<th scope="col">工程</th>', dev)
        self.assertIn('id="gitNote" class="muted" role="status" '
                      'aria-live="polite"', dev)
        for marker in ("取り消し（revert）",
                       "履歴は書き換えず、変更を打ち消す新しいコミットを作成します",
                       "直近コミットはまだありません",
                       "let gitBusy=false",
                       "if(gitBusy)return",
                       "対象:\\n'+paths.join('\\n')",
                       "コミット対象を1行に1件入力してください"):
            self.assertIn(marker, dev)
        self.assertNotIn("node('button','revert')", dev)
        self.assertNotIn("'対象とメッセージが必要です'", dev)

    def test_text_colors_meet_wcag_aa_contrast(self):
        variables = dict(re.findall(r"--(bg|side|muted|accent):(#[0-9a-fA-F]{6})",
                                    self.css))
        for fg in ("muted", "accent"):
            for bg in ("bg", "side"):
                self.assertGreaterEqual(
                    _contrast(variables[fg], variables[bg]), 4.5,
                    f"--{fg} on --{bg} が WCAG AA (4.5:1) 未満")

    def test_dev_job_stage_japanese_and_diff_summary(self):
        # ジョブの処理段階は既知の英語値を日本語化し未知値は生値を残す。
        # 一覧の件数誤字（承認待ち真）を戻さず、選択中ジョブと差分要約を
        # 読み上げでも判別できるようにする（タスクP）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertIn("const jobStageLabel=stage=>jobStageLabels[stage]", dev)
        self.assertIn("'auto-promoted and committed':'正式反映・コミット済み'", dev)
        self.assertIn("jobStageLabel(r.stage)", dev)
        self.assertNotIn("承認待ち真", dev)
        self.assertIn("b.setAttribute('aria-current','true')", dev)
        self.assertIn("function diffSummary(out)", dev)
        self.assertIn("'ファイル'+files+'件 / +'+add+'行 / -'+del+'行'", dev)
        self.assertIn('id="diffNote" class="muted" role="status" '
                      'aria-live="polite"', dev)
        self.assertIn("差分を取得できませんでした: ", dev)


    def test_dev_cancel_and_workflow_double_guard(self):
        # 候補ジョブ中止と開発計画の登録・再開・中止は実行中の
        # 二重押しを防ぎ、失敗時は対象名と次の確認手順を示す（タスクR）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertIn("if(!selected||$('cancelJob').disabled)return", dev)
        self.assertIn("を中止できませんでした: ", dev)
        self.assertIn('id="submitWorkflow"', dev)
        self.assertIn("let workflowBusy=false", dev)
        self.assertIn("if(workflowBusy)return", dev)
        self.assertIn("開発計画を登録できませんでした: ", dev)
        self.assertIn("入力内容は残っています。", dev)
        self.assertIn("を再開できませんでした: ", dev)
        self.assertIn("を中止できませんでした: '+e.message+"
                      "'。一覧を更新して状態を確認してください。", dev)


    def test_dev_connect_submit_diagnostic_double_guard(self):
        # dev画面の接続・ジョブ投入は実行中の二重実行を防ぎ、投入
        # 成功後の詳細表示失敗を投入失敗と混同させない（再投入で
        # ジョブが重複する）。診断・Git差分は古い応答で新しい表示を
        # 上書きせず、失敗は対象名と再試行方法を示す（タスクU）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let connecting=false",
                       "if(connecting)return;",
                       "接続キーを入力してください",
                       "接続できませんでした: ",
                       "let jobSubmitting=false",
                       "if(jobSubmitting)return;",
                       "ジョブは投入済みです（ID: ",
                       "再投入は不要です。",
                       "投入できませんでした: ",
                       "let diagnosticTicket=0",
                       "ticket!==diagnosticTicket",
                       "を取得できませんでした: ",
                       "let gitDiffTicket=0",
                       "ticket!==gitDiffTicket",
                       "'作業ツリー差分'"):
            self.assertIn(marker, dev)
        self.assertNotIn("text('diagnostic',e.message)", dev)
        self.assertNotIn("'差分取得失敗: '+e.message", dev)

    def test_dev_promote_cancel_workflow_git_reload_split(self):
        # 正式反映は差分取得中・反映中の二重押しを防ぎ、差分取得失敗時は
        # 反映を実行せず、成功後の再読込失敗を失敗と混同させない。
        # 中止・開発計画・Gitコミット/revertも成功後の再読込失敗を
        # 区別し、再実行（特にrevertの打ち消しの打ち消し）を促さない
        # （タスクV）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let promoting=false",
                       "if(!selected||!detail||promoting||cancelling)return",
                       "差分を取得できなかったため、正式反映は実行していません。",
                       "正式反映は完了しましたが、一覧を更新できませんでした: ",
                       "再反映は不要です。",
                       "finally{promoting=false;if(selected===id&&detail?.id===id&&!cancelling){",
                       "if(promoted)detail.promotion={...(detail.promotion||{}),status:'promoted'};syncDetailButtons()",
                       "の中止は完了しましたが、一覧を更新できませんでした: ",
                       "開発計画は登録済みです（ID: ",
                       "再登録は不要です。",
                       "の再開は完了しましたが、一覧を更新できませんでした: ",
                       "入力中の開発計画JSONを入力例で置き換えますか？",
                       "取り消し（revert）は完了しましたが、状態を再読み込み"
                       "できませんでした: ",
                       "打ち消しの打ち消しになるため、押し直さないでください。",
                       "コミットは完了しましたが、状態を再読み込み"
                       "できませんでした: ",
                       "再コミットは不要です。"):
            self.assertIn(marker, dev)


    def test_dev_list_workflow_git_stale_response_guard(self):
        # 検索・ページング・自動更新が重なっても古い一覧応答で
        # 新しい表示を上書きせず、開発計画の詳細も選択と一致する
        # 応答だけ表示する。Git状態の再取得で手編集したコミット
        # 対象を黙って上書きしない（タスクX）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let jobsTicket=0,jobsNextAvailable=false,jobsLoaded=false;",
                       "if(ticket!==jobsTicket)return;",
                       "let workflowsTicket=0,workflowsLoading=false;",
                       "if(ticket!==workflowsTicket)return;",
                       "selectedWorkflow!==wantedWorkflow",
                       "let gitTicket=0,gitPathsAuto='';",
                       "if(ticket!==gitTicket)return;",
                       "編集中のコミット対象はそのままです",
                       "await loadGit(true)",
                       "function detailText(detail){"):
            self.assertIn(marker, dev)


    def test_dev_events_diff_account_stale_response_guard(self):
        # dev画面のイベント履歴・差分・アカウント表示は取得ごとの
        # 世代番号で古い応答・失敗を捨て、自動更新と再読込が重なっても
        # イベントを二重に取り込まない（タスクZ）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("accountBadgeTicket=0;",
                       "const ticket=++accountBadgeTicket;",
                       "if(ticket!==accountBadgeTicket)return;",
                       "let eventsTicket=0,eventsReloading=false;",
                       "ticket=++eventsTicket",
                       "ticket!==eventsTicket)return;",
                       "let diffTicket=0,diffLoadPromise=null,diffLoadingFor=null;",
                       "const ticket=++diffTicket;",
                       "ticket!==diffTicket)return;diff=out;",
                       "if(ticket===diffTicket)text('diffNote'",
                       "diffTicket++;eventsTicket++;"):
            self.assertIn(marker, dev)

    def test_dev_select_job_clears_stale_detail_actions(self):
        # ジョブ選択直後・詳細取得失敗時に、旧ジョブの詳細で
        # 中止・再試行・継承・正式反映を押せないこと。詳細表示後の
        # イベント/一覧更新失敗は詳細取得失敗と区別する（タスクAA）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("detail=null;syncDetailButtons();",
                       "text('jobTitle','ジョブ詳細を読み込み中…')",
                       "text('jobTitle','ジョブ詳細を取得できませんでした')",
                       "詳細が表示されるまで中止・再試行・継承・"
                       "正式反映は操作できません。",
                       "ジョブ詳細は表示しましたが、イベント履歴または一覧を更新できませんでした: ",
                       "ジョブの再投入は不要です。"):
            self.assertIn(marker, dev)


    def test_dev_cancel_promote_busy_not_reenabled_by_refresh_or_reselect(self):
        # 中止・正式反映の実行中に自動更新（renderDetail）や別ジョブ
        # 選択が挟まっても、ボタンを再有効化して旧対象・別対象で
        # 押し直せる状態にしない（タスクAB）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let cancelling=false;",
                       "cancelling=true;syncDetailButtons();",
                       "$('cancelJob').disabled=cancelling||promoting||!detail||!activeStates.includes(r.status);",
                       "$('promoteJob').disabled=cancelling||promoting||!detail||r.status!=='needs_review'||promoted;",
                       "finally{cancelling=false;if(selected===id&&detail?.id===id&&!promoting){",
                       "if(cancelled)detail.status='cancelled';syncDetailButtons()",
                       "if(promoted)detail.promotion={...(detail.promotion||{}),status:'promoted'};syncDetailButtons()"):
            self.assertIn(marker, dev)
        self.assertNotIn("finally{if(!cancelled)$('cancelJob').disabled=false}", dev)
        self.assertNotIn("if(!promoted)$('promoteJob').disabled=false", dev)

    def test_dev_refresh_partial_failure_names_stage(self):
        # 定期更新の部分失敗では失敗した取得を名指しし、稼働状況の
        # 取得に成功した後の失敗で接続表示を「取得失敗」へ戻さない
        # （タスクAC）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let stage='稼働状況';",
                       "stage='ジョブ一覧';await loadJobs();",
                       "stage='ジョブ詳細';",
                       "stage='イベント履歴';await loadEvents()",
                       "stage='開発計画';await loadWorkflows()",
                       "stage+'を更新できませんでした: '",
                       "else if(stage==='稼働状況')text('healthText','取得失敗')",
                       "稼働状況の表示は更新済みです。"):
            self.assertIn(marker, dev)
        self.assertNotIn(
            "text('healthText',e.status===401?'認証が必要':'取得失敗')", dev)



    def test_dev_diff_diagnostic_git_busy_guards(self):
        # 差分取得は同じジョブで重ねず（正式反映は同じPromiseを待つ）、
        # 取得中は古い差分の保存も止める。診断は4ボタン相互排他で
        # aria-busy を付け、Gitコミット/revert中は対象・メッセージ・
        # 状態/差分取得を固定して実行中の編集や古い応答で上書き
        # しない（タスクAD）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ('<button id="loadDiff" disabled title="ジョブを選ぶと使えます">差分を取得</button>',
                       "let diffTicket=0,diffLoadPromise=null,diffLoadingFor=null;",
                       "if(diffLoadPromise&&diffLoadingFor===id)return diffLoadPromise;",
                       "$('diffText').setAttribute('aria-busy','true');",
                       "$('saveDiff').disabled=loading||"
                       "!(diffLoadedFor===selected&&diff);",
                       "ジョブを選んでから「差分を取得」を押してください。",
                       "const diagnosticButtons=['vram','policy','vramHistory','ide'];",
                       "for(const b of diagnosticButtons)$(b).disabled=true;",
                       "$('diagnostic').setAttribute('aria-busy','true');",
                       "function setGitControlsDisabled(v){",
                       "'gitPaths','gitMessage'])$(id).disabled=v}",
                       "if((gitBusy||gitLoading||gitDiffLoading)&&!forcePaths)return;",
                       "gitBusy=true;gitTicket++;gitDiffTicket++;",
                       "if($('gitMessage').value.trim()===message)$('gitMessage').value='';",
                       "async function showGitDiff(staged){if(gitBusy||gitLoading||gitDiffLoading)return;"):
            self.assertIn(marker, dev)
        self.assertNotIn("$('loadDiff').onclick=async()=>{if(!selected)return;", dev)

    def test_dev_submit_connect_workflow_busy_guards(self):
        # ジョブ投入中は入力・閉じる・開き直しを固定し、投入開始後の
        # 編集が完了時の閉鎖で消えないようにする。接続中はキー欄と
        # 更新も固定し、キー欄のEnterで接続できる。開発計画の操作中は
        # JSON・入力例・一覧選択も固定し、自動更新の再描画で
        # 再開・中止が再有効化されない。計画を選び直した直後は旧計画の
        # 状態で再開・中止を押せない。イベント未取得では保存・再読込を
        # 無効化する（タスクAE）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ('<button id="reloadEvents" disabled title="ジョブを選ぶと使えます">先頭から読み直す</button>',
                       '<button id="saveEvents" disabled title="イベントを取得すると保存できます">表示ログを保存</button>',
                       "$('saveEvents').disabled=eventsReloading||!events.length;",
                       "$('reloadEvents').disabled=eventsReloading||!selected;",
                       "for(const id of ['connect','key','refresh'])$(id).disabled=true;",
                       "$('healthText').setAttribute('aria-busy','true');",
                       "$('key').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)",
                       "$('refresh').onclick=()=>{if(connecting)return;",
                       "function setJobFormDisabled(v){",
                       "querySelectorAll('input,select,textarea,button')",
                       "jobSubmitting=true;setJobFormDisabled(true);",
                       "finally{jobSubmitting=false;setJobFormDisabled(false)}",
                       "if(jobSubmitting){text('formStatus','ジョブを投入中です。",
                       "$('closeForm').onclick=()=>{if(jobSubmitting)return;",
                       "b.disabled=workflowBusy;",
                       "selectedWorkflow=r.id;clearWorkflowDetail(r.title);",
                       "$('resumeWorkflow').disabled=workflowBusy||",
                       "$('cancelWorkflow').disabled=workflowBusy||",
                       "'workflowJson','workflowExample','refreshWorkflows','closeWorkflow'",
                       "$('workflows').querySelectorAll('button').forEach(b=>{b.disabled=v;",
                       "$('workflowPanel').setAttribute('aria-busy','true');"):
            self.assertIn(marker, dev)
        self.assertNotIn("jobSubmitting=true;$('submitJob').disabled=true;", dev)
        self.assertNotIn("$('resumeWorkflow').disabled=!['blocked','interrupted'].includes(w.status)", dev)

    def test_dev_stale_failure_and_paging_guards(self):
        # 古い取得の失敗で新しい表示へエラーを上書きせず、ページ移動は
        # 失敗時に表示中のページへ戻して次回に飛ばさない。未選択・
        # 未読込では中止・再試行・継承・前へ・次へを無効化し、件数表示は
        # 読み上げ通知にする（タスクAF）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ('<button id="prev" disabled title="最初のページです">前へ</button>',
                       '<span id="page" class="muted" aria-live="polite"></span>',
                       '<button id="next" disabled title="次のページはありません">次へ</button>',
                       '<button id="cancelJob" disabled title="実行中・待機中のジョブのみ中止できます">中止</button>',
                       '<button id="retryJob" disabled title="失敗・中止・中断したジョブのみ再試行できます">再試行設定</button>',
                       '<button id="extendJob" disabled title="承認待ちの候補のみ継承できます">候補を継承</button>',
                       "catch(e){if(ticket!==jobsTicket)return;throw e}",
                       "catch(e){if(selected!==id||generation!==gen||ticket!==eventsTicket)return;throw e}",
                       "catch(e){if(gen!==generation)return;",
                       "catch(e){if(ticket!==workflowsTicket)return;throw e}",
                       "catch(e){if(ticket!==gitTicket)return;throw e}",
                       "let jobsPaging=false;",
                       "async function loadJobsPage(nextOffset){if(jobsPaging)return;",
                       "if(offset===nextOffset)offset=prevOffset;",
                       "$('next').disabled=jobsPaging||jobsListBlocking"
                       "||!jobsNextAvailable;",
                       "$('prev').onclick=()=>loadJobsPage(",
                       "$('next').onclick=()=>loadJobsPage(offset+pageSize)"):
            self.assertIn(marker, dev)
        self.assertNotIn("$('next').onclick=()=>{offset+=pageSize;", dev)
    def test_dev_events_reload_and_workflow_list_busy_guards(self):
        # イベント読み直し中は空・途中状態のログ保存と連打を止め、
        # 失敗時は表示中の履歴へ戻す。開発計画の登録・再開・中止中は
        # 「開発計画」ボタンからの再取得で旧状態を上書きしない（タスクAG）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let eventsTicket=0,eventsReloading=false;",
                       "if(eventsReloading||!selected)return;",
                       "const id=selected,gen=generation,prevEvents=events,prevCursor=cursor;",
                       "events=prevEvents;cursor=prevCursor;renderEvents()",
                       "イベント履歴を読み直せませんでした: ",
                       "表示中の履歴はそのままです。",
                       "$('eventRows').setAttribute('aria-busy','true');",
                       "$('eventRows').removeAttribute('aria-busy');",
                       "$('saveEvents').onclick=()=>{if(eventsReloading)return;",
                       "$('workflowList').onclick=()=>{if(workflowBusy||workflowsLoading)return;",
                       "$('closeWorkflow').onclick=()=>{if(workflowBusy)return;",
                       "'refreshWorkflows','closeWorkflow','workflowList']"):
            self.assertIn(marker, dev)
        self.assertNotIn("$('reloadEvents').onclick=()=>loadEvents(true)", dev)

    def test_dev_git_fetch_mutual_exclusion(self):
        # Git状態取得と差分取得を重ねると完了順で表示が食い違い、
        # 取得中にコミット/revertを始めると完了処理がボタン状態を
        # 上書きする。取得同士とコミット/revertを相互に止め、
        # 状態欄へ aria-busy を付ける（タスクAH）。コミット/revert後の
        # 再読込で作り直した revert ボタンが無効のまま残らないことも守る（タスクAI）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let gitLoading=false,gitDiffLoading=false;",
                       "function setGitFetchDisabled(v){",
                       "function syncGitButtons(){",
                       "['gitDiffStaged','ステージ済み差分を表示']",
                       "document.querySelectorAll('#gitCommits button')",
                       "if((gitBusy||gitLoading||gitDiffLoading)&&!forcePaths)return;",
                       "gitLoading=true;setGitFetchDisabled(true);",
                       "$('gitStatus').setAttribute('aria-busy','true');",
                       "$('gitStatus').removeAttribute('aria-busy');",
                       "if(!gitBusy&&!gitDiffLoading)setGitFetchDisabled(false)",
                       "gitDiffLoading=true;setGitFetchDisabled(true);",
                       "finally{gitDiffLoading=false;",
                       "if(!gitBusy&&!gitLoading)setGitFetchDisabled(false)",
                       "b.disabled=gitBusy||gitLoading||gitDiffLoading;",
                       "document.querySelectorAll('#gitCommits button').forEach(x=>x.disabled=true);",
                       "if(!gitLoading&&!gitDiffLoading)document.querySelectorAll('#gitCommits button').forEach(x=>x.disabled=false);"):
            self.assertIn(marker, dev)

    def test_dev_workflow_stage_attempt_buttons_busy_guard(self):
        # 開発計画の登録・再開・中止中は工程表の子ジョブボタンも止め、
        # 再取得で作り直しても再有効化せず、完了後は無効のまま残さない。
        # 読み上げ名に対象ジョブと状態を含める（タスクAJ）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("b.type='button';b.disabled=workflowBusy||!aid;",
                       "b.ariaLabel='子ジョブ '+aid.slice(0,8)",
                       "b.onclick=()=>{if(workflowBusy||!aid)return;selectJob(aid)",
                       "$('workflowStages').querySelectorAll('button')"
                       ".forEach(b=>{b.disabled=v;"):
            self.assertIn(marker, dev)

    def test_dev_cancel_promote_block_retry_extend(self):
        # 中止・正式反映の実行中は再試行設定・候補継承も止め、自動更新の
        # 再描画で再有効化しない。完了後は現在の詳細状態で戻し、無効の
        # まま残さない（タスクAK）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("$('retryJob').disabled=cancelling||promoting||",
                       "$('extendJob').disabled=cancelling||promoting||",
                       "if(detail&&!cancelling&&!promoting)openForm(",
                       "cancelling=true;syncDetailButtons();",
                       "promoting=true;syncDetailButtons();",
                       "$('extendJob').disabled=cancelling||promoting||!detail||"
                       "r.status!=='needs_review';"):
            self.assertIn(marker, dev)

    def test_dev_cancel_promote_completion_restores_current_detail(self):
        # 中止・正式反映の実行中に別ジョブへ切り替えると、その詳細の
        # ボタンは実行中フラグで無効化される。完了処理は旧対象だけを
        # 戻すため、現在の詳細で描画し直さないと自動更新を切った画面で
        # 無効のまま残る。中止中は正式反映も開始できない（タスクAL）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("$('promoteJob').disabled=cancelling||promoting||",
                       "if(!selected||!detail||promoting||cancelling)return;",
                       "else if(detail&&!promoting)renderDetail(detail)",
                       "else if(detail&&!cancelling)renderDetail(detail)"):
            self.assertIn(marker, dev)

    def test_dev_workflow_load_double_guard(self):
        # 開発計画一覧の手動更新・再オープンを連打で重ねず、取得中は
        # aria-busy を付ける。計画操作中は完了してもボタンを戻さず、
        # 後から始まった取得を先の完了で止めない（タスクAM）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let workflowsTicket=0,workflowsLoading=false;",
                       "async function loadWorkflows(){"
                       "const ticket=++workflowsTicket;"
                       "workflowsLoading=true;",
                       "workflowsLoading=true;syncHeaderButtons();",
                       "$('workflows').setAttribute('aria-busy','true');",
                       "try{return await loadWorkflowsInner(ticket)}",
                       "finally{if(ticket===workflowsTicket){"
                       "workflowsLoading=false;",
                       "workflowsLoading=false;$('workflows')"
                       ".removeAttribute('aria-busy');"
                       "syncHeaderButtons()}",
                       "$('workflowList').onclick=()=>{"
                       "if(workflowBusy||workflowsLoading)return;",
                       "$('refreshWorkflows').onclick=()=>{"
                       "if(!workflowBusy&&!workflowsLoading)"):
            self.assertIn(marker, dev)


    def test_dev_event_detail_button_accessible_name(self):
        # 同じ kind のイベントボタンが並ぶため、読み上げ名と title に
        # 時刻を含めて対象を判別できるようにする（タスクAN）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("b.type='button';const eventTime=",
                       "b.ariaLabel='イベント '+e.kind+'（'+eventTime+"
                       "'）の詳細を表示';b.title=b.ariaLabel;",
                       "tr.append(node('td',eventTime),node('td'))"):
            self.assertIn(marker, dev)

    def test_dev_connect_failure_restores_previous_key(self):
        # 直接接続の確認前に差し替えた未確認キーを失敗後も残すと、
        # 自動更新まで誤ったキーで失敗し続ける。以前のキーへ戻し、
        # キー欄のEnterはIME変換中には発火させない（タスクAO）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("const previousKey=key;",
                       "if(!remoteWeb)key=previousKey;",
                       "以前の接続キーに戻しました",
                       "e.key==='Enter'&&!e.isComposing"):
            self.assertIn(marker, dev)

    def test_dev_search_waits_for_ime_composition(self):
        # ジョブ検索はIME変換中の未確定文字列では発火せず、確定後に
        # debounce 検索する（タスクAP）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("const scheduleJobSearch=()=>{",
                       "$('search').oninput=e=>{if(!e.isComposing)"
                       "scheduleJobSearch()};",
                       "$('search').addEventListener("
                       "'compositionend',scheduleJobSearch);"):
            self.assertIn(marker, dev)

    def test_dev_job_form_reopen_keeps_unsaved_input(self):
        # ジョブ投入フォームの開き直しは入力欄を初期化するため、
        # 表示中に入力した指示は確認なしに消さない。開いたら目標欄へ
        # フォーカスを移す（タスクAQ）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function jobFormDirty(){return "
                       "!$('formPanel').hidden&&['goal','files',",
                       "if(jobFormDirty()&&!confirm("
                       "'入力中のジョブ指示を破棄して開き直しますか？",
                       "$('formPanel').scrollIntoView({block:'start'});"
                       "$('goal').focus()}"):
            self.assertIn(marker, dev)

    def test_dev_disabled_reasons_and_focus_return(self):
        # dev画面で状態により押せないボタンは理由を title で示し、
        # パネル・通知を閉じた後はフォーカスを入口へ戻す（タスクAR）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ('<button id="promoteJob" disabled '
                       'title="承認待ちの候補のみ正式反映できます">',
                       '<button id="resumeWorkflow" disabled '
                       'title="再開できる開発計画を選んでください',
                       '<button id="saveDiff" disabled '
                       'title="差分を取得すると保存できます">',
                       "function syncPageButtons(pageOffset=offset){",
                       "$('prev').title=jobsPaging?'ページを移動中です'",
                       "$('next').title=jobsPaging?'ページを移動中です'",
                       "const detailReason=cancelling?'候補ジョブを中止中です':"
                       "promoting?'正式反映中です':!detail?",
                       "$('cancelJob').title=detailReason||",
                       "$('promoteJob').title=detailReason||",
                       "$('resumeWorkflow').title=workflowBusy?",
                       "$('cancelWorkflow').title=workflowBusy?",
                       "$('refresh').focus();loadJobs().catch(showJobsLoadError)};",
                       "$('formPanel').hidden=true;formRetry=null;"
                       "$('newJob').focus()};",
                       "$('workflowHeading').focus();",
                       "$('workflowPanel').hidden=true;"
                       "$('workflowList').focus()};",
                       "await selectJob(submitted);$('jobTitle').focus();"):
            self.assertIn(marker, dev)

    def test_dev_event_diff_button_reasons_stay_in_sync(self):
        # イベント／差分ボタンの title は状態変化のたびに付け直し、
        # 押せるのに初期文言（ジョブを選ぶと使えます等）が残らない
        # ようにする（タスクAS）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function syncEventButtons(){",
                       "$('saveEvents').title=eventsReloading?"
                       "'イベント履歴を読み直し中です'",
                       "$('reloadEvents').title=eventsReloading?"
                       "'イベント履歴を読み直し中です'",
                       "function syncDiffButtons(){",
                       "$('loadDiff').title=loading?'差分を取得中です'",
                       "$('saveDiff').title=loading?"
                       "'差分を取得中です。古い差分は保存できません'",
                       "syncDiffButtons();syncEventButtons();",
                       "eventsReloading=true;syncEventButtons();",
                       "diffLoadPromise=null;diffLoadingFor=null;"
                       "syncDiffButtons();",
                       "})();syncDiffButtons();return diffLoadPromise}"):
            self.assertIn(marker, dev)
        self.assertNotIn("$('loadDiff').disabled=false;"
                         "$('saveDiff').disabled=", dev)
        self.assertNotIn("$('reloadEvents').disabled=!selected;", dev)

    def test_dev_header_workflow_git_diagnostic_disabled_reasons(self):
        # 更新・接続・ジョブ入口・開発計画・Git・診断ボタンが押せない
        # 理由を title で示し、計画操作完了後に「操作中」の title が
        # 残らないようにする（タスクAT）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function syncHeaderButtons(){",
                       "refreshing?'更新中です'",
                       "connecting?'接続中です'",
                       "submitting?'ジョブを投入中です。",
                       "wfBusy?'開発計画を操作中です'",
                       "wfLoading?'開発計画を読み込み中です'",
                       "function syncWorkflowButtons(){",
                       "$('resumeWorkflow').disabled=workflowBusy||"
                       "!workflowData||",
                       "!workflowData?'再開できる開発計画を選んでください'",
                       "finally{setWorkflowBusy(false)}",
                       "function syncGitButtons(){",
                       "gitBusy?'Git操作を実行中です'",
                       "gitLoading?'Git状態を取得中です'",
                       "gitDiffLoading?'Git差分を取得中です'",
                       "$(b).title=label+'を取得中です'",
                       "$('closeForm').title=v?'ジョブを投入中は"
                       "閉じられません'"):
            self.assertIn(marker, dev)
        self.assertNotIn("if(workflowData){$('resumeWorkflow')"
                         ".disabled=!", dev)

    def test_dev_detail_buttons_sync_reasons(self):
        # 詳細ボタンは同期関数で決め直し、中止中は正式反映も止め、
        # 選択直後の読み込み中も理由を示し、成功後の再読込失敗でも
        # 中止済み・正式反映済みを再有効化しない（タスクAU）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function syncDetailButtons(){",
                       "!detail?'ジョブ詳細を読み込み中です':null;",
                       "cancelling=true;syncDetailButtons();",
                       "promoting=true;syncDetailButtons();",
                       "detail=null;syncDetailButtons();",
                       "if(cancelled)detail.status='cancelled';"
                       "syncDetailButtons()",
                       "status:'promoted'};syncDetailButtons()",
                       "$('promoteJob').textContent=promoted?"
                       "'正式反映済み':'正式反映';"):
            self.assertIn(marker, dev)
        self.assertNotIn("$('cancelJob').disabled=true;"
                         "$('retryJob').disabled=true;", dev)

    def test_dev_diff_and_event_empty_states(self):
        # 差分・イベントの空状態は次アクションを示し、差分なしで
        # 取得済みの保存ボタンは「取得すると保存できます」と誤案内
        # しない（タスクAV）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("差分がないため保存する内容がありません",
                       "差分はまだ取得していません。"
                       "「差分を取得」を押してください。",
                       "差分はありません（候補の変更がまだ無いか、"
                       "稼働版と同一です）",
                       "イベント履歴を読み込み中です…",
                       "イベントはまだありません。ジョブが進行すると、"
                       "ここに履歴が表示されます。",
                       "else if(eventDetailEl.textContent.startsWith("
                       "'イベントはまだありません')"):
            self.assertIn(marker, dev)
        self.assertNotIn("text('diffText','未取得')", dev)

    def test_dev_job_search_blocks_paging_until_latest_load(self):
        # 検索・状態フィルタの取得中は前へ／次へを理由付きで止め、
        # offset だけ進んで先頭ページを飛ばさない。自動更新では
        # 止めず、古い取得の完了でロックを解かない（タスクAW）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let jobsListBlocking=false,jobsBlockingTicket=0;",
                       "async function loadJobs(blockPaging=false){",
                       "jobsBlockingTicket=ticket;",
                       "$('jobs').setAttribute('aria-busy','true');",
                       "ticket===jobsBlockingTicket",
                       "$('jobs').removeAttribute('aria-busy');",
                       "loadJobs(true).catch(showJobsLoadError)",
                       "jobsListBlocking?'ジョブ一覧を更新中です'"):
            self.assertIn(marker, dev)
        self.assertEqual(dev.count("loadJobs(true).catch(showJobsLoadError)"), 2)
        self.assertIn("stage='ジョブ一覧';await loadJobs();", dev)

    def test_dev_workflow_list_loading_and_failure_empty_state(self):
        # 開発計画一覧は、計画ボタンが無い間の読み込み中を見える文言で
        # 示し、失敗時は読み込み中のまま残さず再試行案内へ戻す。
        # 既存一覧がある再読込では表示を消さない（タスクAX）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("if(!workflowsEl.querySelector('button'))"
                       "workflowsEl.replaceChildren(node('p',"
                       "'開発計画を読み込み中です…','muted'));",
                       "workflowsEl.textContent.startsWith("
                       "'開発計画を読み込み中')",
                       "'開発計画を取得できませんでした: '"
                       "+e.message+'。「一覧更新」を押して"
                       "再試行してください。'"):
            self.assertIn(marker, dev)


    def test_dev_workflow_buttons_show_busy_reason_and_current(self):
        # 開発計画一覧・子ジョブボタンは計画操作中は理由を title で
        # 示し、完了後は対象名へ戻す。選択中の計画は aria-current
        # でも分かる（タスクAY）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("b.dataset.label='開発計画「'+r.title+'」を表示';",
                       "if(selectedWorkflow===r.id)"
                       "b.setAttribute('aria-current','true');",
                       "b.title=workflowBusy?'開発計画を操作中です。"
                       "完了を待ってください':b.dataset.label;",
                       "b.dataset.label=b.ariaLabel;",
                       "$('workflowJson').title=v?'開発計画を操作中は"
                       "編集できません。完了を待ってください':'';"):
            self.assertIn(marker, dev)


    def test_dev_json_fields_name_the_field_on_parse_error(self):
        # dev画面のJSON欄は構文エラー時に欄名と直し方を示し、
        # aria-invalid とフォーカスで対象欄を明示する。空白のみの
        # 計画JSONも空として具体的に止める（タスクAZ）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function jsonField(id,label,fallback={})",
                       "label+'のJSONが正しくありません: '",
                       "括弧・カンマ・引用符を確認してください。",
                       "label+'が空です。JSONを入力してください。'",
                       "jsonField('ranges','編集行範囲')",
                       "jsonField('patches','厳密な編集内容')",
                       "jsonField('workflowJson','計画・工程',null)",
                       "e.target.removeAttribute('aria-invalid')"):
            self.assertIn(marker, dev)

    def test_dev_empty_tables_explain_next_state(self):
        # dev詳細の工程表・イベント表・計画工程の試行欄は、空のとき
        # 空白のままにせず次に起きることを示す（タスクBB）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("工程はまだありません。ジョブが進行すると、"
                       "ここに工程ごとの状態が表示されます。",
                       "td.colSpan=4",
                       "イベントはまだありません。ジョブが進行すると、"
                       "ここに履歴が表示されます。",
                       "td.colSpan=3",
                       "if(!attempts.length)td.append("
                       "node('span','未実行','muted'))"):
            self.assertIn(marker, dev)

    def test_dev_diff_events_save_feedback(self):
        # dev画面の差分・イベント保存は成功・失敗・保存対象なしを
        # 状態欄へ出し、例外のまま・無言にしない（タスクBC）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("表示ログを保存しました: ",
                       "表示ログを保存できませんでした: ",
                       "保存するイベントがまだありません。",
                       "全差分を保存しました: ",
                       "全差分を保存できませんでした: ",
                       "保存する差分がありません。"):
            self.assertIn(marker, dev)

    def test_dev_job_form_validation_names_the_field(self):
        # devジョブ投入フォームはサーバーの汎用英語エラーで返される
        # 前に、目標・ファイル件数・重複・指示／受入条件・編集範囲・
        # パッチ対象・リモート検証欄を欄名と直し方で止め、対象欄へ
        # aria-invalid とフォーカスを付ける。検証はフォーム無効化の
        # 前に行い、無効化でフォーカスが効かない経路を塞ぐ（タスクBE）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function validateJobForm(){",
                       "function jobFieldError(id,message){",
                       "改修目標が空です。何をどう変えるか入力してください",
                       "対象ファイルは既存・新規合わせて8件までです",
                       "が重複しています（大文字小文字違いも同じ扱い）",
                       "設計・実装指示が空です。直接／パッチ方式では必須です",
                       "受入条件が空です。直接／パッチ方式では必須です",
                       "は既存ファイルにありません。既存ファイルへ追加するか",
                       "厳密な編集内容の対象が宣言ファイルと一致しません",
                       "基準SHAは40桁（または64桁）の小文字16進のフルSHAで",
                       "エージェント側ワークスペースはエージェント方式のみです",
                       "タイムアウト秒は30〜3600の整数で入力してください",
                       "let req;try{req=validateJobForm()}catch(err){",
                       "querySelectorAll('[aria-invalid]')"):
            self.assertIn(marker, dev)
        # 検証は無効化より前に完了する（無効化後の focus は効かない）。
        self.assertLess(dev.index("req=validateJobForm()"),
                        dev.index("jobSubmitting=true;setJobFormDisabled(true)"))


    def test_dev_workflow_form_validation_before_disable(self):
        # 開発計画JSONは無効化前に構造まで検証し、工程番号と項目名で
        # 直し方を示して対象欄へ aria-invalid とフォーカスを付ける。
        # 構造不足がサーバーの汎用英語エラーだけにならない（タスクBF）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function validateWorkflowRequest(){",
                       "function workflowFieldError(message){",
                       "title は空白でない200文字以内で入力してください",
                       "steps は1〜12件の配列で入力してください",
                       "の対象ファイルが重複しています"
                       "（大文字小文字違いも同じ扱い）",
                       "方式のため '+k+' が必須です",
                       "の patches の対象が files・new_files と"
                       "一致しません",
                       "開発計画の全工程は同じ workspace に"
                       "してください",
                       "の fallback.mode は direct か patch で"
                       "入力してください",
                       "let req;try{req=validateWorkflowRequest()}"
                       "catch(err){"):
            self.assertIn(marker, dev)
        # 検証は無効化より前に完了する（無効化後の focus は効かない）。
        self.assertLess(dev.index("req=validateWorkflowRequest()"),
                        dev.index("setWorkflowBusy(true);let submitted=null"))

    def test_dev_job_list_load_failure_explains_stale_and_retry(self):
        # 検索・状態フィルタ・ページ送り・通知を閉じた直後の一覧取得
        # 失敗は生エラーだけにせず、表示中が前回取得分か初回未表示か、
        # ページ位置を戻したかと次アクションを示す（タスクBG）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let jobsTicket=0,jobsNextAvailable=false,"
                       "jobsLoaded=false;",
                       "function showJobsLoadError(e,paging=false){",
                       "ジョブ一覧を取得できませんでした: ",
                       "表示中の一覧は前回取得したままで、"
                       "検索・状態・ページの条件とは一致しない場合があります。",
                       "一覧はまだ表示できていません。",
                       "ページ位置は元に戻しました。",
                       "接続と権限を確認して、検索・状態フィルタを"
                       "操作するか「更新」を押して再試行してください。",
                       "jobsLoaded=true;detectJobTransitions(rows);",
                       "loadJobs().catch(showJobsLoadError)};",
                       ".catch(e=>showJobsLoadError(e,true))"):
            self.assertIn(marker, dev)
        self.assertEqual(
            dev.count("loadJobs(true).catch(showJobsLoadError)"), 2)
        self.assertEqual(
            dev.count(".catch(e=>showJobsLoadError(e,true))"), 2)
        # 一覧取得経路に生エラーだけの表示を残さない。
        self.assertNotIn("loadJobs(true).catch(error)", dev)
        self.assertNotIn("loadJobs().catch(error)", dev)

    def test_dev_workflow_list_load_failure_explains_stale_and_retry(self):
        # 開発計画一覧の取得失敗は生エラーだけにせず、表示中が前回
        # 取得分か初回未表示か、一覧更新済みで詳細だけ失敗したかと
        # 次アクションを示す（タスクBH）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let workflowsLoaded=false;",
                       "function showWorkflowsLoadError(e){",
                       "開発計画を取得できませんでした: ",
                       "一覧は更新済みで、選択中の計画の詳細だけ"
                       "表示できていません。",
                       "表示中の一覧は前回取得したままで、"
                       "最新とは限りません。",
                       "一覧はまだ表示できていません。",
                       "接続と権限を確認して、「一覧更新」を押して"
                       "再試行してください。",
                       "workflowsLoaded=true;if(wantedWorkflow){",
                       "e.workflowListUpdated=true;throw e",
                       "loadWorkflows().catch(showWorkflowsLoadError)"):
            self.assertIn(marker, dev)
        self.assertEqual(
            dev.count("loadWorkflows().catch(showWorkflowsLoadError)"), 3)
        # 一覧取得経路に生エラーだけの表示を残さない。
        self.assertNotIn("loadWorkflows().catch(error)", dev)

    def test_dev_select_job_clears_stale_detail_panels(self):
        # 別ジョブ選択時に旧ジョブのバッジ・指標・工程・検証・
        # イベントが残らず、取得失敗は理由と次アクションを示す
        # （タスクBI）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("text('jobBadge','');$('jobBadge').className='badge';",
                       "$('jobMetrics').replaceChildren();"
                       "$('steps').replaceChildren();",
                       "$('deadlineProgress').setAttribute"
                       "('aria-valuenow','0');",
                       "$('modelMetrics').replaceChildren();",
                       "for(const panelId of ['modelInput','thinking',"
                       "'answer','verification','remoteVerification',"
                       "'instructionConflicts','review','git',"
                       "'requestText'])text(panelId,'未取得');",
                       "$('eventRows').replaceChildren();"
                       "text('eventCount','');syncEventButtons();",
                       "throw new Error('ジョブ詳細を取得できません"
                       "でした: '+e.message+",
                       "接続と権限を確認して、一覧から選び直して"
                       "ください。"):
            self.assertIn(marker, dev)
        # 詳細取得より前に旧表示を消す。
        self.assertLess(dev.index("$('steps').replaceChildren();"),
                        dev.index("r=await api(apiBase+'/jobs/'+id)"))
        self.assertNotIn("表示中の旧詳細では操作できません", dev)


    def test_dev_select_workflow_clears_stale_detail(self):
        # 別計画選択時に旧計画の概要・工程表・詳細JSONを残さず、
        # 取得失敗で読み込み中表示のままにしない（タスクBJ）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function clearWorkflowDetail(title){"
                       "workflowData=null;",
                       "の詳細を読み込み中です…');"
                       "$('workflowStages').replaceChildren();"
                       "$('workflowStageTable').hidden=true;",
                       "$('workflowDetail').hidden=true;"
                       "text('workflowDetail','')}",
                       "selectedWorkflow=r.id;"
                       "clearWorkflowDetail(r.title);",
                       "選択した開発計画の詳細を表示できていません。"
                       "「一覧更新」を押して再試行してください。"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("clearWorkflowDetail(r.title);"),
                        dev.index("loadWorkflows().catch"
                                  "(showWorkflowsLoadError)};return b"))

    def test_git_load_failure_shows_freshness(self):
        # Git状態・差分の取得失敗で、表示中が前回取得分か初回
        # 未表示かを示し、古い表示を最新と誤認させない（タスクBK）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("let gitStatusLoaded=false,gitDiffLoadedLabel='';",
                       "gitStatusLoaded=true;text('gitStatus'",
                       "表示中の状態・直近コミット・コミット対象は"
                       "前回取得したままで、最新とは限りません。",
                       "状態はまだ表示できていません。",
                       "gitDiffLoadedLabel=label;",
                       "表示中の差分は前回取得した「'",
                       "今回取得しようとした「'",
                       "差分はまだ表示できていません。"):
            self.assertIn(marker, dev)
        self.assertNotIn("text('gitStatus','取得失敗: '", dev)

    def test_dev_account_badge_failure_explains_reason_and_retry(self):
        # 主体表示の取得失敗は理由と未確認の範囲、再試行方法を
        # 示し、古いセッション期限titleを残さない（タスクBL）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("accountLabel='主体表示の取得失敗: '+e.message+",
                       "ログイン主体と権限は確認できていません。",
                       "接続を確認して「更新」を押してください",
                       "el.title=accountLabel.startsWith"
                       "('主体表示の取得失敗')?accountLabel:"):
            self.assertIn(marker, dev)
        self.assertNotIn("accountLabel='主体表示の取得失敗';", dev)

    def test_git_commit_validation_focuses_missing_field(self):
        # Gitコミットの入力不足は対象欄へaria-invalidとフォーカスを
        # 付け、入力し直しで解く（タスクBO）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("for(const id of ['gitPaths','gitMessage'])"
                       "$(id).addEventListener('input',"
                       "()=>$(id).removeAttribute('aria-invalid'));",
                       "const field=$(!paths.length?'gitPaths':'gitMessage');"
                       "field.setAttribute('aria-invalid','true');",
                       "field.focus();return}",
                       "$('gitPaths').removeAttribute('aria-invalid');"
                       "$('gitMessage').removeAttribute('aria-invalid');"):
            self.assertIn(marker, dev)


    def test_dev_api_error_fallback_explains_permission(self):
        # dev画面でdetailが無い403/404/409や通信断を生表示にせず、
        # 権限・状態の確認先を示す（タスクBP）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("function httpErrorText(status){",
                       "status===403?'この操作を行う権限がありません。",
                       "status===404?'対象が見つかりませんでした。",
                       "status===409?'ほかの操作と競合しました。",
                       "if(r.ok)throw Error('サーバー応答を"
                       "読み取れませんでした。",
                       "detailText(data.detail)||data.error||"
                       "httpErrorText(r.status)",
                       "'サーバーに接続できませんでした。接続を確認して"
                       "もう一度お試しください。'"):
            self.assertIn(marker, dev)
        self.assertNotIn("throw Error('HTTP '+r.status)", dev)

    def test_dev_paging_rejects_broken_responses(self):
        # イベント・差分のページング応答が壊れていると、生の英語
        # エラー、同じページの繰り返し取り込み、"undefined" を
        # 差分として保存、取得が終わらない、のいずれかになるため
        # 検証して日本語で止める（タスクBR）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("!Array.isArray(p.events)||"
                       "p.events.some(e=>!e||typeof e!=='object')",
                       "p.has_more&&nextAfter<=cursor",
                       "イベント履歴の応答を読み取れませんでした",
                       "typeof p.text!=='string'",
                       "Number.isFinite(p.next_offset)&&p.next_offset>off",
                       "差分の応答を読み取れませんでした"):
            self.assertIn(marker, dev)

    def test_dev_job_list_and_detail_reject_broken_responses(self):
        # ジョブ一覧・詳細の応答が壊れていると、生の英語エラーや
        # 読み込み中のまま残る表示になり、jobsLoaded だけ立って
        # 前回分と誤案内するため、描画前に検証する（タスクBS）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("!Array.isArray(rows)||rows.some(r=>!r||"
                       "typeof r!=='object'||typeof r.id!=='string'||",
                       "ジョブ一覧の応答を読み取れませんでした",
                       "function validJobDetail(r){",
                       "if(!validJobDetail(r))throw Error(",
                       "ジョブ詳細の応答を読み取れませんでした"):
            self.assertIn(marker, dev)
        self.assertEqual(
            dev.count("ジョブ詳細の応答を読み取れませんでした"), 2)
        # 一覧検証は jobsLoaded を立てる前に置く。
        self.assertLess(
            dev.index("ジョブ一覧の応答を読み取れませんでした"),
            dev.index("jobsLoaded=true;detectJobTransitions(rows);"))

    def test_dev_workflows_and_git_reject_broken_responses(self):
        # 開発計画一覧・詳細とGit状態の応答が壊れていると、生の
        # 英語エラーや undefined 表示になり、取得済みの印だけ
        # 立って前回分と誤案内した。描画・状態書き換え前に
        # 検証する（タスクBT）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("!Array.isArray(rows)||rows.some(r=>!r||"
                       "typeof r!=='object'||typeof r.id!=='string'||"
                       "typeof r.title!=='string'",
                       "開発計画一覧の応答を読み取れませんでした",
                       "!Array.isArray(w.steps)||"
                       "w.steps.some(s=>!s||typeof s!=='object')",
                       "開発計画詳細の応答を読み取れませんでした",
                       "Array.isArray(state?.attempts)?state.attempts:[]",
                       "!Array.isArray(g.changed)||"
                       "g.changed.some(c=>!c||"
                       "typeof c.status!=='string'||"
                       "typeof c.path!=='string')",
                       "!Array.isArray(g.commits)",
                       "Git状態の応答を読み取れませんでした"):
            self.assertIn(marker, dev)
        self.assertLess(
            dev.index("開発計画一覧の応答を読み取れませんでした"),
            dev.index("workflowsLoaded=true;"))
        self.assertLess(
            dev.index("Git状態の応答を読み取れませんでした"),
            dev.index("gitStatusLoaded=true;"))

    def test_dev_health_and_git_diff_reject_broken(self):
        # 稼働状況の応答が壊れていると undefined 表示や生の英語
        # エラーになり、Git差分の text が無い応答は「差分なし」
        # と誤表示してコミット判断を誤らせかねなかった。表示を
        # 書き換える前に検証する（タスクBU）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("typeof h.version!=='string'",
                       "!Number.isFinite(h.active_jobs)",
                       "!Number.isFinite(h.active_workflows)",
                       "typeof h.development_enabled!=='boolean'",
                       "稼働状況の応答を読み取れませんでした",
                       "typeof d.text!=='string'",
                       "Git差分の応答を読み取れませんでした"):
            self.assertIn(marker, dev)
        self.assertLess(
            dev.index("稼働状況の応答を読み取れませんでした"),
            dev.index("text('healthText','接続済み / '+h.version);"))
        self.assertLess(
            dev.index("Git差分の応答を読み取れませんでした"),
            dev.index("gitDiffLoadedLabel=label;"))


    def test_dev_submit_reject_broken_id(self):
        # ジョブ・開発計画の投入応答のIDが壊れていると catch 側で
        # 落ち、投入済みか分からないまま再投入・再登録を招いた。
        # IDを検証し、投入だけ完了している可能性を示す（タスクBV）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("submittedMaybe=true;",
                       "if(!r||r.id==null||r.id==='')",
                       "ジョブ投入の応答を読み取れませんでした",
                       "ジョブだけ投入されている可能性があります",
                       "再投入する前に「更新」で一覧を確認してください",
                       "if(!w||w.id==null||w.id==='')",
                       "開発計画登録の応答を読み取れませんでした",
                       "開発計画だけ登録されている可能性があります",
                       "再登録する前に「一覧更新」で確認してください"):
            self.assertIn(marker, dev)
        self.assertNotIn("submitted.id.slice", dev)
        self.assertNotIn("submitted=r;", dev)
        self.assertNotIn("submitted=w;", dev)
        self.assertLess(dev.index("ジョブ投入の応答を"
                                  "読み取れませんでした"),
                        dev.index("await selectJob(submitted)"))
        self.assertLess(dev.index("開発計画登録の応答を"
                                  "読み取れませんでした"),
                        dev.index("selectedWorkflow=submitted;"))

    def test_dev_promote_and_revert_reject_broken(self):
        # 正式反映の応答が壊れていると例外で表示が出ず再反映を
        # 招き、revert の summary が無いと再読み込み失敗と
        # 誤表示した。完了の可能性を示して検証する（タスクBW）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("!Array.isArray(r.changed)",
                       "正式反映の応答を読み取れませんでした",
                       "反映だけ完了している可能性があります",
                       "typeof r.summary!=='string'",
                       "取り消し（revert）は完了しましたが、"
                       "応答を読み取れませんでした",
                       "押し直さないでください"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("正式反映の応答を"
                                  "読み取れませんでした"),
                        dev.index("promoted=true;"))
        self.assertLess(dev.index("typeof r.summary!=='string'"),
                        dev.index("r.summary.split"))

    def test_dev_diagnostic_reject_broken(self):
        # GPU/IDE診断の応答が壊れていると "null" 等を結果として
        # 表示してしまった。表示前に検証する（タスクBX）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("if(!result||typeof result!=='object')",
                       "label+'の応答を読み取れませんでした'"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("label+'の応答を読み取れませんでした'"),
                        dev.index("text('diagnostic',pretty(result))"))


    def test_dev_account_me_reject_broken(self):
        # 主体情報の応答が壊れていると username 等が
        # [object Object] や undefined で表示された。表示前に
        # 検証し、既存の取得失敗案内へ回す（タスクBZ）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("const validAccountMe=me=>",
                       "typeof me.kind==='string'",
                       "typeof me.role==='string'",
                       "if(!validAccountMe(me))throw Error("
                       "'アカウント情報の応答を"
                       "読み取れませんでした')"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("アカウント情報の応答を"
                                  "読み取れませんでした"),
                        dev.index("setAccountBadge(me)}"))


    def test_dev_job_rows_and_detail_reject_broken_fields(self):
        # 一覧行や詳細の入れ子が壊れていると slice 例外や描画途中
        # の生英語エラーになり、detail だけ壊れた値へ置き換わった
        # ため、描画前に検証する（タスクCA）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("typeof r.goal!=='string'",
                       "typeof r.category_label!=='string'",
                       "typeof r.disposable!=='boolean'",
                       "Number.isFinite(r.updated)",
                       "const optText=v=>",
                       "r.steps.every(s=>",
                       "r.promotion.changed.every(x=>"
                       "typeof x==='string')"):
            self.assertIn(marker, dev)
        self.assertEqual(dev.count("if(!validJobDetail(r))"), 2)
        self.assertLess(dev.index("function validJobDetail(r){"),
                        dev.index("function renderDetail(r){"))

    def test_dev_commit_and_api_reject_broken_success(self):
        # Gitコミットは revert と違い応答未検証で「コミット完了」
        # と表示しメッセージも消していた。成功応答のJSONが
        # 壊れている場合は「通信エラー（HTTP 200）」になっていた
        # ため、どちらも読み取れない応答として示す（タスクCB）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("r.committed!==true",
                       "typeof r.summary!=='string'",
                       "コミットは完了しましたが、"
                       "応答を読み取れませんでした",
                       "再コミットは不要です",
                       "if(r.ok)throw Error('サーバー応答を"
                       "読み取れませんでした。"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("r.committed!==true"),
                        dev.index("text('gitNote','コミット完了:"))
        self.assertNotIn("throw Error(httpErrorText(r.status))})", dev)

    def test_dev_git_commit_rejects_duplicate_and_absolute_paths(self):
        # コミット対象の重複・絶対パス・.. は確認ダイアログを
        # 通ってサーバーの汎用エラーになっていたため、確認前に
        # 対象欄へ aria-invalid とフォーカスを付けて止める
        # （タスクCC）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        for marker in ("const duplicatePath=paths.find(",
                       "const invalidPath=paths.find(",
                       "が重複しています。1件だけにしてください",
                       "リポジトリ内の相対パス（/区切り、..なし）"
                       "で入力してください",
                       "$('gitPaths').setAttribute('aria-invalid',"
                       "'true')"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("const duplicatePath="),
                        dev.index("if(!confirm(paths.length+"
                                  "'件をコミットしますか？"))

    def test_dev_reduced_motion_and_field_descriptions(self):
        # dev画面だけ動きを減らす設定への配慮が無く、Gitコミット
        # 欄と結果欄、ログイン欄とヒントが関連付いていなかった。
        # ワークスペース名・パス・SHA等の識別子欄では自動大文字化
        # 等が入力を書き換えかねなかった（タスクCD）。
        dev = "".join((ROOT / "static" / f).read_text(encoding="utf-8") for f in ("dev.html", "dev.css"))
        ui = (ROOT / "static" / "index-ui.js").read_text(encoding="utf-8")
        self.assertIn("@media(prefers-reduced-motion:reduce)", dev)
        for field in ("gitPaths", "gitMessage"):
            self.assertRegex(
                dev, rf'id="{field}"[^>]*aria-describedby="gitNote"')
        for field in ("workspace", "remoteBaseSha", "workflowJson"):
            self.assertRegex(
                dev, rf'id="{field}"[^>]*autocapitalize="off"')
        for marker in ("userHint.id='loginUserHint'",
                       "keyHint.id='loginKeyHint'",
                       "userInput.setAttribute('aria-describedby',"
                       "'loginUserHint')",
                       "input.setAttribute('aria-describedby',"
                       "'loginKeyHint')",
                       "userInput.autocapitalize='off'",
                       "name.autocapitalize='off'"):
            self.assertIn(marker, ui)

    def test_login_hint_and_status_role_and_heading_order(self):
        # ログイン欄の aria-describedby をパスワード欄の宣言前に
        # 付けていたため、宣言前参照（TDZ）で例外になりログイン
        # モーダル自体が開かなかった（タスクCE）。宣言後に付ける。
        ui = (ROOT / "static" / "index-ui.js").read_text(encoding="utf-8")
        self.assertLess(
            ui.index("const [passLabel,passInput]="),
            ui.index("passInput.setAttribute('aria-describedby',"
                     "'loginUserHint')"))
        # 接続確認の成功時に role=status を消したまま戻しておらず、
        # 以後の状態変化が読み上げられなかった。再試行欄から
        # フォーカスが落ちないよう入力欄へ移す（タスクCE）。
        history = (ROOT / "static"
                   / "index-history.js").read_text(encoding="utf-8")
        self.assertIn("$('status').setAttribute('role','status')", history)
        self.assertNotIn("$('status').removeAttribute('role')", history)
        self.assertIn("const statusHadFocus="
                      "document.activeElement===$('status')", history)
        self.assertIn("if(statusHadFocus)$('input').focus("
                      "{preventScroll:true})", history)
        # チャット画面だけ h1 が無く、モーダル見出しが h3 で
        # 見出し階層が飛んでいた（タスクCE）。
        self.assertIn("<h1>Local AI Studio ", self.html)
        self.assertIn('<h2 id="modalTitle"></h2>', self.html)
        self.assertNotIn("<h2>Local AI Studio ", self.html)
        self.assertNotIn('<h3 id="modalTitle">', self.html)
        self.assertIn("aside h1{font-size:16px;margin:0}", self.css)
        self.assertIn("dialog h2{font-size:1.17em}", self.css)
        self.assertNotIn("aside h2{", self.css)

    def test_skip_links_and_dev_forced_colors(self):
        # 各画面ともサイドバー／ヘッダーの操作をすべてたどらないと
        # 本文へ届かなかったため、フォーカス時だけ表示される
        # スキップリンクを先頭へ付けた（タスクCF）。
        dev = "".join((ROOT / "static" / f).read_text(encoding="utf-8") for f in ("dev.html", "dev.css"))
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        remote_js = (ROOT / "static" / "remote.js").read_text(
            encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for page in (self.html, dev, remote):
            self.assertIn('<a class="skipLink" href="#mainContent">'
                          '本文へスキップ</a>', page)
            self.assertIn('id="mainContent" tabindex="-1"', page)
            # スキップリンクは本文より前に置く。
            self.assertLess(page.index('class="skipLink"'),
                            page.index('id="mainContent"'))
        for css in (self.css, dev, remote_css):
            self.assertIn(".skipLink{position:absolute", css)
            self.assertIn(".skipLink:focus-visible{top:8px}", css)
        # remote画面ではハッシュ遷移にすると表示中パネルが概要へ
        # 戻るため、ハッシュを変えずフォーカスだけ移す。
        self.assertIn('document.querySelector(".skipLink")'
                      '?.addEventListener("click"', remote_js)
        self.assertIn('$("mainContent")?.focus()', remote_js)
        # dev画面だけ強制カラーモードへの配慮が無く、リンク・
        # summary・tabindex要素のフォーカス表示も欠けていた。
        self.assertIn("@media(forced-colors:active)", dev)
        self.assertIn("border:1px solid CanvasText", dev)
        self.assertIn(".job.selected,.tabs button[aria-selected=true]"
                      "{outline:2px solid Highlight}", dev)
        self.assertIn("a:focus-visible,button:focus-visible", dev)
        self.assertIn("summary:focus-visible,[tabindex]:focus-visible",
                      dev)

    def test_dev_remote_mobile_targets_and_input_hints(self):
        # dev・remote画面だけモバイルのタップ領域・入力欄16px
        # （iOS自動ズーム回避）が無かった（タスクCG）。
        dev = "".join((ROOT / "static" / f).read_text(encoding="utf-8") for f in ("dev.html", "dev.css"))
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        self.assertIn("@media screen and (max-width:700px){", dev)
        self.assertIn("button,select{min-height:44px}", dev)
        self.assertIn("input,select,textarea{font-size:16px}", dev)
        self.assertIn("@media screen and (max-width:760px){", remote_css)
        self.assertIn("button,select,td button{min-height:44px}",
                      remote_css)
        self.assertIn("input:not([type=checkbox]),select,textarea"
                      "{font-size:16px}", remote_css)
        # 数値欄はモバイルで数字キーボード、検索欄は検索キー表示。
        for page, ids in ((remote, ("set-ssh-port", "set-ssh-retention",
                                    "set-agent-lease", "github-pr-number",
                                    "set-audit-retention",
                                    "set-worktree-retention")),
                          (dev, ("remoteTimeout",))):
            for fid in ids:
                self.assertIn(f'id="{fid}" type="number" '
                              'inputmode="numeric"', page)
        self.assertIn('id="chatSearch" type="search"', self.html)
        self.assertIn('enterkeyhint="search"', self.html)
        self.assertIn('<input id="search" type="search" '
                      'enterkeyhint="search"', dev)
        for fid in ("audit-q", "audit-status", "audit-operation"):
            line = [ln for ln in remote.splitlines() if f'id="{fid}"' in ln]
            self.assertEqual(len(line), 1)
            self.assertIn('enterkeyhint="search"', line[0])

    def test_scrollable_regions_are_keyboard_focusable(self):
        # フォーカスできる要素を含まないスクロール領域は、キーボード
        # だけでは送れない。領域自体へ tabindex と名前を付ける（CH）。
        self.assertIn('<div id="scroll" tabindex="0" role="region" '
                      'aria-label="会話履歴（スクロール可能）">', self.html)
        render = (ROOT / "static" / "index-render.js").read_text(
            encoding="utf-8")
        self.assertIn("table.tabIndex=0", render)
        self.assertIn("pre.tabIndex=0", render)
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertIn('<div class="events" tabindex="0" role="region"',
                      dev)
        self.assertEqual(dev.count('class="scrolltable" tabindex="0"'), 2)
        for pid in ("diffText", "verification", "gitStatus"):
            self.assertIn(f'<pre id="{pid}" tabindex="0" aria-label=',
                          dev)
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        self.assertEqual(remote.count('class="table-scroll" tabindex="0"'),
                         7)
        self.assertIn('aria-label="監査ログ一覧（横スクロール可能）"',
                      remote)
        self.assertIn('<pre id="ssh-result" class="result" tabindex="0"',
                      remote)

    def test_noscript_guidance_on_all_screens(self):
        # JavaScript 無効時は操作ボタンだけ並んで無反応に見えるため、
        # 理由と有効化・再読み込みの手順を各画面の先頭で示す（CI）。
        pages = [self.html]
        for name in ("dev.html", "remote.html"):
            pages.append((ROOT / "static" / name).read_text(
                encoding="utf-8"))
        for page in pages:
            self.assertIn('<noscript><p class="noScript" role="alert">'
                          'JavaScriptが無効なため、この画面は操作'
                          'できません。', page)
            self.assertIn('JavaScriptを有効にしてから再読み込みして'
                          'ください。</p></noscript>', page)
            # スキップリンクの直後（本文より前）に置く。
            self.assertLess(page.index('class="skipLink"'),
                            page.index('<noscript>'))
        # 案内文の見た目は各画面のスタイルで確保する。
        for name in ("index.css", "remote.css", "dev.css"):
            css = (ROOT / "static" / name).read_text(encoding="utf-8")
            self.assertIn(".noScript{margin:16px;", css)

    def test_safe_area_insets_on_all_screens(self):
        # ノッチ・ホームインジケータのある端末で操作部品が画面端の
        # 死角へ入らないよう、各画面とも viewport-fit=cover で広げた
        # うえでセーフエリア内へ寄せる（タスクCJ）。
        self.assertIn('initial-scale=1,viewport-fit=cover', self.html)
        self.assertIn('env(safe-area-inset-top)', self.css)
        self.assertIn('env(safe-area-inset-bottom)', self.css)
        self.assertIn('@media(max-width:700px){aside{padding:'
                      'calc(16px + env(safe-area-inset-top))', self.css)
        dev = "".join((ROOT / "static" / f).read_text(encoding="utf-8") for f in ("dev.html", "dev.css"))
        self.assertIn('initial-scale=1,viewport-fit=cover', dev)
        self.assertIn('.layout{padding-left:calc(16px + '
                      'env(safe-area-inset-left))', dev)
        remote_html = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        self.assertIn('initial-scale=1, viewport-fit=cover', remote_html)
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        self.assertIn('.remote-sidebar{padding-top:calc(22px + '
                      'env(safe-area-inset-top))', remote_css)
        self.assertIn('.content{padding:14px calc(12px + '
                      'env(safe-area-inset-right))', remote_css)
        # 印刷規則を後置きの画面用規則で上書きしない。
        for css in (self.css, dev, remote_css):
            self.assertIn('@media screen{', css)

    def test_enter_key_hints_match_the_action(self):
        # メッセージ欄は Enter で送信するため、モバイルキーボードの
        # 確定キーも「送信」表示にする。ログイン・パスワード変更・
        # ユーザー登録は次の欄／確定を区別し、検索欄では過去の検索語
        # を候補として出さない（タスクCJ）。
        self.assertIn('enterkeyhint="send" required', self.html)
        self.assertNotIn('enterkeyhint="enter"', self.html)
        self.assertIn('enterkeyhint="search" autocomplete="off">',
                      self.html)
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertIn('enterkeyhint="search" autocomplete="off" '
                      'placeholder=', dev)
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        for fid in ("audit-q", "audit-status", "audit-operation"):
            self.assertIn(f'id="{fid}" autocomplete="off" placeholder=',
                          remote)
        ui = (ROOT / "static" / "index-ui.js").read_text(encoding="utf-8")
        self.assertIn("input.enterKeyHint='go'", ui)
        self.assertIn("userInput.enterKeyHint='next'", ui)
        self.assertIn("passInput.enterKeyHint='go'", ui)
        self.assertIn("[again,'new-password','go']", ui)
        # 管理者が他人のアカウントを作る欄へ自分のユーザー名を
        # 自動入力させない。
        self.assertIn("name.autocomplete='off';name.enterKeyHint='next'",
                      ui)
        self.assertIn("password.enterKeyHint='go'", ui)

    def test_sidebar_landmarks_and_tabular_numbers(self):
        # dev・remote 画面のサイドバー（complementary）だけ名前が無く、
        # ランドマーク一覧で区別できなかったため、チャット画面と
        # そろえて名前を付ける。更新される数字は等幅にして桁の揺れを
        # 止める（タスクCJ）。
        dev = "".join((ROOT / "static" / f).read_text(encoding="utf-8") for f in ("dev.html", "dev.css"))
        self.assertIn('<aside class="sidebar" '
                      'aria-label="開発履歴とジョブ検索">', dev)
        self.assertIn('table,.badge,.metric{'
                      'font-variant-numeric:tabular-nums}', dev)
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        self.assertIn('<aside class="remote-sidebar" '
                      'aria-label="外部プロジェクト開発">', remote)
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        self.assertIn('table,.result,.badge,.account-badge{'
                      'font-variant-numeric:tabular-nums}', remote_css)
        self.assertIn('#status,#sessionExpiry,.meta,.rendered table{'
                      'font-variant-numeric:tabular-nums}', self.css)
        # チャット画面のチェックボックスだけアクセント色が無かった。
        self.assertIn('input[type=checkbox]{accent-color:var(--accent)}',
                      self.css)

    def test_unsaved_input_warns_before_leaving(self):
        # 未送信の下書き（チャット）・入力中のジョブ指示／開発計画JSON／
        # コミットメッセージ（dev）は画面内にしか無いため、再読み込みや
        # タブを閉じる操作で黙って消えないよう離脱前に確認する。
        # remote画面の設定未保存警告とそろえる（タスクCK）。
        handlers = (ROOT / "static" / "index-handlers.js").read_text(
            encoding="utf-8")
        self.assertIn("addEventListener('beforeunload',e=>{"
                      "if(drafts.size||$('input').value)", handlers)
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertIn("addEventListener('beforeunload',e=>{"
                      "if(jobFormDirty()||"
                      "$('workflowJson').value.trim()||"
                      "$('gitMessage').value.trim())", dev)
        # コミット対象パスは状態取得で自動入力されるため、未入力でも
        # 警告が出続けないよう対象に含めない。
        unload = dev.split("addEventListener('beforeunload'", 1)[1]
        self.assertNotIn("gitPaths", unload.split("\n", 1)[0])
        remote = (ROOT / "static" / "remote-settings.js").read_text(
            encoding="utf-8")
        self.assertIn('window.addEventListener("beforeunload"', remote)

    def test_placeholder_selection_and_caret_are_readable(self):
        # プレースホルダはブラウザ既定の薄い色に任せず、補助文字色
        # （入力欄の地に対してWCAG AA以上）で全画面そろえる。
        # 選択範囲・入力カーソルもアクセント色へそろえる（タスクCK）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("::placeholder{color:var(--muted);opacity:1}",
                          css)
            self.assertIn("::selection{background:var(--accent);"
                          "color:var(--bg)}", css)
            self.assertIn("input,textarea{caret-color:var(--accent)}",
                          css)
        # 補助文字色と入力欄の地、選択範囲の文字と地のコントラスト。
        for fg, bg in (("#a5a8ad", "#303236"), ("#a8a8a8", "#2b2b2b"),
                       ("#b0b3b8", "#303236"), ("#4b5563", "#ffffff"),
                       ("#212224", "#9bbaf1"), ("#181818", "#86b8e8"),
                       ("#ffffff", "#1d4ed8"), ("#eef0f3", "#1d4ed8")):
            self.assertGreaterEqual(_contrast(fg, bg), 4.5, (fg, bg))

    def test_scroll_layout_does_not_shift_or_chain(self):
        # 横向き時の文字の自動拡大を止め、スクロールバーの出没で
        # 本文幅が揺れないよう溝を確保し、内側スクロールの勢いが
        # 外側（ページの再読み込み等）へ伝わらないようにする
        # （タスクCK）。印刷規則は上書きしない。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("html{-webkit-text-size-adjust:100%;"
                          "text-size-adjust:100%}", css)
        self.assertIn("#scroll,aside,#sidebar #list{"
                      "scrollbar-gutter:stable;"
                      "overscroll-behavior:contain}", self.css)
        self.assertIn(".rendered pre,.rendered table{"
                      "overscroll-behavior-x:contain}", self.css)
        self.assertIn("html,.jobs,.events,.scrolltable,pre{"
                      "scrollbar-gutter:stable}", dev)
        self.assertIn(".jobs,.events,.scrolltable,pre{"
                      "overscroll-behavior:contain}", dev)
        self.assertIn("html,.remote-sidebar,.result{"
                      "scrollbar-gutter:stable}", remote_css)
        self.assertIn(".table-scroll{overscroll-behavior-x:contain}",
                      remote_css)

    def test_autofill_matches_field_colors(self):
        # ブラウザの自動入力は明るい地色を上書きするため、ダーク配色
        # では入力欄だけ浮き、文字色も地と合わなかった。全画面で
        # 入力欄の地色・文字色へそろえ、ライト配色では白地へ替える
        # （タスクCL）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:#eee;"
                      "box-shadow:0 0 0 1000px #303236 inset", self.css)
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:#1a1c1e;"
                      "box-shadow:0 0 0 1000px #ffffff inset", self.css)
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:var(--text);"
                      "box-shadow:0 0 0 1000px #2b2b2b inset", dev)
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:var(--text);"
                      "box-shadow:0 0 0 1000px #303236 inset", remote_css)
        for css in (dev, remote_css):
            self.assertIn("input:-webkit-autofill{"
                          "box-shadow:0 0 0 1000px #ffffff inset", css)
        # 自動入力後の文字と地のコントラスト（両テーマ）。
        for fg, bg in (("#eeeeee", "#303236"), ("#1a1c1e", "#ffffff"),
                       ("#e4e4e4", "#2b2b2b")):
            self.assertGreaterEqual(_contrast(fg, bg), 4.5, (fg, bg))

    def test_press_feedback_and_touch_action(self):
        # 押下時の反応が無く、タップ時の既定ハイライトとダブルタップ
        # 拡大の待ちも残っていた。チャット画面だけダーク配色の
        # ホバーも無く、remote画面の主要ボタンのホバー色は汎用
        # ボタンの規則に詳細度で負けて効いていなかった（タスクCL）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev):
            self.assertIn("button,select,summary{"
                          "touch-action:manipulation;"
                          "-webkit-tap-highlight-color:transparent}", css)
        self.assertIn("button,select,summary,.remote-sidebar nav a{"
                      "touch-action:manipulation;"
                      "-webkit-tap-highlight-color:transparent}",
                      remote_css)
        for css in (self.css, dev, remote_css):
            self.assertIn("button:active:not(:disabled){"
                          "filter:brightness(1.18)}", css)
            self.assertIn("button:active:not(:disabled){"
                          "filter:brightness(.94)}", css)
        # 送信ボタンと選択中チャットは地色が異なるため、汎用ホバーで
        # 上書きしない。ライト配色ではホバー色を明るい地へ替える。
        self.assertIn("button:hover:not(:disabled):not(.send){"
                      "background:#3a3d42}", self.css)
        self.assertIn("button:hover:not(:disabled):not(.send){"
                      "background:#e2e6eb}", self.css)
        self.assertIn(".send:hover:not(:disabled){"
                      "background:#ffffff}", self.css)
        self.assertIn("button.active:hover:not(:disabled){"
                      "background:#444850}", self.css)
        # 主要ボタンのホバーは詳細度を上げて汎用規則に勝たせる。
        self.assertIn("button.primary:hover:not(:disabled){"
                      "background:#c3d5f6}", remote_css)
        self.assertIn("button.primary:hover:not(:disabled){"
                      "background:#1e40af}", remote_css)

    def test_viewport_keyboard_and_color_scheme_meta(self):
        # ソフトウェアキーボード表示時にレイアウトが縮まないと、
        # 入力欄や送信ボタンがキーボードの下へ隠れる。対応ブラウザ
        # では interactive-widget=resizes-content で縮める。CSS読み込み
        # 前の地色・部品色も、color-scheme メタで両テーマ対応を
        # 先に伝える（タスクCL）。
        dev = (ROOT / "static" / "dev.html").read_text(encoding="utf-8")
        remote_html = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        for html in (self.html, dev):
            self.assertIn("viewport-fit=cover,"
                          "interactive-widget=resizes-content", html)
        self.assertIn("viewport-fit=cover, "
                      "interactive-widget=resizes-content", remote_html)
        for html in (self.html, dev, remote_html):
            self.assertIn('<meta name="color-scheme" '
                          'content="dark light">', html)

    def test_scrollbar_color_matches_theme(self):
        # スクロールバーはOS既定の明るい色のままだとダーク配色で
        # 浮くため、補助文字色へそろえる。強制カラーモードでは
        # システム色へ戻す（タスクCM）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("*{scrollbar-color:var(--muted) transparent}",
                          css)
            self.assertIn("@media(forced-colors:active)"
                          "{*{scrollbar-color:auto}}", css)

    def test_heading_and_body_text_wrap(self):
        # 見出しの行の長さが大きく偏ったり、本文の最後の行に
        # 短い断片だけ残ったりしていたため、対応ブラウザでは
        # 見出しを balance、本文・リストを pretty で折り返す
        # （タスクCM）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("h1,h2,h3,h4,h5,h6{text-wrap:balance}", css)
            self.assertIn("p,li{text-wrap:pretty}", css)

    def test_input_focus_border_shows_current_field(self):
        # キーボード時のフォーカス輪郭はあるが、マウスで選んだ
        # 入力欄は枠色が変わらず現在位置が分かりにくかったため、
        # フォーカス中の欄の枠をアクセント色にする（タスクCM）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        self.assertIn("dialog input:not([type=checkbox]):focus,"
                      "dialog select:focus,dialog textarea:focus,"
                      "#chatSearch:focus{border-color:var(--accent)}",
                      self.css)
        for css in (dev, remote_css):
            self.assertIn("input:focus,select:focus,textarea:focus"
                          "{border-color:var(--accent)}", css)

    def test_media_fits_content_width(self):
        # 画像・動画に寸法指定が無いと本文幅を超えてはみ出し、
        # 横スクロールやレイアウト崩れを招くため、本文幅へ収めて
        # 縦横比を保つ（タスクCN）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("img,video{max-width:100%;height:auto}", css)

    def test_tab_size_matches_code_indent(self):
        # タブを含むコード・ログ・入力欄は既定のタブ幅8で
        # 字下げが過大になるため4へそろえる。remote画面の
        # 結果欄も対象にする（タスクCN）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev):
            self.assertIn("pre,textarea{tab-size:4}", css)
        self.assertIn("pre,textarea,.result{tab-size:4}", remote_css)

    def test_anchor_target_keeps_top_space(self):
        # アンカーやスキップリンクの移動先が画面上端へ張り付くと
        # 見出しが読みにくく、remote画面では上部に張り付く
        # 結果・未保存表示の下へ隠れるため、上に余白を残して
        # 止める（タスクCN）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        self.assertIn("html,#scroll{scroll-padding-top:"
                      "calc(16px + env(safe-area-inset-top))}", self.css)
        self.assertIn("html{scroll-padding-top:"
                      "calc(16px + env(safe-area-inset-top))}", dev)
        self.assertIn("html{scroll-padding-top:"
                      "calc(72px + env(safe-area-inset-top))}",
                      remote_css)

    def test_controls_do_not_select_text_on_click(self):
        # ボタン・summary・ナビは連打やドラッグで文字が選択されて
        # 反転し操作の邪魔になるため選択を止める。内容を持つ
        # チャット／ジョブ一覧のボタンはコピーできるよう戻す
        # （タスクCO）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev):
            self.assertIn("button,summary{-webkit-user-select:none;"
                          "user-select:none}", css)
        self.assertIn("button,summary,.remote-sidebar nav a{"
                      "-webkit-user-select:none;user-select:none}",
                      remote_css)
        self.assertIn(".chatitem button{-webkit-user-select:text;"
                      "user-select:text}", self.css)
        self.assertIn(".job{-webkit-user-select:text;user-select:text}",
                      dev)

    def test_code_glyphs_stay_distinct(self):
        # コード・ログは合字で記号が1文字に見えたり 0 と O を
        # 見分けにくかったりするため、合字を止めて斜線付きゼロと
        # 等幅数字にする。remote画面の結果欄も対象（タスクCO）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        glyphs = ("{font-variant-ligatures:none;"
                  "font-variant-numeric:tabular-nums slashed-zero}")
        for css in (self.css, dev):
            self.assertIn("pre,code" + glyphs, css)
        self.assertIn("pre,code,.result" + glyphs, remote_css)

    def test_user_invalid_field_border(self):
        # 入力欄は操作後に値が規則へ合わない場合でも送信するまで
        # 見た目が変わらなかったため、枠をエラー色にする。
        # 未操作の欄には出さない :user-invalid を使い、ライト
        # 配色では明るい地に合う濃さへ替える（タスクCO）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        selector = ("input:user-invalid,select:user-invalid,"
                    "textarea:user-invalid")
        self.assertIn(selector + "{border-color:#ffb4a9}", self.css)
        self.assertIn(selector + "{border-color:#b91c1c}", self.css)
        for css in (dev, remote_css):
            self.assertIn(selector + "{border-color:var(--bad)}", css)

    def test_japanese_line_break_is_strict(self):
        # 日本語の本文・見出しは小書き仮名や長音符が行頭へ来ると
        # 読みにくいため、禁則処理を厳しくする（タスクCP）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("h1,h2,h3,h4,h5,h6,p,li{line-break:strict}",
                          css)

    def test_link_underline_clears_text(self):
        # リンクの下線は文字の下部へ重なって読みにくいため、
        # 少し離して太さをそろえる（タスクCP）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("a{text-underline-offset:.18em;"
                          "text-decoration-thickness:.08em}", css)

    def test_textarea_resizes_vertically_only(self):
        # 複数行入力欄は横へ広げるとレイアウトが崩れるため、
        # 縦方向だけへそろえる。remote画面では一部の欄だけ
        # 指定されていた（タスクCP）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("textarea{resize:vertical}", css)

    def test_table_rows_are_striped_and_highlighted(self):
        # 表は行の区切りが罫線だけだと横に長い表で目がずれやすい
        # ため、偶数行に薄い地色を付け、指している行を少し濃く
        # する（タスクCQ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("tbody tr:nth-child(even)"
                          "{background:rgba(127,127,127,.08)}", css)
            self.assertIn("tbody tr:hover"
                          "{background:rgba(127,127,127,.16)}", css)

    def test_choice_controls_use_accent_color_and_pointer(self):
        # チェックボックス等の選択系部品は dev画面の広い画面や
        # remote画面の進捗バーで既定色のままだったため、ラジオ・
        # 範囲・進捗も含めアクセント色へそろえ、押せる範囲では
        # カーソルでも示す（タスクCQ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=checkbox],input[type=radio],"
                          "input[type=range],progress"
                          "{accent-color:var(--accent)}", css)
            self.assertIn("input[type=checkbox]:not(:disabled),"
                          "input[type=radio]:not(:disabled),"
                          "label:has(>input[type=checkbox]"
                          ":not(:disabled)),"
                          "label:has(>input[type=radio]"
                          ":not(:disabled)){cursor:pointer}", css)

    def test_figures_and_embeds_stay_within_text_width(self):
        # 図はブラウザ既定の左右余白で本文幅を超え、埋め込み・
        # 音声・描画領域も寸法指定が無いとはみ出し、画像等は
        # ベースライン分だけ下に隙間が空くため、余白と最大幅・
        # 枠・縦位置をそろえる（タスクCQ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("figure{margin:1em 0}", css)
            self.assertIn("figcaption{color:var(--muted);"
                          "font-size:.92em;margin-top:.4em}", css)
            self.assertIn("img,video,canvas,svg,iframe,audio"
                          "{vertical-align:middle}", css)
            self.assertIn("canvas,iframe,audio{max-width:100%}", css)
            self.assertIn("iframe{border:0}", css)

    def test_disabled_controls_show_not_allowed_cursor(self):
        # 無効な操作部品は薄さだけで示していたため、押せない
        # ことをカーソルでも示し、無効な入力欄を含むラベルも
        # 補助文字色へ落とす（タスクCR）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("button:disabled,input:disabled,"
                          "select:disabled,textarea:disabled"
                          "{cursor:not-allowed}", css)
            self.assertIn("label:has(>input:disabled)"
                          "{color:var(--muted);cursor:not-allowed}",
                          css)

    def test_list_and_disclosure_markers_are_toned(self):
        # リストの行頭記号と折りたたみの三角は本文と同じ濃さで
        # 目立っていたため、記号は補助文字色、開閉の三角は
        # アクセント色へそろえる（タスクCR）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("li::marker{color:var(--muted)}", css)
            self.assertIn("summary::marker{color:var(--accent)}", css)

    def test_inline_semantics_match_screen_theme(self):
        # キー表示・強調・上付き下付きはブラウザ既定のままだと
        # 地色が浮いたり行の高さが崩れたりするため、画面の
        # 配色と行間へそろえる（タスクCR）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("kbd{font-family:Consolas,monospace;"
                          "font-size:.92em;"
                          "background:rgba(127,127,127,.2);"
                          "border:1px solid var(--border);"
                          "border-bottom-width:2px;"
                          "border-radius:5px;padding:.05em .35em}",
                          css)
            self.assertIn("mark{background:rgba(245,197,66,.35);"
                          "color:inherit;padding:0 .15em;"
                          "border-radius:3px}", css)
            self.assertIn("sub,sup{font-size:.75em;line-height:0;"
                          "position:relative;"
                          "vertical-align:baseline}", css)
            self.assertIn("sup{top:-.5em}", css)
            self.assertIn("sub{bottom:-.25em}", css)

    def test_list_indent_fits_text_width(self):
        # リストはブラウザ既定の字下げ（40px）が広く、狭い画面や
        # 入れ子では本文幅を圧迫していたため、字下げと入れ子の
        # 上下余白をそろえる（タスクCS）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("ul,ol{padding-inline-start:1.5em}", css)
            self.assertIn("li>ul,li>ol{margin:.25em 0}", css)

    def test_quote_abbreviation_and_italic_match_japanese(self):
        # 引用は既定の欧文引用符のままで、略語は説明があることが
        # 分からず、住所・出典・定義は斜体で日本語が読みにく
        # かったため、日本語の引用符・点線の下線・斜体なしへ
        # そろえる（タスクCS）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn('q{quotes:"「" "」" "『" "』"}', css)
            self.assertIn("abbr[title]{text-decoration:underline dotted;"
                          "text-underline-offset:.18em;cursor:help}",
                          css)
            self.assertIn("address,cite,dfn{font-style:normal}", css)

    def test_readonly_fields_and_fieldset_are_distinct(self):
        # 読み取り専用の入力欄は remote画面以外では編集できる欄と
        # 見分けが付かず、fieldsetは既定の最小幅で格子・横並びの
        # 中で中身を押し広げ得たため、破線の枠と補助文字色、
        # 最小幅の解除でそろえる（タスクCS）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[readonly],textarea[readonly]"
                          "{color:var(--muted);border-style:dashed}",
                          css)
            self.assertIn("fieldset{min-width:0}", css)

    def test_definition_list_indent_fits_text_width(self):
        # 定義リストは説明文（dd）の既定の字下げ（40px）が広く、
        # 見出し語（dt）も本文と同じ濃さで区切りが分かりにく
        # かったため、字下げと太さ・上下余白をそろえる
        # （タスクCT）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("dl{margin:.6em 0}", css)
            self.assertIn("dt{font-weight:600}", css)
            self.assertIn("dd{margin-inline-start:1.5em}", css)

    def test_deleted_and_inserted_text_are_distinct(self):
        # 削除・取消は打ち消し線だけで本文と同じ濃さのままで、
        # 挿入・下線は下線が文字へ重なっていたため、補助文字色と
        # 下線の位置・薄い地色でそろえる（タスクCT）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("del,s{color:var(--muted)}", css)
            self.assertIn("ins{text-decoration:underline;"
                          "text-underline-offset:.18em;"
                          "background:rgba(127,127,127,.18)}", css)
            self.assertIn("u{text-underline-offset:.18em;"
                          "text-decoration-thickness:.08em}", css)

    def test_number_and_search_fields_are_readable(self):
        # 数値入力欄は数字の幅がそろわず桁が読み取りにくく、
        # 検索欄の消去ボタンは押せることがカーソルで分から
        # なかったため、等幅数字とカーソルでそろえる
        # （タスクCT）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=number]"
                          "{font-variant-numeric:tabular-nums}", css)
            self.assertIn("input[type=search]"
                          "::-webkit-search-cancel-button"
                          "{cursor:pointer}", css)

    def test_table_caption_and_head_foot_rows_are_distinct(self):
        # 表の題名は既定で中央寄せになり、見出し行・合計行も
        # 通常行と区別が付かなかったため、左寄せと補助文字色、
        # 太い区切り線でそろえる（タスクCU）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("caption{text-align:left;color:var(--muted);"
                          "font-size:.92em;padding:.4em 0}", css)
            self.assertIn("thead th{border-bottom:2px solid "
                          "var(--border)}", css)
            self.assertIn("tfoot td,tfoot th{border-top:2px solid "
                          "var(--border);font-weight:600}", css)

    def test_blockquote_rule_and_small_match_theme(self):
        # 引用ブロック・区切り線・補足文字はチャット回答内以外
        # ではブラウザ既定の余白・色のままだったため、画面の
        # 配色と余白へそろえる（タスクCU）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("blockquote{margin:.6em 0;padding-left:12px;"
                          "border-left:3px solid var(--border);"
                          "color:var(--muted)}", css)
            self.assertIn("hr{border:0;border-top:1px solid "
                          "var(--border);margin:1em 0}", css)
            self.assertIn("small{font-size:.92em}", css)

    def test_file_color_and_meter_controls_match_theme(self):
        # ファイル選択のボタン・色選択・メーターは既定の見た目で
        # 画面のボタンやアクセント色と合わなかったため、枠・
        # 地色・カーソルをそろえる（タスクCU）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=file]::file-selector-button"
                          "{font:inherit;color:inherit;"
                          "background:rgba(127,127,127,.18);"
                          "border:1px solid var(--border);"
                          "border-radius:6px;padding:.35em .8em;"
                          "margin-right:.6em;cursor:pointer}", css)
            self.assertIn("input[type=color]{cursor:pointer;padding:2px}",
                          css)
            self.assertIn("meter{accent-color:var(--accent);"
                          "max-width:100%;vertical-align:middle}", css)

    def test_legend_and_option_groups_match_theme(self):
        # 入力欄のまとまりの見出し（legend）はremote画面以外では
        # 本文と同じ濃さ・余白なしで、選択肢のまとまりと選べない
        # 選択肢も既定のままだったため、太さ・余白・斜体なし・
        # 補助文字色でそろえる（タスクCV）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("legend{padding:0 .4em;font-weight:600}", css)
            self.assertIn("optgroup{font-style:normal}", css)
            self.assertIn("option:disabled{color:var(--muted)}", css)

    def test_date_and_time_fields_are_readable(self):
        # 日付・時刻の入力欄は数字の幅がそろわず、カレンダーを
        # 開くボタンも押せることがカーソルで分からなかったため、
        # 等幅数字とカーソルでそろえる（タスクCV）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=date],input[type=time],"
                          "input[type=datetime-local],"
                          "input[type=month],input[type=week]"
                          "{font-variant-numeric:tabular-nums}", css)
            self.assertIn("input[type=date]"
                          "::-webkit-calendar-picker-indicator,",
                          css)
            self.assertIn("input[type=week]"
                          "::-webkit-calendar-picker-indicator"
                          "{cursor:pointer}", css)

    def test_ruby_sample_var_and_time_match_theme(self):
        # ルビ・出力例・変数・日時・計算結果はブラウザ既定の
        # 大きさ・斜体・数字幅のままで日本語や桁が読みにくかった
        # ため、大きさ・色・等幅書体・等幅数字へそろえる
        # （タスクCV）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("rt{font-size:.55em;color:var(--muted)}", css)
            self.assertIn("samp{font-family:Consolas,monospace}", css)
            self.assertIn("var{font-style:normal;"
                          "font-family:Consolas,monospace}", css)
            self.assertIn("time,output"
                          "{font-variant-numeric:tabular-nums}", css)

    def test_busy_and_aria_disabled_states_are_visible(self):
        # 処理中・操作不可の状態はaria-busy・aria-disabledで
        # 読み上げへ伝わっても見た目が通常のままで、待つべきか
        # 押せないのか分からなかったため、カーソルと薄さでも
        # 示す（タスクCW）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-busy=true]{cursor:progress}", css)
            self.assertIn("[aria-disabled=true]"
                          "{cursor:not-allowed;opacity:.55}", css)

    def test_in_page_targets_are_visible(self):
        # ページ内リンクの移動先は画面上端へ張り付いて見出しが
        # 欠けたり、どこへ移動したか分からなかったため、移動先の
        # 上余白と枠線で示す（タスクCW）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[id]{scroll-margin-top:16px}", css)
            self.assertIn("section:target,article:target,"
                          "h1:target,h2:target,h3:target,"
                          "h4:target,h5:target,h6:target"
                          "{outline:2px solid var(--accent);"
                          "outline-offset:4px}", css)

    def test_menu_hgroup_search_picture_and_rp_match_theme(self):
        # メニュー・見出し群・検索領域・画像のまとまり・ルビの
        # 代替括弧はブラウザ既定の字下げ・余白・表示のままで、
        # リストや本文とそろっていなかったため、字下げ・余白・
        # 補助文字色へそろえる（タスクCW）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("menu{padding-inline-start:1.5em}", css)
            self.assertIn("li>menu{margin:.25em 0}", css)
            self.assertIn("hgroup{margin:.6em 0}", css)
            self.assertIn("hgroup>p{color:var(--muted);"
                          "margin:.25em 0}", css)
            self.assertIn("search{display:block}", css)
            self.assertIn("picture{display:block;max-width:100%}", css)
            self.assertIn("rp{color:var(--muted)}", css)

    def test_pressed_expanded_and_checked_states_are_visible(self):
        # 押下中・展開中・選択中の状態はaria-pressed・
        # aria-expanded・aria-checkedで読み上げへ伝わっても
        # 見た目が通常のままで、どのボタンが効いているか・
        # 開いているか分からなかったため、枠線と太さ・色でも
        # 示す（タスクCX）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-pressed=true]"
                          "{outline:2px solid var(--accent);"
                          "outline-offset:-2px;font-weight:600}", css)
            self.assertIn("[aria-expanded=true]"
                          "{border-color:var(--accent);"
                          "font-weight:600}", css)
            self.assertIn("[aria-checked=true]"
                          "{color:var(--accent);font-weight:600}", css)

    def test_required_out_of_range_and_indeterminate_are_visible(self):
        # 必須の入力欄はラベルの文言だけが手がかりで、範囲外の
        # 値や一部だけ選択されたチェックボックスも見た目で
        # 区別できなかったため、左辺の線・破線の枠・
        # アクセント色で示す（タスクCX）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input:required,select:required,"
                          "textarea:required"
                          "{border-inline-start:3px solid "
                          "var(--accent)}", css)
            self.assertIn("input:out-of-range"
                          "{outline:2px dashed var(--accent);"
                          "outline-offset:1px}", css)
            self.assertIn("input[type=checkbox]:indeterminate"
                          "{accent-color:var(--accent)}", css)

    def test_spelling_grammar_visited_data_and_bdi_match_theme(self):
        # 綴り・文法の誤りの下線、訪問済みリンク、機械可読な
        # 値や双方向テキストはブラウザ既定の色・数字幅のまま
        # だったため、画面の配色と等幅数字へそろえる
        # （タスクCX）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("::spelling-error"
                          "{text-decoration:underline wavy "
                          "var(--accent) 1px;"
                          "text-underline-offset:3px}", css)
            self.assertIn("::grammar-error"
                          "{text-decoration:underline dotted "
                          "var(--muted) 1px;"
                          "text-underline-offset:3px}", css)
            self.assertIn("a:visited{color:var(--muted)}", css)
            self.assertIn("data{font-variant-numeric:tabular-nums}",
                          css)
            self.assertIn("bdi{unicode-bidi:isolate}", css)

    def test_current_sort_and_checked_option_are_visible(self):
        # 現在位置・並び順・選択済みの選択肢はaria-current・
        # aria-sortや選択状態で読み上げへ伝わっても、remote画面の
        # ナビ以外では見た目が通常のままで、どこにいるか・
        # どの列で並んでいるか分からなかったため、太さと下線・
        # アクセント色でも示す（タスクCY）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-current]"
                          ":not([aria-current=false])"
                          "{font-weight:600;"
                          "text-decoration:underline;"
                          "text-underline-offset:.18em}", css)
            self.assertIn("[aria-sort=ascending],"
                          "[aria-sort=descending]"
                          "{color:var(--accent);"
                          "font-weight:600}", css)
            self.assertIn("option:checked"
                          "{color:var(--accent);"
                          "font-weight:600}", css)

    def test_open_details_and_modal_dialog_are_visible(self):
        # 開いている折りたたみとモーダル表示のダイアログは、
        # 閉じた状態や通常配置と見分けが付かず、背の低い画面では
        # ダイアログが画面からはみ出して操作部品へ届かなかった
        # ため、見出しの色・太さと最大高さ・スクロール・
        # 背景の暗さで示す（タスクCY）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("details[open]>summary"
                          "{color:var(--accent);"
                          "font-weight:600}", css)
            self.assertIn("dialog:modal"
                          "{max-height:calc(100dvh - 32px);"
                          "overflow:auto}", css)
            self.assertIn("dialog::backdrop"
                          "{background:rgba(0,0,0,.55)}", css)

    def test_spin_range_and_target_text_match_theme(self):
        # 数値入力欄の増減ボタンと範囲スライダーは押せることが
        # カーソルで分からず、テキスト断片リンクの移動先の
        # 強調もブラウザ既定色のままで画面の配色と合わなかった
        # ため、カーソルと強調色へそろえる（タスクCY）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=number]"
                          "::-webkit-inner-spin-button,"
                          "input[type=number]"
                          "::-webkit-outer-spin-button"
                          "{cursor:pointer}", css)
            self.assertIn("input[type=range]:not(:disabled)"
                          "{cursor:pointer}", css)
            self.assertIn("::target-text"
                          "{background:rgba(245,197,66,.35);"
                          "color:inherit}", css)


    def test_selected_invalid_and_user_valid_are_visible(self):
        # 選択中のタブ等・不正な入力・入力が妥当になった欄は
        # aria-selected・aria-invalidや検証状態で読み上げへ
        # 伝わっても、dev画面のタブの地色や一部の入力欄以外では
        # 見た目が通常のままで分からなかったため、太さと下辺の
        # 線・輪郭・枠の色でも示す（タスクCZ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-selected=true]"
                          "{font-weight:600;"
                          "box-shadow:inset 0 -3px var(--accent)}", css)
            self.assertIn("[aria-invalid=true]"
                          "{outline:2px solid #e5484d;"
                          "outline-offset:1px}", css)
            self.assertIn("input:user-valid,select:user-valid,"
                          "textarea:user-valid"
                          "{border-color:var(--accent)}", css)

    def test_default_active_and_empty_input_are_visible(self):
        # 既定の送信ボタンと初期選択の選択肢、押している最中の
        # リンク、まだ未入力の欄は、Enterで送られるボタンや
        # 押下・未入力の状態が見た目で区別できなかったため、
        # 太さと枠の色・下線の太さ・破線の枠で示す（タスクCZ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("button:default"
                          "{font-weight:600;"
                          "border-color:var(--accent)}", css)
            self.assertIn("option:default{font-weight:600}", css)
            self.assertIn("a:active{color:var(--accent);"
                          "text-decoration-thickness:.14em}", css)
            self.assertIn("input:placeholder-shown,"
                          "textarea:placeholder-shown"
                          "{border-style:dashed}", css)

    def test_fullscreen_popover_and_cue_match_theme(self):
        # 全画面表示・開いているポップオーバー・動画の字幕は
        # ブラウザ既定の背景や高さのままで、画面の配色と合わず
        # 背の低い画面では操作部品へ届かなかったり字幕が
        # 読みにくかったりしたため、背景色・最大高さと
        # スクロール・字幕の地色へそろえる（タスクCZ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(":fullscreen{background:var(--bg);"
                          "color:inherit}", css)
            self.assertIn("[popover]:popover-open"
                          "{max-height:calc(100dvh - 32px);"
                          "overflow:auto}", css)
            self.assertIn("::cue{background:rgba(0,0,0,.75);"
                          "color:#ffffff}", css)

    def test_fieldset_and_checked_label_states_are_visible(self):
        # 入力欄のまとまりは、中の欄へフォーカスが入っても枠が
        # 通常のままで今どのまとまりを編集しているか分からず、
        # 選んだ選択肢のラベルも同じ濃さで、不正な入力を含む
        # まとまりも欄単位でしか分からなかったため、枠の色と
        # ラベルの太さでも示す（タスクDA）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("fieldset:focus-within"
                          "{border-color:var(--accent)}", css)
            self.assertIn("label:has(>input:checked)"
                          "{font-weight:600}", css)
            self.assertIn("fieldset:has([aria-invalid=true],"
                          ":user-invalid){border-color:#e5484d}", css)

    def test_popup_drag_and_editable_hints_are_visible(self):
        # ポップアップを開く操作・ドラッグできる要素・直接編集
        # できる領域は、読み上げや属性では伝わっても見た目に
        # 手がかりが無く、開けること・つかめること・書き換え
        # られることが分からなかったため、三角印とカーソル・
        # 入力カーソルの色でも示す（タスクDA）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-haspopup]"
                          ":not([aria-haspopup=false])::after"
                          "{content:\" \u25be\"}", css)
            self.assertIn("[draggable=true]{cursor:grab}", css)
            self.assertIn("[draggable=true]:active"
                          "{cursor:grabbing}", css)
            self.assertIn("[contenteditable]"
                          ":not([contenteditable=false])"
                          "{cursor:text;"
                          "caret-color:var(--accent)}", css)

    def test_progress_and_range_thumb_match_theme(self):
        # 進捗バーはアクセント色を指定してもブラウザ内部の部品
        # （WebKit・Firefoxの疑似要素）には届かず既定色のままで、
        # 範囲スライダーのつまみもつかめることがカーソルで
        # 分からなかったため、内部部品の地色・進み具合の色と
        # つまみのカーソルへそろえる（タスクDA）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("progress::-webkit-progress-bar"
                          "{background:rgba(127,127,127,.25)}", css)
            self.assertIn("progress::-webkit-progress-value"
                          "{background:var(--accent)}", css)
            self.assertIn("progress::-moz-progress-bar"
                          "{background:var(--accent)}", css)
            self.assertIn("input[type=range]"
                          "::-webkit-slider-thumb{cursor:grab}", css)
            self.assertIn("input[type=range]"
                          "::-moz-range-thumb{cursor:grab}", css)
            self.assertIn("input[type=range]:active"
                          "::-webkit-slider-thumb"
                          "{cursor:grabbing}", css)
            self.assertIn("input[type=range]:active"
                          "::-moz-range-thumb{cursor:grabbing}", css)

    def test_meter_color_and_range_track_match_theme(self):
        # 量の目盛り（meter）・色の見本・範囲スライダーの溝は、
        # アクセント色を指定してもブラウザ内部の部品（WebKit・
        # Firefoxの疑似要素）には届かず既定色・既定の枠のままで、
        # 画面の配色と合わなかったため、内部部品の地色・値の色と
        # 見本の枠・溝の色へそろえる（タスクDB）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("meter::-webkit-meter-bar"
                          "{background:rgba(127,127,127,.25)}", css)
            self.assertIn("meter::-webkit-meter-optimum-value"
                          "{background:var(--accent)}", css)
            self.assertIn("meter::-moz-meter-bar"
                          "{background:var(--accent)}", css)
            self.assertIn("input[type=color]"
                          "::-webkit-color-swatch-wrapper{padding:0}",
                          css)
            self.assertIn("input[type=color]"
                          "::-webkit-color-swatch"
                          "{border:1px solid var(--border);"
                          "border-radius:4px}", css)
            self.assertIn("input[type=color]"
                          "::-moz-color-swatch"
                          "{border:1px solid var(--border);"
                          "border-radius:4px}", css)
            self.assertIn("input[type=range]"
                          "::-webkit-slider-runnable-track"
                          "{background:rgba(127,127,127,.35);"
                          "border-radius:999px}", css)
            self.assertIn("input[type=range]"
                          "::-moz-range-track"
                          "{background:rgba(127,127,127,.35);"
                          "border-radius:999px}", css)
            self.assertIn("input[type=range]"
                          "::-moz-range-progress"
                          "{background:var(--accent);"
                          "border-radius:999px}", css)

    def test_open_controls_and_picture_in_picture_are_visible(self):
        # 開いている選択欄・ダイアログと、別窓へ浮かせた動画は
        # 閉じた状態や通常配置と見分けが付かず、今開いている
        # ものがどれか分からなかったため、枠の色と輪郭でも
        # 示す（タスクDB）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("select:open{border-color:var(--accent)}",
                          css)
            self.assertIn("dialog:open{border-color:var(--accent)}",
                          css)
            self.assertIn(":picture-in-picture"
                          "{outline:2px solid var(--accent);"
                          "outline-offset:2px}", css)

    def test_webkit_scrollbar_matches_theme(self):
        # スクロールバーはFirefox向けの色指定しか無く、WebKit系
        # では既定の太さ・色のままで画面の配色と合わなかった
        # ため、つまみの色と太さ・重ねたときの濃さへそろえる
        # （タスクDB）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("::-webkit-scrollbar"
                          "{width:10px;height:10px}", css)
            self.assertIn("::-webkit-scrollbar-track"
                          "{background:transparent}", css)
            self.assertIn("::-webkit-scrollbar-thumb"
                          "{background:var(--muted);"
                          "border-radius:999px}", css)
            self.assertIn("::-webkit-scrollbar-thumb:hover"
                          "{background:var(--accent)}", css)
            self.assertIn("::-webkit-scrollbar-corner"
                          "{background:transparent}", css)

    def test_meter_warning_and_indeterminate_progress_match_theme(self):
        # 量の目盛り（meter）の注意・危険の域と、値が決まって
        # いない進捗バーは、最適な域・値のある進捗だけ色を
        # そろえてもブラウザ内部の部品には届かず既定色のままで、
        # 注意すべき状態かどうか見分けが付かなかったため、
        # 警告色・危険色と補助文字色へそろえる（タスクDC）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("meter::-webkit-meter-suboptimum-value"
                          "{background:var(--warn,#e5c17a)}", css)
            self.assertIn("meter::-webkit-meter-even-less-good-value"
                          "{background:var(--bad,#ff9b9b)}", css)
            self.assertIn("progress:indeterminate::-moz-progress-bar"
                          "{background:var(--muted)}", css)
            self.assertIn("progress:not([value])"
                          "::-webkit-progress-value"
                          "{background:var(--muted)}", css)

    def test_inert_undefined_and_external_link_are_visible(self):
        # 操作できない領域（inert）・無効な入力欄のまとまりと
        # 選択肢のまとまり、まだ定義されていない要素、別窓で
        # 開くリンクは、読み上げや属性では伝わっても見た目に
        # 手がかりが無く、押せないこと・未完成であること・
        # 別窓で開くことが分からなかったため、薄さ・補助文字色・
        # 非表示・矢印印でも示す（タスクDC）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[inert]{opacity:.6}", css)
            self.assertIn("fieldset:disabled{opacity:.6}", css)
            self.assertIn("optgroup:disabled{color:var(--muted)}", css)
            self.assertIn(":not(:defined){visibility:hidden}", css)
            self.assertIn('a[target=_blank]::after{content:" ↗";'
                          'font-size:.85em}', css)

    def test_resizer_clear_reveal_and_file_button_states(self):
        # 複数行入力欄の大きさ変更つまみ、入力欄の消去・
        # パスワード表示ボタン、ファイル選択ボタンの重ねた・
        # 押した状態はブラウザ既定の見た目・カーソルのままで、
        # つかめること・押せることが分からなかったため、地色と
        # カーソル・枠の色へそろえる（タスクDC）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("textarea::-webkit-resizer"
                          "{background:transparent}", css)
            self.assertIn("input::-ms-clear{cursor:pointer}", css)
            self.assertIn("input[type=password]::-ms-reveal"
                          "{cursor:pointer}", css)
            self.assertIn("input[type=file]::file-selector-button:hover"
                          "{border-color:var(--accent)}", css)
            self.assertIn("input[type=file]::file-selector-button:active"
                          "{border-color:var(--accent);font-weight:600}",
                          css)

    def test_os_display_and_pointer_settings_are_respected(self):
        # 透明度を減らす・色を反転するOS設定、ホバーできない・
        # 指で触る入力方式への配慮が無く、半透明の背景や字幕が
        # 読みにくかったり、写真・動画だけ反転して見えたり、
        # タップ後にホバーの色が残ったり、画面が広いタブレット
        # 等ではタップ領域が小さいままだったりしたため、背景の
        # 濃さ・媒体の再反転・ホバー色の解除・タップ領域で示す
        # （タスクDD）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(prefers-reduced-transparency:reduce){",
                          css)
            self.assertIn("dialog::backdrop"
                          "{background:rgba(0,0,0,.85)}", css)
            self.assertIn("::cue{background:#000000}", css)
            self.assertIn("@media(inverted-colors:inverted){", css)
            self.assertIn("img,video{filter:invert(1)}", css)
            self.assertIn("@media(hover:none){", css)
            self.assertIn("tbody tr:hover{background:transparent}", css)
            self.assertIn("::-webkit-scrollbar-thumb:hover"
                          "{background:var(--muted)}", css)
            self.assertIn("@media(pointer:coarse){", css)
            self.assertIn("button,select,summary{min-height:44px}", css)
            self.assertIn("input[type=checkbox],input[type=radio]"
                          "{min-width:24px;min-height:24px}", css)

    def test_print_page_breaks_keep_context(self):
        # 印刷では段落の孤立行や見出しだけがページ末尾に残り、
        # 表の行・図・引用がページ境界で割れ、長い表では見出し
        # 行が次ページに出なかったため、改ページ位置と見出し行・
        # 合計行の繰り返しをそろえる（タスクDD）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("p,li,blockquote{orphans:3;widows:3}", css)
            self.assertIn("h1,h2,h3,h4,h5,h6{break-after:avoid}", css)
            self.assertIn("tr,figure,blockquote{break-inside:avoid}",
                          css)
            self.assertIn("thead{display:table-header-group}", css)
            self.assertIn("tfoot{display:table-footer-group}", css)

    def test_input_inner_parts_match_theme(self):
        # 検索欄の候補ボタン、日時欄の消去ボタンと年月日等の
        # 区画、連絡先・資格情報の自動入力ボタン、Caps Lockの
        # 印はブラウザ既定の見た目・カーソルのままで、押せる
        # こと・今どの区画を編集しているか・大文字入力中かが
        # 分からなかったため、カーソルと区画の強調色・警告色へ
        # そろえる（タスクDD）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=search]"
                          "::-webkit-search-results-button"
                          "{cursor:pointer}", css)
            self.assertIn("input::-webkit-clear-button{cursor:pointer}",
                          css)
            self.assertIn("input::-webkit-datetime-edit-year-field:focus",
                          css)
            self.assertIn("input::-webkit-datetime-edit-ampm-field:focus"
                          "{background:var(--accent);color:var(--bg)}",
                          css)
            self.assertIn("input::-webkit-contacts-auto-fill-button"
                          "{cursor:pointer}", css)
            self.assertIn("input::-webkit-credentials-auto-fill-button"
                          "{cursor:pointer}", css)
            self.assertIn("input::-webkit-caps-lock-indicator"
                          "{color:var(--warn,#e5c17a)}", css)



    def test_slow_update_hybrid_pointer_and_reduced_data(self):
        # 画面の更新が遅い端末ではアニメーションや遷移が残像・
        # ちらつきになり、指でも触れるハイブリッド端末では主入力
        # がマウスのため粗いポインタ向けのタップ領域が効かず、
        # データ節約設定では装飾の背景画像まで取得していたため、
        # 動きの停止・タップ領域・背景画像の省略で示す
        # （タスクDE）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(update:slow){", css)
            self.assertIn("*{animation:none!important;"
                          "transition:none!important}", css)
            self.assertIn("@media(any-pointer:coarse){", css)
            self.assertIn("input[type=checkbox],input[type=radio]"
                          "{min-width:24px;min-height:24px}", css)
            self.assertIn("summary{min-height:40px}", css)
            self.assertIn("@media(prefers-reduced-data:reduce){", css)
            self.assertIn("*{background-image:none!important}", css)

    def test_print_expands_targets_and_keeps_meaning_colors(self):
        # 印刷ではリンク先や略語の説明が紙に残らず、強調・進捗・
        # メーターの色も省かれて意味が伝わらず、閉じた折りたたみ
        # の中身も紙に出なかったため、リンク先と説明の併記・色の
        # 保持・折りたたみの展開をそろえる（タスクDE）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn('a[href^="http"]::after,'
                          'a[href^="mailto:"]::after', css)
            self.assertIn('{content:" (" attr(href) ")";'
                          'overflow-wrap:anywhere}', css)
            self.assertIn('abbr[title]::after'
                          '{content:" (" attr(title) ")"}', css)
            self.assertIn("mark,progress,meter"
                          "{-webkit-print-color-adjust:exact;"
                          "print-color-adjust:exact}", css)
            self.assertIn("details::details-content"
                          "{content-visibility:visible}", css)

    def test_japanese_typesetting_spacing_without_synthesis(self):
        # 日本語と英数字の境目や行頭の約物はブラウザ既定の間隔の
        # ままで詰まって読みにくく、斜体や太字の無い書体では
        # 機械的に傾け・太らせた文字になっていたため、字間の
        # 自動調整と合成なしへそろえる（コード・入力欄は字位置が
        # ずれるため自動調整の対象外）（タスクDE）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("body{text-autospace:normal;"
                          "text-spacing-trim:trim-start;"
                          "hanging-punctuation:first allow-end;"
                          "font-synthesis:none}", css)
            self.assertIn("pre,code,kbd,samp,var"
                          "{text-autospace:no-autospace}", css)
            self.assertIn("input,textarea,select"
                          "{text-autospace:no-autospace}", css)

    def test_scripting_display_mode_and_monochrome(self):
        # JavaScriptが無効な環境では案内文が出ても操作部品は
        # 通常の見た目のままで押せば動くように見え、アプリと
        # して開いた表示では引っ張る操作で再読み込みが走って
        # 入力途中の内容を失いかねず、モノクロ表示ではリンクの
        # 色の違いが消えて本文と見分けが付かなかったため、
        # JS依存部品の薄さと押せないカーソル・引っ張り更新の
        # 停止・リンクの下線で示す（タスクDF）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(scripting:none){", css)
            self.assertIn("button,input,select,textarea"
                          "{opacity:.55;cursor:not-allowed}", css)
            self.assertIn("@media(display-mode:standalone),"
                          "(display-mode:fullscreen){", css)
            self.assertIn("body{overscroll-behavior-y:none}", css)
            self.assertIn("@media(monochrome){", css)
            self.assertIn("a{text-decoration:underline;"
                          "text-underline-offset:.15em}", css)

    def test_print_page_numbers_and_table_caption(self):
        # 印刷ではページ番号が無く紙の順序が分からず、電話番号
        # のリンク先も紙に残らず、表の題名の位置も既定任せ
        # だったため、ページ番号と総ページ数・電話リンクの
        # 併記・題名を表の上へそろえる（タスクDF）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn('@page{@bottom-center{content:counter(page)'
                          '" / "counter(pages);font-size:9pt;'
                          'color:#333333}}', css)
            self.assertIn('a[href^="tel:"]::after'
                          '{content:" (" attr(href) ")"}', css)
            self.assertIn("caption{caption-side:top}", css)

    def test_ruby_definition_and_heading_kerning(self):
        # ルビは読みの位置と配分が既定任せで、定義・出典・
        # 連絡先は斜体を止めただけでは本文と見分けが付かず、
        # 見出しの字詰めと欧文の行分割も既定任せだったため、
        # ルビの上配置・太さと補助文字色・字詰めと
        # ハイフネーションへそろえる（タスクDF）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("ruby{ruby-position:over;"
                          "ruby-align:space-around}", css)
            self.assertIn("dfn{font-weight:650}", css)
            self.assertIn("cite,address{color:var(--muted)}", css)
            self.assertIn("h1,h2,h3,h4,h5,h6{font-kerning:normal;"
                          "font-optical-sizing:auto}", css)
            self.assertIn('[lang^="en"]{hyphens:auto}', css)

    def test_less_contrast_and_landscape_short_height(self):
        # コントラストを弱めるOS設定への配慮が無く境界線と
        # 無効ボタンが通常の濃さのままで、横向きで高さの低い
        # 画面ではダイアログとポップオーバーの上下余白が
        # 相対的に大きく表示できる高さが削られていたため、
        # 境界を地色へ寄せて無効ボタンを薄くし、余白を詰める
        # （タスクDG）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media screen and "
                          "(prefers-contrast:less){", css)
            self.assertIn(":root{--border:#2e3034}", css)
            self.assertIn("button:disabled{opacity:.35}", css)
            self.assertIn("@media screen and "
                          "(prefers-color-scheme:light) and "
                          "(prefers-contrast:less){", css)
            self.assertIn(":root{--border:#dde1e6}", css)
            self.assertIn("@media screen and "
                          "(orientation:landscape) and "
                          "(max-height:500px){", css)
            self.assertIn("dialog:modal,[popover]:popover-open"
                          "{max-height:calc(100dvh - 16px)}", css)

    def test_print_first_page_table_cells_and_svg(self):
        # 印刷では1ページ目も他ページと同じ上余白で題名が
        # 下がり、表のセル内の長い識別子が紙幅を超え、SVG
        # 図版も紙幅を超えて切れ得たため、1ページ目の上余白・
        # セル内の折り返し・図版の最大幅をそろえる（タスクDG）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@page:first{margin-top:10mm}", css)
            self.assertIn("th,td{overflow-wrap:anywhere}", css)
            self.assertIn("svg{max-width:100%;height:auto}", css)

    def test_empty_cells_heading_palt_and_svg_fit(self):
        # 表の空セルは値が無いのか表示できていないのか
        # 分からず、見出しの日本語の約物は等幅のままで
        # 間延びし、SVG図版は寸法指定が無いと本文幅を超え
        # 得たため、空セルの印・見出しの詰め字・図版の
        # 収め方へそろえる（タスクDG）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("table{empty-cells:show}", css)
            self.assertIn('td:empty::after{content:"—";'
                          'color:var(--muted)}', css)
            self.assertIn("h1,h2,h3,h4,h5,h6"
                          '{font-feature-settings:"palt"}', css)
            self.assertIn("svg{max-width:100%;height:auto;"
                          "object-fit:contain}", css)

    def test_foldable_segments_and_update_none(self):
        # 折りたたみ端末では画面がヒンジで2分割され、
        # ダイアログとポップオーバーが折り目を跨いで読み
        # にくく、画面を更新できない表示ではアニメーション
        # や遷移が意味を持たなかったため、片側の区画へ寄せて
        # 収め、動きを止める（タスクDH）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(horizontal-viewport-segments:2){",
                          css)
            self.assertIn("dialog:modal{margin-inline:16px auto}",
                          css)
            self.assertIn(
                "dialog:modal,[popover]:popover-open{max-width:calc("
                "env(viewport-segment-width 0 0,100vw) - 32px)}", css)
            self.assertIn("@media(vertical-viewport-segments:2){",
                          css)
            self.assertIn("dialog:modal{margin-block:16px auto}",
                          css)
            self.assertIn(
                "dialog:modal,[popover]:popover-open{max-height:calc("
                "env(viewport-segment-height 0 0,100dvh) - 32px)}", css)
            self.assertIn("@media(update:none){", css)
            self.assertIn("*{animation:none!important;"
                          "transition:none!important}", css)

    def test_print_gutter_pre_wrap_and_media_fit(self):
        # 印刷では両面印刷の綴じ代が左右ページで同じ余白の
        # ため綴じ側の文字が綴じ目へ寄り、コード・ログの
        # 長い行と画像・動画も紙幅を超えて切れ得たため、
        # 左右ページの綴じ代・行の折り返し・媒体の最大幅を
        # そろえる（タスクDH）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@page:left{margin-left:12mm;"
                          "margin-right:20mm}", css)
            self.assertIn("@page:right{margin-left:20mm;"
                          "margin-right:12mm}", css)
            self.assertIn("pre{white-space:pre-wrap;"
                          "overflow-wrap:anywhere}", css)
            # 画面用（タスクCN）に加え印刷用にもあること。
            self.assertEqual(
                css.count("img,video{max-width:100%;height:auto}"), 2)

    def test_download_mail_and_tel_link_marks(self):
        # ダウンロード・メール・電話のリンクは通常のリンクと
        # 見分けが付かず、押して初めて保存や別アプリ起動に
        # なることが分からなかったため、種別の印でも示す
        # （別窓の印と重なる場合は別窓を優先する）（タスクDH）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "a[download]:not([target=_blank])"
                ':not([aria-haspopup])::after{content:" ↓";'
                "font-size:.85em}", css)
            self.assertIn(
                'a[href^="mailto:"]:not([download])'
                ":not([target=_blank]):not([aria-haspopup])::after"
                '{content:" ✉";font-size:.85em}', css)
            self.assertIn(
                'a[href^="tel:"]:not([download])'
                ":not([target=_blank]):not([aria-haspopup])::after"
                '{content:" ☎";font-size:.85em}', css)



    def test_wide_gamut_and_hdr_media(self):
        # 広色域（P3）表示ではアクセント色がsRGBの範囲に
        # 閉じ込められ、HDR表示では画像・動画だけが画面
        # より明るく光ってまぶしかったため、対応表示では
        # アクセントを広色域の色へ替え（ライト配色では
        # 明るい地向けに上書き、印刷には効かせない）、
        # 媒体の明るさを画面の範囲へ収める（タスクDI）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media screen and (color-gamut:p3){", css)
            self.assertIn(
                ":root{--accent:color(display-p3 .62 .74 1)}", css)
            self.assertIn(
                "@media screen and (prefers-color-scheme:light) "
                "and (color-gamut:p3){", css)
            self.assertIn(
                ":root{--accent:color(display-p3 .07 .27 .92)}", css)
            self.assertIn("@media(dynamic-range:high){", css)
            self.assertIn(
                "img,video{dynamic-range-limit:standard}", css)

    def test_print_summary_media_and_choice_color(self):
        # 印刷では折りたたみを展開しても開閉の三角印が
        # 紙に残り、画像・動画・SVGがページ境界で割れ、
        # 選択済みチェックボックス・ラジオの色も省かれて
        # 選択状態が分からなかったため、三角印を消し、
        # 媒体を割らず、選択部品の色を保持する（タスクDI）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("summary{list-style:none}", css)
            self.assertIn(
                "details>summary::-webkit-details-marker"
                "{display:none}", css)
            self.assertIn("img,video,svg{break-inside:avoid}", css)
            self.assertIn(
                "input[type=checkbox],input[type=radio]"
                "{-webkit-print-color-adjust:exact;"
                "print-color-adjust:exact}", css)

    def test_emphasis_dots_font_adjust_and_heading_spacing(self):
        # 強調（em・i）は斜体が既定で日本語が読みにくく、
        # 代替書体では文字の大きさの見え方がずれ、見出し
        # の字間も詰まっていたため、日本語の傍点で示し、
        # 書体の大きさをそろえ、見出しの字間を少し開ける
        # （タスクDI）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "em,i{font-style:normal;text-emphasis:filled dot "
                "var(--accent);text-emphasis-position:over right}", css)
            self.assertIn("body{font-size-adjust:from-font}", css)
            self.assertIn(
                "h1,h2,h3,h4,h5,h6{letter-spacing:.01em}", css)

    def test_pointer_none_smooth_scroll_and_forced_color_meaning(self):
        # ポインタの無い環境ではフォーカスの輪郭が見分け
        # にくく、動きを減らす設定が無い環境でもページ内
        # リンクの移動が瞬時に跳び、強制カラー表示では
        # 図版・色見本・蛍光ペンの色まで置き換えられて
        # 意味が消えていたため、輪郭を太くし、移動を
        # なめらかにし、意味を持つ色は保持する（タスクDJ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(pointer:none){", css)
            self.assertIn(
                ":focus-visible{outline-width:3px;"
                "outline-offset:3px}", css)
            self.assertIn(
                "@media screen and "
                "(prefers-reduced-motion:no-preference){", css)
            self.assertIn("html{scroll-behavior:smooth}", css)
            self.assertIn(
                "canvas,input[type=color]"
                "{forced-color-adjust:none}", css)
            self.assertIn(
                "mark{forced-color-adjust:none;"
                "background:#ffff00;color:#000000}", css)

    def test_print_form_values_popover_and_embedded_media(self):
        # 印刷では入力欄・選択欄・複数行欄が画面の暗い
        # 地色のままで値が読みにくく、選択欄の矢印が紙に
        # 残り、複数行欄の隠れた行は切れ、開いた
        # ポップオーバーと音声プレーヤーが紙に残り、
        # 図版・埋め込みも紙幅を超え得たため、白地に
        # 黒文字へそろえ、矢印を消して欄を広げ、不要な
        # 部品を隠して媒体を紙幅へ収める（タスクDJ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input:not([type=checkbox]):not([type=radio])"
                ":not([type=range]):not([type=color])"
                ":not([type=file]),select,textarea"
                "{background:#ffffff!important;"
                "color:#000000!important;"
                "border:1px solid #999999}", css)
            self.assertIn(
                "select{-webkit-appearance:none;"
                "appearance:none}", css)
            self.assertIn(
                "textarea{height:auto!important;"
                "max-height:none;overflow:visible}", css)
            self.assertIn("[popover],audio{display:none!important}", css)
            self.assertIn(
                "canvas,iframe,embed,object"
                "{max-width:100%;break-inside:avoid}", css)

    def test_japanese_phrase_break_underline_and_hyphen_limits(self):
        # 日本語の本文・箇条書きは文節の切れ目を考えずに
        # 折り返され、長い単語・URLは欄を超え、リンクの
        # 下線は文字に重なり、欧文のハイフネーションも
        # 短い断片を残し得たため、文節単位の折り返しと
        # 長い単語の分割、下線の位置と文字回避、断片の
        # 下限へそろえる（タスクDJ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "p,li{word-break:auto-phrase;"
                "overflow-wrap:break-word}", css)
            self.assertIn(
                "a{text-underline-position:under;"
                "text-decoration-skip-ink:auto}", css)
            self.assertIn(
                '[lang^="en"]{hyphenate-limit-chars:6 3 2}', css)

    def test_standard_autofill_and_textarea_field_sizing(self):
        # ブラウザの自動入力はWebKit系の疑似クラスでしか
        # 地色・文字色をそろえておらず、標準の疑似クラスに
        # 対応するブラウザ（Firefox等）では明るい地色のまま
        # 浮いて見えたため、標準側でもそろえる。複数行欄は
        # 入力行数に合わせて伸びず、隠れた行をスクロールで
        # 追う必要があったため、内容に合わせて伸ばす
        # （既存の最小・最大高さとダイアログ内の上限は保つ）
        # （タスクDK）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input:autofill{-webkit-text-fill-color:", css)
            self.assertIn(
                "@media screen and (prefers-color-scheme:light){\n"
                "input:autofill{", css)
            self.assertIn("textarea{field-sizing:content}", css)
            self.assertIn("dialog textarea{max-height:60dvh}", css)

    def test_print_decoration_clone_code_break_and_wrap(self):
        # 印刷では蛍光ペン・コード・キー表示が改行・改ページで
        # 分割されると地色・枠が途中で切れ、長いコードは
        # 丸ごと次ページへ送られて大きな空白ができ、本文中の
        # 長いURLは紙幅を超え得たため、装飾を分割先でも
        # 複製し、コードは途中で改ページできるようにして、
        # 本文・箇条書きの折り返しを印刷でも効かせる
        # （タスクDK）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "mark,code,kbd{-webkit-box-decoration-break:clone;"
                "box-decoration-break:clone}", css)
            self.assertIn(".rendered pre,pre{break-inside:auto}", css)
            self.assertIn(
                "@media print{\nmark,code,kbd{", css)
            self.assertIn("p,li{overflow-wrap:break-word}", css)

    def test_hidpi_hairlines_and_heading_text_box_trim(self):
        # 高解像度表示では1pxの罫線が相対的に太くぼやけて
        # 見え、見出しは行送りの余白で上下の間隔がそろわず、
        # 欧文の合字・字間も既定任せだったため、罫線を細くし、
        # 見出しの余白を文字の実寸へ切り詰めて字間を整える
        # （タスクDK）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen and (min-resolution:2dppx){\n"
                "hr{border-top-width:.5px}\n"
                "th,td{border-bottom-width:.5px}", css)
            self.assertIn(
                "h1,h2,h3,h4,h5,h6{text-rendering:optimizeLegibility;"
                "text-box-trim:trim-both;"
                "text-box-edge:cap alphabetic}", css)

    def test_dialog_popover_open_close_transition(self):
        # ダイアログとポップオーバーは開閉が瞬時に切り替わり、
        # 開いたこと・閉じたことが目で追いにくかったため、
        # 動きを減らす設定が無い環境では薄く浮かぶ遷移で示す
        # （閉じる遷移も表示・重なりを保って行う）（タスクDL）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen and "
                "(prefers-reduced-motion:no-preference){\n"
                "dialog,[popover]{transition:opacity .18s ease,"
                "transform .18s ease,overlay .18s allow-discrete,"
                "display .18s allow-discrete}", css)
            self.assertIn(
                "dialog:not(:open),[popover]:not(:popover-open)"
                "{opacity:0;transform:translateY(8px)}", css)
            self.assertIn(
                "@starting-style{\n"
                "dialog:open,[popover]:popover-open{opacity:0;"
                "transform:translateY(8px)}", css)
            self.assertIn(
                "dialog::backdrop{transition:opacity .18s ease,"
                "overlay .18s allow-discrete,"
                "display .18s allow-discrete}", css)
            self.assertIn(
                "@starting-style{\ndialog:open::backdrop{opacity:0}",
                css)

    def test_print_placeholder_and_heading_breaks(self):
        # 印刷では未入力欄の案内文（placeholder）が入力値の
        # ように紙へ残り、定義の見出し語・表の題名・入力欄の
        # まとまりの見出しだけがページ末尾へ残って説明が
        # 次ページへ送られ得たため、案内文を消し、見出しと
        # 中身を離さない（タスクDL）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media print{\n"
                "input::placeholder,textarea::placeholder"
                "{color:transparent}", css)
            self.assertIn("dt,caption,legend{break-after:avoid}", css)
            self.assertIn("dd{break-before:avoid}", css)

    def test_nested_list_marker_types(self):
        # 入れ子のリストは階層が深くなっても行頭記号・番号の
        # 形式が同じで階層を判別しにくかったため、階層ごとに
        # 記号・番号形式を替え、番号は等幅数字でそろえる
        # （タスクDL）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("li>ul,li>menu{list-style-type:circle}", css)
            self.assertIn(
                "li>ul ul,li>menu menu{list-style-type:square}", css)
            self.assertIn("li>ol{list-style-type:lower-alpha}", css)
            self.assertIn("li>ol ol{list-style-type:lower-roman}", css)
            self.assertIn(
                "li::marker{font-variant-numeric:tabular-nums}", css)


    def test_cross_document_view_transition(self):
        # チャット・dev・remote画面の間を移動すると画面が瞬時に
        # 切り替わり、どこへ移ったか目で追いにくかったため、
        # 対応ブラウザでは薄く切り替わる遷移で示す（動きを
        # 減らす設定や更新の遅い表示では遷移しない）
        # （タスクDM）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@view-transition{navigation:auto}", css)
            self.assertIn(
                "::view-transition-old(root),"
                "::view-transition-new(root)"
                "{animation-duration:.18s}", css)
            self.assertIn(
                "@media(prefers-reduced-motion:reduce),"
                "(update:slow),(update:none){\n"
                "::view-transition-group(*),"
                "::view-transition-old(*),"
                "::view-transition-new(*)"
                "{animation:none!important}", css)

    def test_details_open_close_transition(self):
        # 折りたたみ（details）は開閉が瞬時に切り替わり、
        # 中身がどこから現れたか分かりにくかったため、動きを
        # 減らす設定が無い環境では高さの遷移で示す（印刷では
        # 従来どおり展開した状態で出す）（タスクDM）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen and "
                "(prefers-reduced-motion:no-preference){\n"
                ":root{interpolate-size:allow-keywords}", css)
            self.assertIn(
                "details::details-content{height:0;overflow:clip;"
                "transition:height .18s ease,"
                "content-visibility .18s allow-discrete}", css)
            self.assertIn(
                "details[open]::details-content{height:auto}", css)

    def test_print_drops_screen_effects(self):
        # 印刷では色反転設定の画像・動画の反転や、画面用の
        # 影・背景画像が紙へ持ち込まれて読みにくくインクも
        # 使うため、紙ではそれらを外す（タスクDM）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media print{\nimg,video{filter:none}", css)
            self.assertIn(
                "*{box-shadow:none!important;"
                "text-shadow:none!important;"
                "background-image:none!important}", css)

    def test_hidden_attribute_always_hides(self):
        # チャット画面だけ hidden 属性の全体規則が無く、表示
        # 方式を指定した部品（flex・grid等）へ hidden を
        # 付けても消えない恐れがあったため、dev・remote画面と
        # そろえて全体で隠す（タスクDN）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("[hidden]{display:none!important}", css)

    def test_table_header_row_stays_visible_on_screen(self):
        # 長い表は見出し行がスクロールで消えると列の意味が
        # 分からなくなるため、画面では見出し行を上端へ固定
        # する（印刷は従来どおり各ページへ見出しを繰り返す）
        # （タスクDN）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen{\n"
                "thead th{position:sticky;top:0;z-index:1;"
                "background:var(--bg);"
                "box-shadow:inset 0 -2px 0 var(--border)}", css)

    def test_print_hides_buttons(self):
        # 印刷ではチャット画面だけ操作ボタンが紙へ残っていた
        # ため、dev・remote画面とそろえてボタンを出さない
        # （タスクDN）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media print{\nbutton{display:none!important}\n}",
                css)

    def test_scrollbar_width_is_thin_in_standard_browsers(self):
        # スクロールバーはWebKit系だけ10pxの細さへそろえて
        # おり、標準の太さ指定が無いFirefox等では太い既定の
        # ままだったため、標準側でも細くする（強制カラーでは
        # システム既定へ戻す）（タスクDO）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("*{scrollbar-width:thin}", css)
            self.assertIn(
                "@media(forced-colors:active)"
                "{*{scrollbar-width:auto}}", css)

    def test_table_footer_row_stays_visible_on_screen(self):
        # 長い表は合計行（tfoot）がスクロールで消えると合計を
        # 確認しにくいため、画面では下端へ固定する（印刷は
        # 従来どおり各ページへ繰り返す）（タスクDO）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "tfoot td,tfoot th{position:sticky;bottom:0;"
                "z-index:1;background:var(--bg);"
                "box-shadow:inset 0 2px 0 var(--border)}", css)

    def test_firefox_button_inner_border_is_removed(self):
        # Firefoxはボタン内側へ既定の枠・余白を足し、他
        # ブラウザよりボタンが大きくフォーカス表示も二重に
        # 見えたため、内側の枠・余白を外す（タスクDO）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "button::-moz-focus-inner{border:0;padding:0}", css)

    def test_firefox_focus_ring_and_invalid_shadow_match(self):
        # Firefoxはキーボードフォーカス時に既定の点線枠を
        # 別に出し、:focus-visible の輪郭と二重に見え得た
        # ため、同じ輪郭へそろえる（強制カラーではシステム
        # 色へ戻す）。不正な入力欄もFirefoxだけ赤い影を足し、
        # 枠の色で示す他ブラウザと見え方が違ったため、影を
        # 外してそろえる（タスクDP）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                ":-moz-focusring{outline:2px solid var(--accent);"
                "outline-offset:2px}", css)
            self.assertIn(
                "@media(forced-colors:active)"
                "{:-moz-focusring{outline-color:Highlight}}", css)
            self.assertIn(
                "input:-moz-ui-invalid,select:-moz-ui-invalid,"
                "textarea:-moz-ui-invalid{box-shadow:none}", css)

    def test_touch_defaults_cover_links_fields_and_labels(self):
        # タップ時の既定ハイライトとダブルタップ拡大の待ちは
        # ボタン等だけ止めており、リンク・入力欄・ラベルでは
        # 残っていたため、そちらも止める（範囲スライダーは
        # つまみのドラッグを妨げないよう除く）。ボタン等の
        # 長押しでiOSの既定メニューが出て操作を邪魔しない
        # ようにする（タスクDP）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "a,input:not([type=range]),textarea,label,"
                "[role=button]{touch-action:manipulation;"
                "-webkit-tap-highlight-color:transparent}", css)
            self.assertIn(
                "button,summary,label,[role=button]"
                "{-webkit-touch-callout:none}", css)

    def test_dialog_and_code_scroll_does_not_chain(self):
        # ダイアログ・ポップオーバー・複数行欄・コード表示は
        # 端までスクロールすると勢いが背後の画面へ伝わり、
        # 背景が動いて現在位置を見失い得たため、内側で
        # 止める（タスクDP）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "dialog,[popover]:popover-open,textarea,pre"
                "{overscroll-behavior:contain}", css)

    def test_webkit_inner_parts_match_other_fields(self):
        # WebKit系では検索欄の内側装飾が余白を足して他の
        # 入力欄とずれ、ファイル選択ボタンも旧来の疑似要素
        # しか効かないブラウザでは既定の書体・カーソルの
        # ままだった。日時欄の値はiOS等で中央寄せになり
        # 字の開始位置がそろわなかったため、内部部品も
        # そろえる（タスクDQ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input[type=search]::-webkit-search-decoration"
                "{-webkit-appearance:none}", css)
            self.assertIn(
                "input[type=file]::-webkit-file-upload-button"
                "{font:inherit;color:inherit;cursor:pointer}", css)
            self.assertIn(
                "input::-webkit-date-and-time-value"
                "{text-align:left}", css)

    def test_aria_required_and_readonly_match_attributes(self):
        # 必須・読み取り専用は属性で示した欄だけ左辺の線・
        # 破線の枠が付き、aria-required・aria-readonlyで
        # 読み上げへだけ伝わる欄は見た目が通常のまま
        # だったため、同じ示し方へそろえる（タスクDQ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input[aria-required=true],"
                "select[aria-required=true],"
                "textarea[aria-required=true]"
                "{border-inline-start:3px solid var(--accent)}", css)
            self.assertIn(
                "input[aria-readonly=true],"
                "textarea[aria-readonly=true]"
                "{color:var(--muted);border-style:dashed}", css)

    def test_print_shows_blockquote_source(self):
        # 印刷ではリンク先・略語の説明は紙へ併記されるのに、
        # 引用ブロックの引用元URLだけ紙に残らず出典を
        # たどれなかったため、引用の後に併記する
        # （タスクDQ）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                'blockquote[cite]::after{content:" (" attr(cite) ")";'
                "overflow-wrap:anywhere}", css)


    def test_forced_colors_use_system_colors(self):
        # 強制カラー表示では地色・影がシステム色へ
        # 置き換えられ、選択範囲・リンク・訪問済み・
        # 無効な部品・案内文や、影で示していた選択中・
        # 現在位置の区別が消え得たため、システム色と
        # 輪郭でも示す（タスクDR）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "::selection{background:Highlight;"
                "color:HighlightText}", css)
            self.assertIn("a{color:LinkText}", css)
            self.assertIn("a:visited{color:VisitedText}", css)
            self.assertIn(
                "button:disabled,input:disabled,"
                "select:disabled,textarea:disabled"
                "{color:GrayText;border-color:GrayText}", css)
            self.assertIn("::placeholder{color:GrayText}", css)
            self.assertIn(
                "[aria-selected=true],"
                "[aria-current]:not([aria-current=false])"
                "{outline:2px solid Highlight;"
                "outline-offset:-2px}", css)

    def test_print_page_size_and_relative_sources(self):
        # 印刷では用紙の大きさが既定任せで余白・
        # ページ番号の位置が用紙ごとにずれ、相対
        # リンク先と行内引用の引用元も紙に残らなかった
        # ため、A4へそろえて併記する（タスクDR）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn("@page{size:A4}", css)
            self.assertIn(
                'a[href]:not([href^="http"])'
                ':not([href^="mailto:"])'
                ':not([href^="tel:"])'
                ':not([href^="#"])'
                ':not([href^="javascript:"])::after'
                '{content:" (" attr(href) ")";'
                "overflow-wrap:anywhere}", css)
            self.assertIn(
                'q[cite]::after{content:" (" attr(cite) ")";'
                "overflow-wrap:anywhere}", css)

    def test_media_playback_state_is_visible(self):
        # 動画・音声は再生中・一時停止・消音・
        # 読み込み中が見た目で区別できず、鳴っている
        # のか止まっているのか分からなかったため、
        # 輪郭・濃さ・カーソルでも示す（タスクDR）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "video:playing{outline:2px solid var(--accent);"
                "outline-offset:2px}", css)
            self.assertIn(
                "video:paused{outline:2px dashed var(--muted);"
                "outline-offset:2px}", css)
            self.assertIn(
                "audio:muted,video:muted{opacity:.75}", css)
            self.assertIn(
                "video:seeking,video:buffering"
                "{cursor:progress}", css)


    def test_hidden_until_found_stays_revealable(self):
        # hidden=until-found はページ内検索で見つかれば
        # 開ける隠し方だが、全体規則がそれも消して
        # 検索で開けなくなっていたため、表示方式を
        # ブラウザ既定へ戻して中身だけ隠し、印刷では
        # 折りたたみと同様に中身を出す（タスクDS）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "[hidden=until-found]{display:revert!important;"
                "content-visibility:hidden}", css)
            self.assertIn(
                "[hidden=until-found]{display:revert!important;"
                "content-visibility:visible}", css)

    def test_non_link_anchor_and_in_range_input(self):
        # hrefの無いa要素はリンクではないのにリンク色・
        # 下線・ポインタのままで押せるように見え、範囲
        # 指定のある入力欄も範囲外だけ破線で示され
        # 範囲内かどうかが分からなかったため、本文色・
        # 下線なし・通常カーソルと枠色でも示す
        # （タスクDS）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "a:not([href]){color:inherit;"
                "text-decoration:none;cursor:default}", css)
            self.assertIn(
                "input:in-range:not([type=range])"
                "{border-color:var(--accent)}", css)

    def test_print_blank_page_has_no_page_number(self):
        # 印刷では両面印刷の空白ページにもページ番号
        # だけが残り紙の順序が分かりにくかったため、
        # 空白ページでは番号を出さない（タスクDS）。
        dev = (ROOT / "static" / "dev.css").read_text(encoding="utf-8")
        remote_css = (ROOT / "static" / "remote.css").read_text(
            encoding="utf-8")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@page:blank{@bottom-center{content:none}}", css)


if __name__ == "__main__":
    unittest.main()
