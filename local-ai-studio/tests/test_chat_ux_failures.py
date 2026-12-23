"""チャット画面UXの回帰テスト: 操作の待ち合わせ、失敗の説明、壊れた応答の拒否。"""
import pathlib
import unittest
from tests.static_text import read_static

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ChatUxFailuresTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = read_static("index.css")
        self.js = {
            name: read_static(name)
            for name in ("index-core.js", "index-history.js", "index-run.js",
                         "index-ui.js", "index-render.js", "index-handlers.js")
        }
        self.all_js = "".join(self.js.values())

    def test_header_and_list_actions_wait_for_transitions(self):
        # 整理・参照・要約・資料・VS Code・読込は、読み込み・履歴読込・
        # プロジェクト削除の完了で表示対象が切り替わる／消えるため、
        # 中央判定で理由付きで止める。一覧の名前変更・削除と
        # プロジェクト追加・編集・削除も押せる見た目で無反応にしない
        # （タスクAR）。
        history = self.js["index-history.js"]
        for marker in ("const blockedReason=busy?",
                       "importingChat?'チャットを読み込み中は使えません'",
                       "loadingHistory?'履歴を読み込み中は使えません'",
                       "deletingProject?'プロジェクトを削除中は使えません':null;",
                       "['ide','VS Code（Continue）連携']",
                       "['importChat','チャットを読み込み（JSON）']",
                       "if(typeof syncProjectButtons==='function')"
                       "syncProjectButtons();",
                       "if(typeof syncChatListButtons==='function')"
                       "syncChatListButtons();"):
            self.assertIn(marker, history)
        core = self.js["index-core.js"]
        for marker in ("function chatListBlockedReason(action){",
                       "if(action!=='open'&&busy)return '生成中は使えません';",
                       "if(b.dataset.stale){b.disabled=true;return}",
                       "x.dataset.stale='1'"):
            self.assertIn(marker, core)
        ui = self.js["index-ui.js"]
        for marker in ("add.disabled=busy||deletingProject;",
                       "id==='deleteProject'&&loadingHistory?",
                       "$('editChat').onclick=()=>{if(busy||uploading||"
                       "importingChat||loadingHistory||deletingProject||"
                       "!current)return;",
                       "$('links').onclick=async()=>{if(busy||uploading||"
                       "importingChat||loadingHistory||deletingProject||"
                       "!current)return;"):
            self.assertIn(marker, ui)
        handlers = self.js["index-handlers.js"]
        for marker in ("$('files').onclick=async()=>{if(busy||uploading||"
                       "importingChat||loadingHistory||deletingProject||"
                       "!current)return;",
                       "$('summary').onclick=async()=>{if(busy||uploading||"
                       "importingChat||loadingHistory||deletingProject||"
                       "!current)return;",
                       "if(busy||uploading||importingChat||loadingHistory||"
                       "deletingProject)return;",
                       "履歴を読み込み中はチャットを読み込めません",
                       "プロジェクトを削除中はチャットを読み込めません",
                       ".filter(b=>!b.disabled)}"):
            self.assertIn(marker, handlers)
        self.assertIn('id="stop" disabled title="生成中のみ停止できます"',
                      self.html)
        self.assertIn("$('stop').title='停止を要求中です';",
                      self.js["index-run.js"])

    def test_history_nav_disabled_reasons_and_focus_return(self):
        # 前の発言／次の発言／最新に戻るは遷移中（生成・添付・
        # 読み込み・履歴読込・プロジェクト削除）理由付きで止め、
        # 移動後はフォーカスを履歴ナビへ戻す（タスクAS）。
        history = self.js["index-history.js"]
        for marker in ("function syncHistoryNavButtons(){",
                       "uploading?'添付をアップロード中は履歴を移動できません'",
                       "importingChat?'チャットを読み込み中は履歴を移動できません'",
                       "deletingProject?'プロジェクトを削除中は履歴を移動できません':null;",
                       "['older','前の発言を表示']",
                       "b.title=reason||label;",
                       "syncHistoryNavButtons();\n"
                       "    if(typeof syncProjectButtons==='function')",
                       "async function browseHistory(query,buttonId){",
                       "if(busy||uploading||importingChat||loadingHistory||"
                       "deletingProject)return;",
                       "document.activeElement===document.body",
                       ".find(b=>b&&!b.hidden&&!b.disabled)||$('input');",
                       "target.focus({preventScroll:true});",
                       "$('latest').onclick=()=>browseHistory('','latest');"):
            self.assertIn(marker, history)
        self.assertNotIn("for(const id of ['older','newer','latest'])"
                         "$(id).disabled=busy||loadingHistory;", history)

    def test_new_project_account_disabled_reasons(self):
        # 新規チャット・プロジェクト切替・アカウント操作・添付共有範囲は
        # ハンドラ側で止める条件と見た目をそろえ、理由を title で示す。
        # 作成・切替・アカウント処理の完了が他状態の無効化を上書きしない
        # （タスクAT）。
        history = self.js["index-history.js"]
        for marker in ("let creatingChat=false;",
                       "creatingChat?'新規チャットを作成中です'",
                       "uploading?'添付をアップロード中は新規チャットを"
                       "作成できません'",
                       "typeof switchingProject!=='undefined'",
                       "switching?'プロジェクトを切り替え中です'",
                       "scopeSelect.disabled=!!blockedReason;",
                       "['accountSettings','アカウント設定']",
                       "b.disabled=!!reason||!!b.dataset.accountBusy;",
                       "creatingChat=true;updateSendButton();",
                       "finally{creatingChat=false;updateSendButton();"):
            self.assertIn(marker, history)
        ui = self.js["index-ui.js"]
        for marker in ("$('accountSettings').dataset.accountBusy='1';",
                       "delete $('accountSettings').dataset.accountBusy;",
                       "$('accountUsers').dataset.accountBusy='1';",
                       "delete $('accountUsers').dataset.accountBusy;",
                       "$('accountLogout').dataset.accountBusy='1';",
                       "delete $('accountLogout').dataset.accountBusy;",
                       "switchingProject=false;$('project').disabled=false;"
                       "updateSendButton()}"):
            self.assertIn(marker, ui)
        self.assertNotIn("finally{$('new').disabled=false}", history)

    def test_mode_effort_disabled_while_generating(self):
        # 処理モード・思考設定は送信時に読み取るため、生成中に変えても
        # 実行中の生成には効かない。生成中は理由付きで止め、思考設定は
        # Mellum非対応の理由と完了後に戻し分ける（タスクAU）。
        history = self.js["index-history.js"]
        for marker in ("const modeSelectEl=$('mode');",
                       "modeSelectEl.disabled=busy;",
                       "生成中はモデルを変更できません。",
                       "if(typeof syncEffortAvailability==='function')"
                       "syncEffortAvailability();"):
            self.assertIn(marker, history)
        handlers = self.js["index-handlers.js"]
        for marker in ("const generating=typeof busy!=='undefined'&&busy;",
                       "effortSelect.disabled=noThinking||generating;",
                       "生成中は思考設定を変更できません。",
                       "Mellumは思考（thinking）非対応のため",
                       "String(noThinking||generating)"):
            self.assertIn(marker, handlers)
        self.assertNotIn("effortSelect.disabled=noThinking;", handlers)

    def test_chip_and_modal_busy_reasons(self):
        # 添付チップの取り外しとモーダルの閉じる・保存は、実行中に
        # 無効化するだけでなく理由を title で示し、完了後は対象名／
        # 通常文言へ戻す（タスクAV）。
        history = self.js["index-history.js"]
        for marker in ("function chipRemoveReason(){",
                       "生成中は添付を外せません。",
                       "const chipReason=chipRemoveReason();",
                       "b.title=chipReason||b.getAttribute('aria-label')"):
            self.assertIn(marker, history)
        handlers = self.js["index-handlers.js"]
        for marker in ("b.title=b.disabled?chipRemoveReason():b.ariaLabel;",
                       "資料を操作中は閉じられません。"):
            self.assertIn(marker, handlers)
        ui = self.js["index-ui.js"]
        for marker in ("処理中は閉じられません。完了を待ってください",
                       "submit.title=modalSubmitLabel+'中です。完了を待ってください'",
                       "$('cancelModal').title='閉じる';"):
            self.assertIn(marker, ui)
        self.assertIn('id="cancelModal" title="閉じる"', self.html)

    def test_user_delete_busy_reasons_and_empty_list(self):
        # ユーザー削除中は全行の編集・削除と登録へ理由を title で示し、
        # 失敗時は元の対象名 title へ戻す。空一覧は次アクションを出す
        # （タスクAW）。
        ui = self.js["index-ui.js"]
        for marker in ("x.dataset.userBusyTitle=x.title;",
                       "を削除中です。完了を待ってください",
                       "list.setAttribute('aria-busy','true');",
                       "x.title=x.dataset.userBusyTitle||'';",
                       "delete x.dataset.userBusyTitle",
                       "list.removeAttribute('aria-busy');",
                       "登録済みユーザーはまだいません。",
                       "'新しいユーザーを登録'"):
            self.assertIn(marker, ui)

    def test_send_button_label_and_aria_busy_follow_state(self):
        # 送信ボタンは title だけでなく表示文言と aria-busy も状態に
        # 追随し、完了・空入力では通常文言へ戻る（タスクAX）。
        history = self.js["index-history.js"]
        for marker in ("const sendBusy=busy||uploading||importingChat||"
                       "loadingHistory||deletingProject;",
                       "send.textContent=busy?'生成中…'",
                       "uploading?'添付中…'",
                       "loadingHistory?'履歴読込中…'",
                       ":'送信 ↑';",
                       "if(sendBusy)send.setAttribute('aria-busy','true');"
                       "else send.removeAttribute('aria-busy');"):
            self.assertIn(marker, history)


    def test_account_validation_is_specific_and_focuses_field(self):
        # アカウント設定・ユーザー登録/編集の検証は既定文言任せに
        # せず直し方を示し、aria-invalid の欄へ保存失敗後に戻す
        # （タスクAY）。
        ui = self.js["index-ui.js"]
        for marker in ("function setFieldValidity(el,message)",
                       "el.setCustomValidity(message||'');",
                       "el.setAttribute('aria-invalid','true')",
                       "新しいパスワードは8〜256文字です（現在'",
                       "新しいパスワード（確認）が一致しません。"
                       "確認欄を入力し直してください",
                       "ユーザー名は英数字で開始し、英数字・.・_・-で"
                       "64文字以内にしてください",
                       "パスワードは8〜256文字です（現在'",
                       "querySelector('[aria-invalid=\"true\"]')",
                       "invalid.focus({preventScroll:true})"):
            self.assertIn(marker, ui)
        self.assertIn('dialog input[aria-invalid="true"]', self.css)


    def test_prompt_validation_does_not_return_silently(self):
        # チャット名変更・PDFページ指定の prompt は、取消と
        # 不正入力を区別し、不正入力は理由を示して無言で戻らない
        # （タスクAZ）。
        core = self.js["index-core.js"]
        handlers = self.js["index-handlers.js"]
        self.assertIn("if(title===null)return;", core)
        self.assertIn("チャット名を入力してください（空白のみは使えません）。"
                      "名前はそのままです。", core)
        self.assertIn("if(pageText===null)return;", handlers)
        self.assertIn("PDFページ番号は1以上の整数で入力してください",
                      handlers)
        self.assertIn("資料は添付されていません。", handlers)

    def test_connection_target_missing_is_not_announced_as_applied(self):
        # 開発接続は方式だけ選んで対象未選択の間、送信できない
        # ことを aria-invalid・通知・title で示し、取得中は
        # aria-busy を付ける（タスクBA）。
        ui = self.js["index-ui.js"]
        for marker in ("const targetMissing=method.value!=='none'&&!target.value;",
                       "target.setAttribute('aria-invalid','true');",
                       "else target.removeAttribute('aria-invalid');",
                       "対象プロジェクトを選択してください。未選択の間は送信できません",
                       "area.setAttribute('aria-busy','true')",
                       "else area.removeAttribute('aria-busy')",
                       "対象プロジェクトを選択してください。選択するまで送信できません。",
                       "if($('connectionMethod').value!=='none')$('connectionTarget').focus()",
                       "$('connectionTarget').setAttribute('aria-invalid','true');",
                       "$('connectionTarget').focus();"):
            self.assertIn(marker, ui)
        self.assertIn('#developmentConnection select[aria-invalid="true"]',
                      self.css)
        # 同名の名前変更・空白のコード保存名も無言で戻らない。
        self.assertIn("同じ名前のため変更していません。", self.js["index-core.js"])
        render = self.js["index-render.js"]
        self.assertIn("if(name===null)return;", render)
        self.assertIn("ファイル名を入力してください（空白のみは使えません）。"
                      "コードは保存されていません。", render)


    def test_account_menu_all_entries_disabled_while_busy(self):
        # アカウントメニューの全入口（システム設定・ルール・GPU含む）は
        # 生成・添付中は理由付きで止め、ハンドラ側でも止める。
        # 従来は3件だけ押せて、遷移で下書きが消えたりGPU計測が
        # 生成と競合したりした（タスクBB）。
        history = self.js["index-history.js"]
        for marker in ("['accountSystem','システム設定（他PC設定）']",
                       "['rules','グローバルルール']",
                       "['gpuInfo','GPU計測']"):
            self.assertIn(marker, history)
        ui = self.js["index-ui.js"]
        self.assertIn("$('rules').onclick=async()=>{if(busy||uploading||"
                      "$('rules').disabled)return;", ui)
        self.assertIn("$('accountSystem').onclick=()=>{if(busy||uploading||"
                      "$('accountSystem').disabled)return;", ui)
        self.assertIn("$('gpuInfo').onclick=async()=>{if(busy||uploading||"
                      "$('gpuInfo').disabled)return;",
                      self.js["index-handlers.js"])

    def test_code_copy_download_failure_feedback(self):
        # コードのコピー失敗は理由を出し、保存は不正なファイル名と
        # 保存自体の失敗を無言・例外のままにせず、成功も示す
        # （タスクBC）。
        render = self.js["index-render.js"]
        for marker in ("catch(e){alert('コピーできませんでした: '",
                       "コードを選択して手動でコピーしてください。",
                       "if(/[\\\\/:*?\"<>|]/.test(fileName))",
                       "ファイル名に使えない文字",
                       "d.textContent='保存済み';",
                       "コードを保存できませんでした: ",
                       "ファイル名を変えてもう一度押してください。"):
            self.assertIn(marker, render)

    def test_completed_run_refresh_failure_is_not_unsaved(self):
        # 回答保存後の一覧更新失敗を「未保存の可能性あり」と誤表示し、
        # 入力文を戻して二重送信させない（タスクBD）。
        run = self.js["index-run.js"]
        for marker in ("let completed=false;",
                       "completed=true;",
                       "回答は保存済みです。チャット一覧を更新できませんでした: ",
                       "再送信は不要です。ページを再読み込みするか、"
                       "検索欄を操作して一覧を更新してください。",
                       "回答は保存済みです。表示の後処理に失敗しました: ",
                       "if(text&&!completed&&!stopRequested&&"
                       "!$('input').value)$('input').value=text;"):
            self.assertIn(marker, run)
        # 一覧更新は成功経路の内側で個別に受ける（外側catchへ落とさない）。
        self.assertIn("try{await refresh()}catch(err){", run)
        self.assertNotIn("attached=[];drawChips();\n        await refresh();",
                         run)

    def test_chat_job_poll_failures_are_not_silent_forever(self):
        # 完了通知ポーリングが無言で失敗し続けず、3回連続で一度だけ
        # 知らせ、復旧も知らせる（タスクBD）。
        run = self.js["index-run.js"]
        for marker in ("chatJobPollFailures++;",
                       "if(chatJobPollFailures>=3&&"
                       "!chatJobPollFailureNotified){",
                       "完了通知を取得できていません（",
                       "ログイン期限切れの場合は再ログインしてください。",
                       "完了通知の取得が復旧しました。",
                       "chatJobPollFailures=0;"
                       "chatJobPollFailureNotified=false;"):
            self.assertIn(marker, run)
        self.assertNotIn("}catch{return}  // 通信失敗は次回ポーリングで"
                         "再試行し、通知を落とさない", run)


    def test_stop_without_run_id_is_not_reported_as_stopped(self):
        # 生成ランのIDを確認できないまま監視だけ止めると、サーバ側で
        # 生成が続いていても「停止しました」と誤表示する。停止要求を
        # 送れていないものとして案内へ回す（タスクBE）。
        run = self.js["index-run.js"]
        for marker in ("if(!id)throw Error('生成ランのIDを"
                       "確認できませんでした');",
                       "await api('/api/chat/runs/'+id,{method:'DELETE'});",
                       "停止要求を送れませんでした: "):
            self.assertIn(marker, run)
        self.assertNotIn("if(id)await api('/api/chat/runs/'+id,"
                         "{method:'DELETE'});", run)


    def test_ssh_connection_notice_explains_instruction_autoload(self):
        # SSH選択時は、送信ごとにルート指示書を自動取得し確認できない
        # ターンは中断する前提を選択直後と一覧再取得後に示す。
        # 復元できなかった接続先の警告は適用案内で上書きしない（タスクBF）。
        ui = self.js["index-ui.js"]
        for marker in ("function developmentConnectionNotice(method,target){",
                       "if(method==='ssh')",
                       "のルート指示書を自動取得し、確認できない場合は"
                       "そのターンを中断します。",
                       "$('connectionNotice').textContent="
                       "developmentConnectionNotice(method,target);",
                       "if(!$('connectionNotice').textContent."
                       "startsWith('以前の接続先'))"):
            self.assertIn(marker, ui)

    def test_ide_action_and_record_failure_give_next_action(self):
        # VS Code連携の操作失敗は生エラーだけにせず、操作名と再試行
        # 方法を示して role=status で読み上げられるようにする。
        # 保存チェックの失敗は元に戻したことも示す（タスクBG）。
        handlers = self.js["index-handlers.js"]
        for marker in ("done.setAttribute('role','status');",
                       "done.textContent='「'+text+'」を"
                       "実行できませんでした: '+e.message+"
                       "'。もう一度押して再試行してください。'",
                       "チェックは元に戻しました。"
                       "もう一度操作して再試行してください。"):
            self.assertIn(marker, handlers)
        self.assertNotIn("done.textContent=e.message", handlers)

    def test_modal_save_failure_names_screen_and_keeps_input(self):
        # モーダル保存失敗は生エラーだけにせず、対象画面名・理由・
        # 入力が残ること・再保存方法を示し、確認取消は失敗と区別する。
        # 検証で止まった欄が無ければエラー文へフォーカスを移す
        # （タスクBH）。
        ui = self.js["index-ui.js"]
        for marker in ("feedback.tabIndex=-1;",
                       "const reason=(err.message||'原因不明のエラー')"
                       ".replace(/。$/,'');",
                       "reason.endsWith('取り消しました')",
                       "'「'+modalBaseTitle+'」を保存できませんでした: '",
                       "入力内容は残っています。内容を確認して、"
                       "もう一度「保存」を押してください。",
                       "else feedback.focus({preventScroll:true})"):
            self.assertIn(marker, ui)
        self.assertNotIn("feedback.textContent=err.message||"
                         "'保存できませんでした。'", ui)

    def test_chat_search_failure_explains_stale_and_retry(self):
        # 検索失敗は直前結果の有無を区別し、検索語と一致しない
        # 可能性と次アクションを示す（タスクBI）。
        core = self.js["index-core.js"]
        for marker in ("let chatSearchTimer=null,chatSearchTicket=0,"
                       "chatListLoaded=false;",
                       "allChats=rows;chatListLoaded=true;drawChatList();",
                       "表示中の一覧は直前の結果で、検索語とは"
                       "一致しない場合があります。",
                       "一覧はまだ表示できていません。",
                       "接続とログイン状態を確認して、検索語を編集するか"
                       "ページを再読み込みしてください。"):
            self.assertIn(marker, core)
        self.assertEqual(core.count("chatListLoaded=true"), 2)
        self.assertNotIn("（表示中の一覧は直前の結果です）", core)


    def test_chat_open_failure_distinguishes_stage(self):
        # 履歴表示・一覧更新・再接続の失敗を「開けませんでした」で
        # 一括りにせず、表示済みの範囲と再送信不要を示す（タスクBJ）。
        history = self.js["index-history.js"]
        for marker in ("let stage='履歴';",
                       "stage='一覧';await refresh();"
                       "stage='再接続';await resumeRun(id)",
                       "履歴は表示できていません。接続とログイン状態を"
                       "確認して、一覧から選び直してください。",
                       "チャットの履歴は表示しましたが、一覧を"
                       "更新できませんでした: ",
                       "チャットを選び直す必要はありません。",
                       "生成中回答への再接続に失敗しました: ",
                       "再送信せず、チャットを開き直して"
                       "確認してください。"):
            self.assertIn(marker, history)
        self.assertNotIn(
            "try{await showHistory();await refresh();"
            "await resumeRun(id)}catch(err)", history)

    def test_files_delete_reopen_failure_distinguishes_stage(self):
        # 資料削除後の一覧再表示失敗を削除失敗と取り違えさせない
        # （タスクBK）。
        handlers = self.js["index-handlers.js"]
        for marker in ("let filesReopenAfterDelete=null;",
                       "filesReopenAfterDelete={name:f.name,chatId};",
                       "の削除は完了しましたが、一覧を再表示"
                       "できませんでした: ",
                       "削除を押し直す必要はありません。",
                       "「資料」をもう一度押して確認してください。"):
            self.assertIn(marker, handlers)

    def test_connection_targets_failure_explains_reason_and_next(self):
        # 接続先一覧の取得失敗は理由と、対象が選べない状態、
        # チャットのみで送る手順を示す（タスクBL）。
        ui = self.js["index-ui.js"]
        for marker in ("接続先一覧を取得できませんでした: '+err.message+",
                       "ローカル／SSHの対象は選べません。",
                       "接続とログイン・開発権限を確認して"
                       "ページを再読み込みしてください。",
                       "接続方式を「チャットのみ（接続なし）」へ"
                       "選び直してください。"):
            self.assertIn(marker, ui)
        self.assertNotIn("接続先一覧を取得できません。再読み込みするか"
                         "チャットのみを選択してください。", ui)

    def test_init_list_failure_explains_what_is_missing(self):
        # 初期表示の一覧取得失敗は生エラーだけにせず、何が表示
        # できていないかと再読み込み手順を示す（タスクBN）。
        ui = self.js["index-ui.js"]
        for marker in ("$('status').textContent="
                       "'一覧を取得できませんでした';",
                       "'プロジェクト・チャット一覧を"
                       "取得できませんでした: '+e.message+",
                       "接続とログインを確認して、"
                       "ページを再読み込みしてください。"):
            self.assertIn(marker, ui)
        self.assertNotIn("$('status').textContent=e.status===401?"
                         "'認証が必要':e.message;", ui)

    def test_user_delete_reopen_failure_distinguishes_stage(self):
        # ユーザー削除後の一覧再表示失敗を削除失敗と取り違えさせず、
        # 成功時は削除完了を通知する（タスクBO）。
        ui = self.js["index-ui.js"]
        for marker in ("async function openAccountUsers(deletedName='',savedName=''){",
                       "の削除は完了しましたが、ユーザー一覧を再表示"
                       "できませんでした: ",
                       "削除を押し直す必要はありません。",
                       "「ユーザー管理」をもう一度開いてください。",
                       "if(await openAccountUsers(u.username))"
                       "$('accountNotice').textContent="
                       "'ユーザー「'+u.username+'」を削除しました。'"):
            self.assertIn(marker, ui)


    def test_error_fallback_and_direct_fetch_are_japanese(self):
        # detailが無い403/404/409を「通信エラー」だけにせず確認先を
        # 示し、api()を通らない直接fetchの通信断も生の英語で出さない
        # （タスクBP）。
        core = self.js["index-core.js"]
        for marker in ("response.status===403?'この操作を行う権限が"
                       "ありません。",
                       "response.status===404?'対象が見つかりませんでした。",
                       "response.status===409?'ほかの操作と競合しました。",
                       "async function directFetch(url,opts){try{return "
                       "await fetch(url,opts)}catch(e){throw "
                       "networkError(e)}}"):
            self.assertIn(marker, core)
        for name in ("index-handlers.js", "index-render.js",
                     "index-ui.js"):
            self.assertIn("await directFetch(", self.js[name], name)
            self.assertNotIn("await fetch(", self.js[name], name)

    def test_chat_rename_delete_and_user_save_restore_focus(self):
        # 名前変更・削除の成功後は一覧再描画で押したボタンが消え、
        # フォーカスが body へ落ちていた。同じチャット（削除時は
        # 残った先頭）へ移す。ユーザー編集・登録の保存後は削除時と
        # 同様に一覧へ戻り、対象行へフォーカスを移し、再表示失敗は
        # 保存失敗と区別する（タスクBQ）。
        core = self.js["index-core.js"]
        for marker in ("function focusChatListButton(chatId,action){",
                       "const hadFocus=document.activeElement===ren;",
                       "if(hadFocus)focusChatListButton(x.id,'rename')",
                       "const hadFocus=document.activeElement===del;",
                       "if(hadFocus)focusChatListButton(null,'open')"):
            self.assertIn(marker, core)
        ui = self.js["index-ui.js"]
        for marker in ("let afterClose=null;",
                       "if(typeof result==='function')afterClose=result;",
                       "if(afterClose)afterClose();",
                       "async function openAccountUsers(deletedName='',"
                       "savedName=''){",
                       "の保存は完了しましたが、ユーザー一覧を再表示"
                       "できませんでした: ",
                       "保存を押し直す必要はありません。",
                       "return async()=>{if(await openAccountUsers('',"
                       "savedName))",
                       "'ユーザー「'+savedName+'」を保存しました。'"):
            self.assertIn(marker, ui)

    def test_files_and_summary_reject_broken_responses(self):
        # 資料一覧・要約の応答が壊れていると、生の英語エラーや
        # 空欄表示のまま保存して長期記憶を消す事故になるため、
        # 開く前に理由付きで止める（タスクBR）。
        handlers = self.js["index-handlers.js"]
        for marker in ("!Array.isArray(rows)||rows.some(f=>!f||"
                       "typeof f!=='object'||f.id==null||"
                       "typeof f.name!=='string'||",
                       "一覧の応答を読み取れませんでした",
                       "資料一覧の応答を読み取れませんでした",
                       "if(!r||typeof r.content!=='string'||",
                       "チャット要約の応答を読み取れませんでした",
                       "if(!x||typeof x.content!=='string'||",
                       "'要約更新の応答を読み取れませんでした')"):
            self.assertIn(marker, handlers)

    def test_lists_rules_and_links_reject_broken_responses(self):
        # チャット・プロジェクト一覧の応答が壊れていると、状態へ
        # 入れた後に生の英語エラーになり壊れた値が残る。グローバル
        # ルールは空欄で開いて保存すると消せてしまい、関連参照は
        # 無言で開かなかったため、開く前に理由付きで止める（BS）。
        core = self.js["index-core.js"]
        for marker in ("function validChatRows(rows){",
                       "!Array.isArray(rows)||rows.some(x=>!x||"
                       "typeof x!=='object'",
                       "x.id==null||typeof x.title!=='string')",
                       "チャット一覧の応答を読み取れませんでした",
                       "const rows=validChatRows(await api(chatListUrl()));"):
            self.assertIn(marker, core)
        self.assertEqual(
            core.count("validChatRows(await api(chatListUrl()))"), 2)
        ui = self.js["index-ui.js"]
        for marker in ("const rows=await api('/api/projects');",
                       "p.id==null||typeof p.name!=='string')",
                       "プロジェクト一覧の応答を読み取れませんでした",
                       "projects=rows;",
                       "if(!p||typeof p.rules!=='string')throw Error("
                       "'グローバルルールの応答を読み取れませんでした。"
                       "ルールは変更していません')",
                       "if(!Array.isArray(ids)){alert("
                       "'関連チャット参照の応答を読み取れませんでした。"):
            self.assertIn(marker, ui)
        self.assertNotIn("projects=await api('/api/projects');", ui)

    def test_attachment_upload_and_page_image_reject_broken(self):
        # 添付・ページ画像化の応答が壊れていると、壊れた値が
        # attached に入ってチップ描画や送信で落ちたり、生の構文
        # エラーだけが出たりした。入れる前に検証し、保存だけ
        # 完了している可能性と確認手順を示す（タスクBT）。
        handlers = self.js["index-handlers.js"]
        for marker in ("function validAttachment(x){",
                       "x.id!=null&&typeof x.name==='string'",
                       "let uploaded;try{uploaded=await r.json()}catch{",
                       "if(!validAttachment(uploaded))throw Error(",
                       "'添付の応答を読み取れませんでした。保存だけ"
                       "完了している可能性があるため、再添付する前に"
                       "「資料」で同名ファイルがあるか確認してください。'",
                       "attached.push(uploaded);done++;drawChips();",
                       "if(!validAttachment(x)){alert(",
                       "ページ画像化の応答を読み取れませんでした。"
                       "添付だけ完了している可能性があるため"):
            self.assertIn(marker, handlers)
        self.assertNotIn("attached.push(await r.json())", handlers)
        self.assertNotIn("body:JSON.stringify({page})});"
                         "attached.push(x);", handlers)

    def test_history_status_and_create_reject_broken(self):
        # 履歴ページの応答が壊れていると生の英語エラーや壊れた
        # older/newer での誤動作になり、接続状態の応答が壊れて
        # いると「Ollama 未接続」と誤表示した。新規チャット作成の
        # 応答が壊れていると undefined のチャットを開こうとして
        # 空チャットだけ増えた。表示・状態を書き換える前に検証
        # する（タスクBU）。
        history = self.js["index-history.js"]
        for marker in ("!Array.isArray(page.messages)",
                       "typeof (m.role==='assistant'?m.html:m.content)"
                       "!=='string'",
                       "Number.isFinite(page.older)",
                       "Number.isFinite(page.newer)",
                       "履歴の応答を読み取れませんでした",
                       "typeof s.online!=='boolean'",
                       "接続状態の応答を読み取れませんでした",
                       "x.id==null||x.id===''",
                       "新規チャットの応答を読み取れませんでした。"
                       "チャットだけ作成されている可能性があるため、"
                       "押し直す前に一覧で確認してください"):
            self.assertIn(marker, history)
        self.assertLess(history.index("履歴の応答を読み取れませんでした"),
                        history.index("clearMessages();"))
        self.assertNotIn("let s=await api('/api/status');\n"
                         "        statusCheckFailed=false;", history)
        run = self.js["index-run.js"]
        for marker in ("created.id==null||created.id===''",
                       "新規チャットの応答を読み取れませんでした。"
                       "チャットだけ作成されている可能性があるため、"
                       "再送信する前に一覧で確認してください",
                       "current=created.id;"):
            self.assertIn(marker, run)
        self.assertNotIn("current=(await api('/api/chats'", run)


    def test_import_users_login_code_reject_broken(self):
        # チャット読み込みの応答が壊れていると undefined の
        # チャットを開こうとして警告も失い、再読み込みで重複した。
        # ユーザー一覧の応答が壊れていると「まだいません」と
        # 誤表示し、ログインコードは生の英語エラーになった。
        # 表示・状態を書き換える前に検証する（タスクBV）。
        handlers = self.js["index-handlers.js"]
        for marker in ("importedMaybe=true;",
                       "x.id==null||x.id===''",
                       "Array.isArray(x.warnings)",
                       "チャット読み込みの応答を読み取れませんでした",
                       "読み込みだけ完了している可能性があります",
                       "再読み込みする前に一覧で"):
            self.assertIn(marker, handlers)
        self.assertLess(handlers.index("チャット読み込みの応答を"
                                       "読み取れませんでした"),
                        handlers.index("await load(x.id)"))
        ui = self.js["index-ui.js"]
        for marker in ("!Array.isArray(data.users)",
                       "typeof u.username!=='string'",
                       "!Array.isArray(data.roles)",
                       "ユーザー一覧の応答を読み取れませんでした",
                       "typeof r.code!=='string'",
                       "!Number.isFinite(r.expires)",
                       "ログインコードの応答を読み取れませんでした"):
            self.assertIn(marker, ui)
        self.assertNotIn("(data.users||[])", ui)
        self.assertNotIn("(data.roles||[])", ui)
        self.assertLess(ui.index("ユーザー一覧の応答を"
                                 "読み取れませんでした"),
                        ui.index("for(const u of data.users){"))
        self.assertLess(ui.index("ログインコードの応答を"
                                 "読み取れませんでした"),
                        ui.index("r.code.slice(0,4)"))

    def test_render_ide_gpu_reject_broken(self):
        # 描画応答の html が無いと回答が "undefined" に置き換わり、
        # IDE情報・GPU計測の応答が壊れていると undefined 表示や
        # 生の英語エラーになった。表示前に検証する（タスクBW）。
        render = self.js["index-render.js"]
        for marker in ("typeof result.html!=='string'",
                       "描画の応答を読み取れませんでした",
                       "}catch{el.textContent=raw}"):
            self.assertIn(marker, render)
        self.assertLess(render.index("描画の応答を読み取れませんでした"),
                        render.index("applyHtml(el,result.html);"))
        handlers = self.js["index-handlers.js"]
        for marker in ("typeof x.title!=='string'",
                       "typeof x.record!=='boolean'",
                       "VS Code（Continue）連携の応答を"
                       "読み取れませんでした",
                       "ルールファイルの応答を読み取れませんでした",
                       "GPU情報の応答を読み取れませんでした",
                       "typeof result.model!=='string'",
                       "実測プローブの応答を読み取れませんでした",
                       "測定だけ完了している可能性があるため"):
            self.assertIn(marker, handlers)
        self.assertLess(handlers.index("VS Code（Continue）連携の応答を"
                                       "読み取れませんでした"),
                        handlers.index("record.checked=x.record"))
        self.assertLess(handlers.index("実測プローブの応答を"
                                       "読み取れませんでした"),
                        handlers.index("benchmarkSummaryText(result)"))

    def test_project_save_reject_broken(self):
        # プロジェクト保存の応答が壊れていると新規作成で undefined の
        # プロジェクトへ切り替えて表示中のチャットを閉じてしまった。
        # 切り替える前に検証する（タスクBX）。
        ui = self.js["index-ui.js"]
        for marker in ("!p&&(x.id==null||x.id==='')",
                       "プロジェクト保存の応答を読み取れませんでした",
                       "保存だけ完了している可能性があるため",
                       "再保存する前にページを再読み込みして"):
            self.assertIn(marker, ui)
        self.assertLess(ui.index("プロジェクト保存の応答を"
                                 "読み取れませんでした"),
                        ui.index("else{resetChat();projectId=x.id;"))

    def test_poll_and_targets_reject_broken(self):
        # 完了通知ポーリングの応答が壊れていると例外が無言で
        # 繰り返されたり成功扱いで復旧通知が出て監視対象が残り、
        # 接続先一覧の応答が壊れていると生の英語エラーや欄の
        # 無言消去で権限不足と区別できなかった（タスクBY）。
        run = self.js["index-run.js"]
        for marker in ("watchedChatJobs.size&&!Array.isArray(data.jobs)",
                       "watchedChatTests.size&&!Array.isArray(data.test_runs)",
                       "watchedChatExecutions.size&&"
                       "!Array.isArray(data.executions)",
                       "typeof j.id!=='string'",
                       "typeof r.test_run_id!=='string'",
                       "typeof r.execution_id!=='string'",
                       "完了通知の応答を読み取れませんでした"):
            self.assertIn(marker, run)
        self.assertLess(run.index("完了通知の応答を読み取れませんでした"),
                        run.index("完了通知の取得が復旧しました"))
        ui = self.js["index-ui.js"]
        for marker in ("typeof data.can_develop!=='boolean'",
                       "!Array.isArray(data.local)",
                       "!Array.isArray(data.ssh)",
                       "接続先一覧の応答を読み取れませんでした"):
            self.assertIn(marker, ui)
        self.assertLess(ui.index("接続先一覧の応答を読み取れませんでした"),
                        ui.index("if(!data.can_develop)"))

    def test_account_me_reject_broken(self):
        # 主体情報の応答が壊れていると username 等が
        # [object Object] や undefined で表示され、権限表示も
        # 当てにならなかった。表示前に検証する（タスクBZ）。
        ui = self.js["index-ui.js"]
        for marker in ("const validAccountMe=me=>",
                       "typeof me.kind==='string'",
                       "typeof me.role==='string'",
                       "me.categories.every(k=>typeof k==='string')",
                       "if(!validAccountMe(me))throw Error("
                       "'アカウント情報の応答を"
                       "読み取れませんでした')",
                       "アカウント情報を取得できません: '+e.message+"
                       "'。接続とログインを確認して、"
                       "ページを再読み込みしてください。"):
            self.assertIn(marker, ui)
        self.assertLess(ui.index("アカウント情報の応答を"
                                 "読み取れませんでした"),
                        ui.index("renderAccount(me);return me"))


    def test_files_and_summary_reject_broken_fields(self):
        # 資料行の範囲・種別・文字数や要約済みIDが壊れていると
        # undefined / [object Object] 表示になり削除可否も誤る
        # ため、描画前に検証する（タスクCA）。
        handlers = self.js["index-handlers.js"]
        for marker in ("typeof f.scope!=='string'",
                       "typeof f.kind!=='string'",
                       "f.chat_id==null",
                       "!Number.isFinite(f.indexed_chars)",
                       "typeof f.possibly_truncated!=='boolean'",
                       "!Number.isFinite(r.through_id)",
                       "!Number.isFinite(x.through_id)"):
            self.assertIn(marker, handlers)
        self.assertLess(handlers.index("typeof f.scope!=='string'"),
                        handlers.index("for(let f of rows)"))
        self.assertLess(handlers.index("!Number.isFinite(r.through_id)"),
                        handlers.index("要約済み発言ID: '+r.through_id"))

    def test_downloads_reject_empty_response(self):
        # 空の成功応答を保存すると空ファイルを「ダウンロード
        # しました」と誤表示し、書き出しではモーダルも閉じた。
        # ファイル名の符号化が壊れると生の英語エラーになった
        # ため、保存前に確かめる（タスクCB）。
        render = self.js["index-render.js"]
        handlers = self.js["index-handlers.js"]
        for marker in ("if(!blob.size)throw Error("
                       "'ダウンロードする内容が空でした。",
                       "saveBlob(blob,name)"):
            self.assertIn(marker, render)
        self.assertLess(render.index("if(!blob.size)"),
                        render.rindex("saveBlob(blob,name)"))
        for marker in ("if(!blob.size)throw Error('書き出し内容が"
                       "空でした。",
                       "try{fileName=decodeURIComponent(star[1])"
                       "||fileName}catch{}",
                       "saveBlob(blob,fileName)"):
            self.assertIn(marker, handlers)
        self.assertNotIn("saveBlob(await r.blob(),star?", handlers)
        self.assertLess(handlers.index("if(!blob.size)"),
                        handlers.index("saveBlob(blob,fileName)"))

    def test_login_partial_input_and_permission_notice(self):
        # ユーザー名だけ／パスワードだけの入力はサーバーへ送るか
        # 黙って無視され、不足欄が分からなかった。権限で隠れる
        # 入口も理由が無かったため、不足欄と表示されない範囲を
        # 示す（タスクCC）。
        ui = self.js["index-ui.js"]
        for marker in ("if(username&&!passInput.value)",
                       "passInput.setAttribute('aria-invalid','true')",
                       "ユーザーログインにはユーザー名と"
                       "パスワードの両方が必要です",
                       "if(!username&&passInput.value)",
                       "userInput.setAttribute('aria-invalid','true')",
                       "パスワードだけではログインできません",
                       "input.setAttribute('aria-invalid','true');"
                       "throw Error('APIキーか、ユーザー名と"
                       "パスワードを入力してください。')",
                       "const permissionNotice="
                       "individual&&me.role==='chat'",
                       "チャット利用者のため、開発接続・"
                       "システム設定・ユーザー管理は表示されません",
                       "共有キー接続のため、システム設定・"
                       "ユーザー管理は表示されません"):
            self.assertIn(marker, ui)
        self.assertLess(ui.index("if(username&&!passInput.value)"),
                        ui.index("'/api/auth/login'"))
        self.assertLess(ui.index("const permissionNotice="),
                        ui.index("$('accountNotice').textContent="
                                 "notice||"))


if __name__ == '__main__':
    unittest.main()
