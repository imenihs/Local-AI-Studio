"""外部開発画面の失敗時の表示・入力の検査・壊れた応答の扱い。"""
import unittest
from pathlib import Path
from tests.static_text import read_static

ROOT = Path(__file__).resolve().parents[1] / 'static'


class RemoteFailureUXTest(unittest.TestCase):
    def test_backup_failure_names_destination_and_next_step(self):
        # バックアップ失敗時は保存先と確認手順を示し、保存先が
        # 読めない状態は「未指定」と取り違えない（タスクAW）。
        js = read_static("remote.js")
        for marker in ('let backupDestination = "";',
                       'backupDestination = s.destination || "";',
                       '保存先は指定済みです。接続と読み取り権限を',
                       'const lastFailureNote = s.last_run && !s.last_run.ok',
                       '直近のバックアップは失敗しています。保存先「',
                       'の空き容量・書き込み権限・接続を',
                       '"\\n\\n保存先: " + backupDestination +'):
            self.assertIn(marker, js)

    def test_probe_failure_names_target_and_next_step(self):
        # SSH／エージェント接続確認の失敗は対象名と未成立・未投入、
        # 次アクションを示し、元のエラー文言も残す（タスクAX）。
        js = read_static("remote.js")
        for marker in ('"SSH接続確認に失敗しました（対象: " + target + "）: "',
                       '接続は成立していません。登録内容',
                       'もう一度「接続を確認」を押してください',
                       '"エージェント接続確認に失敗しました（対象: " + agentId',
                       'probeジョブは投入されていません。',
                       '登録が失効していないかを確認してから'):
            self.assertIn(marker, js)

    def test_settings_list_buttons_show_busy_reason(self):
        # 一覧行の編集・削除・名前変更・失効は、保存・破棄・登録・
        # エージェント操作中は理由付きで止め、完了後は対象名へ戻す。
        # 他エージェント操作中の復旧で再有効化しない（タスクAY）。
        js = read_static("remote-settings.js")
        for marker in ('"[data-ssh-edit],[data-ssh-del],[data-gh-edit],'
                       '[data-gh-del],"',
                       'b.title = busyReason || '
                       'b.getAttribute("aria-label") || "";',
                       '!busyAgents.size) {',
                       'x.title = x.getAttribute("aria-label") || "";'):
            self.assertIn(marker, js)
        # 再描画直後も同期する（renderSettings / renderSettingsAgents）。
        self.assertGreaterEqual(js.count('refreshDirty();'), 3)

    def test_settings_form_validation_marks_and_focuses_field(self):
        # 登録フォームの検証は対象欄へ aria-invalid とフォーカスを
        # 付け、入力し直すと解除する。数値欄は範囲外・非整数を
        # 送信前に止め、NaN が null になって汎用エラーになる
        # 経路を塞ぐ（タスクAZ）。
        js = read_static("remote-settings.js")
        for marker in ('function markFieldInvalid(el) {',
                       'el.setAttribute("aria-invalid", "true");',
                       'el.removeAttribute("aria-invalid");',
                       'function requireIntField(id, label, min, max, fallback) {',
                       'requireIntField("set-ssh-port", "SSHポート", 1, 65535, 22)',
                       '"set-ssh-retention", "worktree保持日数", 1, 3650, null',
                       '"set-agent-lease", "エージェントのリース秒数", 10, 3600, 120',
                       '"set-audit-retention", "監査ログ保持日数", 1, 3650, 14',
                       '"set-worktree-retention", "worktree保持日数", 1, 3650, 7',
                       'markFieldInvalid(nameEl);',
                       'markFieldInvalid(cmdEl);',
                       'markFieldInvalid(!name ? nameEl : pathEl);',
                       'markFieldInvalid($("set-agent-name"));',
                       'markFieldInvalid($("set-agent-server-url"));',
                       'markFieldInvalid($("set-ssh-name"));',
                       'markFieldInvalid($("set-gh-name"));'):
            self.assertIn(marker, js)
        # 数値検証は currentRemote を書き換える前に済ませる。
        self.assertLess(js.index('leaseSeconds = requireIntField('),
                        js.index('currentRemote.allow_ssh ='))
        # NaN をそのまま送る旧経路が残っていないこと。
        for stale in ('Number($("set-ssh-port").value',
                      'Number($("set-agent-lease").value',
                      'Number($("set-audit-retention").value',
                      'Number($("set-worktree-retention").value'):
            self.assertNotIn(stale, js)

    def test_agent_rename_prompt_and_empty_states_give_next_action(self):
        # エージェント名前変更の prompt は空白・同名を取消と区別し、
        # 読み取り専用一覧とモデル一覧の空状態は次アクションを示す
        # （タスクBA）。
        settings = read_static("remote-settings.js")
        remote = read_static("remote.js")
        self.assertIn('if (name === null) return;', settings)
        self.assertIn('エージェント名を入力してください（空白のみは使えません）。'
                      '名前は変更されていません。', settings)
        self.assertIn('同じ名前のため変更していません。', settings)
        self.assertNotIn('!name.trim() || name.trim() === b.dataset.agentName',
                         settings)
        for js in (settings, remote):
            self.assertIn('登録なし。現在の権限では登録できません。'
                          '設定変更は許可ネットワーク', js)
            self.assertNotIn('|| "登録なし")', js)
        self.assertIn('config.json の models（別名→モデル名）に定義してから'
                      '「一覧を再読み込み」を押してください。', remote)

    def test_settings_save_discard_load_show_busy_state(self):
        # 設定の保存・破棄・読込中は結果欄／状態表示へ進行中表示と
        # aria-busy を出し、完了（失敗含む）で必ず外す。前回の結果が
        # 残ったまま無効化だけされる状態にしない（タスクBB）。
        js = read_static("remote-settings.js")
        for marker in ('$("settings-body").setAttribute("aria-busy", "true");',
                       '$("settings-body").removeAttribute("aria-busy");',
                       'show("settings-result", "設定を保存中です…");',
                       'show("settings-result", "未保存の変更を破棄し、'
                       '保存済み設定を読み込み中です…");'):
            self.assertIn(marker, js)
        self.assertEqual(
            js.count('$("settings-result").setAttribute("aria-busy", "true");'), 2)
        self.assertEqual(
            js.count('$("settings-result").removeAttribute("aria-busy");'), 2)
        # 読込の aria-busy は後発取得の表示を消さないよう世代で守る。
        self.assertIn('if (ticket === settingsLoadTicket)\n'
                      '      $("settings-body").removeAttribute("aria-busy");', js)

    def test_model_load_and_update_failure_display(self):
        # モデル一覧の初回取得失敗で「読み込み中…」を残さず、再読込
        # 失敗では表示中が前回取得分と明示する。更新の例外でも進捗を
        # 「失敗」で閉じ、失敗結果には次アクションを添える（タスクBC）。
        js = read_static("remote.js")
        for marker in ('モデル一覧を取得できませんでした。',
                       'function showModelsLoadError(e) {',
                       '表示中の一覧は前回取得したままです。',
                       'loadModels(false).catch(showModelsLoadError);',
                       '.catch(showModelsLoadError);',
                       '$("models-progress-text").textContent = "失敗";',
                       '次にやること: 下の一覧で現在のdigestを確認し、'):
            self.assertIn(marker, js)

    def test_agent_last_seen_shows_relative_age(self):
        # 最終通信は絶対時刻だけでなく、サーバー算出の stale_seconds
        # による相対表示（約N分前等）で鮮度が一目で分かる（タスクBD）。
        js = read_static("remote.js")
        for marker in ('function agentAgeText(seconds) {',
                       'return "約" + Math.floor(seconds / 60) + "分前";',
                       'return "約" + Math.floor(seconds / 86400) + "日前";',
                       'Number.isFinite(a.stale_seconds) ? a.stale_seconds',
                       'return age ? when + "（" + age + "）" : when;'):
            self.assertIn(marker, js)
        # 設定側の一覧も同じ関数を使うため、両表で鮮度表示がそろう。
        settings = read_static("remote-settings.js")
        self.assertIn('esc(agentLastSeen(a))', settings)

    def test_audit_search_failure_explains_stale_list_and_retry(self):
        # 監査ログ検索の失敗は生エラーだけにせず、表示中が前回検索分
        # か初回未表示かと、権限確認・再検索の次アクションを示す
        # （タスクBE）。
        js = read_static("remote.js")
        for marker in ('監査ログを検索できませんでした: ',
                       '表示中の一覧は前回検索したままです。',
                       '一覧はまだ表示できていません。',
                       'admin権限と接続を確認して、「検索」を'
                       'もう一度押してください。',
                       'const hasRows = $("audit-entries")'
                       '.textContent.trim() !== "";'):
            self.assertIn(marker, js)

    def test_backup_load_failure_explains_stale_status_and_retry(self):
        # バックアップ状態の取得失敗は生エラーだけにせず、表示中が
        # 前回取得分か初回未表示かと、権限確認・再読込を示す。
        # 再読込・hash遷移・初回表示の全経路で同じ案内にする（タスクBF）。
        js = read_static("remote.js")
        for marker in ('let backupLoaded = false;',
                       'backupLoaded = true;',
                       'function showBackupLoadError(e) {',
                       'バックアップ状態を取得できませんでした: ',
                       '表示中の状態は前回取得したままで、'
                       '最新とは限りません。',
                       '状態はまだ表示できていません。',
                       'admin権限と接続を確認して、'
                       '「状態を再読み込み」を',
                       'catch (e) { showBackupLoadError(e); }',
                       'loadBackup().catch(showBackupLoadError);'):
            self.assertIn(marker, js)
        # 状態取得経路に生エラーだけの表示を残さない（作成失敗経路は
        # 保存先・再確認手順を後段で添えるため対象外）。
        self.assertNotIn('loadBackup().catch((e) => '
                         'showError("backup-result", e))', js)

    def test_agent_bundle_inputs_validated_before_registration(self):
        # 配置バンドルの作業名・絶対パス・サーバーURLはサーバー側と
        # 同じ規則で登録確認前に止め、英語の汎用エラーで返されない
        # ようにする（タスクBG）。
        js = read_static("remote-settings.js")
        for marker in ('/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)',
                       '作業名は英数字で始まる64文字以内',
                       'markFieldInvalid(pathEl);',
                       '対象PC上の絶対パスを入力してください',
                       'path.split(',
                       '.includes("..")',
                       'サーバーURLは https:// で始まるURLにしてください',
                       'http は localhost 等のループバックのみ',
                       '"作業フォルダーまたはテスト設定を'
                       '確認してください: " + e.message'):
            self.assertIn(marker, js)
        # 旧の緩い作業名規則と Error: 前置きの表示を残さない。
        self.assertNotIn('/^[A-Za-z0-9_-]+$/.test(name)', js)
        self.assertNotIn('確認してください: " + String(e)', js)
        # URL検証は登録の開始より前に行う（登録はボタンを押した時点で始まる）。
        self.assertLess(js.index('サーバーURLは https://'),
                        js.index('  registeringAgent = true;'))

    def test_agent_jobs_load_failure_explains_stale_and_retry(self):
        # 端末ジョブ一覧の取得失敗は生エラーだけにせず、表示中が
        # 前回取得分か切替前の端末分か初回未表示かと次アクションを
        # 示す。初回表示で一覧だけ失敗した場合に状態取得失敗と
        # 誤表示しない。キャンセル要求の失敗も対象と次アクションを
        # 示す（タスクBH）。
        js = read_static("remote.js")
        for marker in ('let agentJobsLoadedFor = null;',
                       'function showAgentJobsLoadError(e) {',
                       'この端末のジョブ一覧を取得できませんでした: ',
                       '表示中の一覧は切替前の端末のままで、'
                       '選択中の端末のものではありません。',
                       '表示中の一覧は前回取得したままで、'
                       '最新とは限りません。',
                       '一覧はまだ表示できていません。',
                       '接続と権限を確認して、「ジョブ一覧を更新」を'
                       '押して再試行してください。',
                       'agentJobsLoadedFor = selected;',
                       'loadAgentJobs().catch(showAgentJobsLoadError)',
                       'のキャンセル要求を送れませんでした: ',
                       '「ジョブ一覧を更新」で状態を確認してから、'
                       '必要なら'):
            self.assertIn(marker, js)
        self.assertEqual(
            js.count('loadAgentJobs().catch(showAgentJobsLoadError)'), 3)
        # 一覧取得・キャンセル経路に生エラーだけの表示を残さない。
        self.assertNotIn('loadAgentJobs().catch(e => '
                         'showError("agent-result", e))', js)
        self.assertNotIn('else showError("agent-result",e);', js)

    def test_grant_failures_explain_permission_and_state(self):
        # 資源割当の初回・再読込・保存失敗は、表示状態・未保存選択・
        # 対象ユーザーとadmin権限確認・次アクションを示す。初回失敗で
        # 「読み込み中…」を残さない（タスクBI）。
        settings = read_static("remote-settings.js")
        for marker in ('表示中の割当は前回読み込んだままで、'
                       '最新とは限りません。',
                       '割当はまだ表示できていません。',
                       '未保存の選択は残っています。',
                       '個別管理者（admin）のログインと接続を確認して、',
                       'の資源割当 [',
                       '保存完了を確認',
                       '帰属確認だけ完了している場合でも、割当の'
                       '保存完了とは',
                       'if (!grantState) $("grant-resources")'
                       '.textContent =',
                       '資源割当を表示できていません。'):
            self.assertIn(marker, settings)
        self.assertNotIn(
            '"資源割当を保存できませんでした: " + e.message));',
            settings)

    def test_github_failures_name_target_and_unknown_completion(self):
        # GitHub検証・出口操作の失敗は生エラーだけにせず、対象と
        # 検証未成立・完了不明時の確認手順を示す（タスクBJ）。
        js = read_static("remote.js")
        for marker in ('"GitHub検証を実行できませんでした（ソース「"',
                       '"。検証合格は成立していません。入力と接続・'
                       '権限を確認して、"',
                       '"/api/v1/remote/github/pull-request/create": '
                       '"PRの作成"',
                       'ghLabel + "を実行できませんでした（ソース「"',
                       '"操作が完了したかどうかはこの表示だけでは'
                       '分かりません。"',
                       '"押し直す前に「出口状態を確認」で現在の状態を'
                       '確認してください。"',
                       '"出口状態は確認できていません。接続と権限を'
                       '確認して、"'):
            self.assertIn(marker, js)
        self.assertNotIn('showError("github-result", e)', js)
    def test_advanced_operation_failure_names_target_and_unknown(self):
        # 高度操作の失敗は生エラーだけにせず、操作・対象と完了不明時
        # の確認手順を示す。入力検証は送信前として区別する（タスクBK）。
        js = read_static("remote.js")
        for marker in ("async function runAdvanced(resultId, label, run, note)",
                       'label + "を実行できませんでした: "',
                       'startsWith("入力エラー")',
                       '"SSH計画（対象「"',
                       "計画の取得のみで、対象PCは変更されていません。",
                       '"SSH操作「"',
                       "押し直す前に「状態を更新」と対象PCの状態を"
                       "確認してください。",
                       '"エージェントジョブ投入「"',
                       "押し直す前に「ジョブ一覧を更新」して投入済みか"
                       "確認してください。"):
            self.assertIn(marker, js)
        self.assertNotIn("catch (e) { showError(resultId, e); }", js)

    def test_account_badge_and_settings_save_failure_explain_state(self):
        # 主体表示の取得失敗は理由と未確認の範囲、設定保存失敗は
        # 未保存変更が残ることと保存済み不明時の確認手順を示す
        # （タスクBL）。
        js = read_static("remote.js")
        for marker in ('accountLabel = "主体表示の取得失敗: " + e.message +',
                       '"。ログイン主体と権限は確認できていません。"',
                       '"接続を確認して「状態を更新」を押してください"',
                       'el.title = accountLabel.startsWith'
                       '("主体表示の取得失敗")'):
            self.assertIn(marker, js)
        self.assertNotIn('accountLabel = "主体表示の取得失敗";', js)
        settings = read_static("remote-settings.js")
        for marker in ('"設定を保存できませんでした: " + e.message +',
                       '"。未保存の変更は画面に残っています。'
                       '接続と保存権限を"',
                       '"確認して、「設定を保存」をもう一度'
                       '押してください。"',
                       '"保存済みかどうか不明な場合は、先に'
                       '「状態を更新」で"',
                       '"現在の設定を確認してください。"'):
            self.assertIn(marker, settings)

    def test_initial_status_and_models_and_agent_register_failures(self):
        # 初回状態取得・モデル一覧取得・エージェント登録の失敗は
        # 生エラーだけにせず、未表示範囲・前回取得分か・登録済み
        # 可能性と次アクションを示す（タスクBN）。
        js = read_static("remote.js")
        for marker in ('"状態を取得できませんでした: " + e.message +',
                       '"。SSH・エージェント・GitHubの状態は表示できていません。"',
                       '"モデル一覧を取得できませんでした: "'
                       ' + e.message + "。"',
                       '"表示中の一覧は前回取得したままです。最新とは限りません。"',
                       '"一覧はまだ表示できていません。"',
                       '"admin権限と接続を確認して、'
                       '「一覧を再読み込み」または"'):
            self.assertIn(marker, js)
        self.assertNotIn('showError("models-result", e);', js)
        self.assertNotIn('"状態取得に失敗しました。"', js)
        settings = read_static("remote-settings.js")
        for marker in ('"エージェント「" + name + "」を登録できませんでした: "',
                       '"可能性があるため、押し直す前に「状態を更新」で同名の"',
                       '"控えられていない場合は、失効してから'
                       '再登録してください。"'):
            self.assertIn(marker, settings)
        self.assertNotIn('else showError("settings-result", e);',
                         settings)

    def test_agent_rename_revoke_failure_explains_unknown_state(self):
        # 名前変更・失効の失敗は生エラーだけにせず、接続切断時は
        # 完了済みの可能性があるため押し直す前に状態確認させる
        # （タスクBO）。
        settings = read_static("remote-settings.js")
        for marker in ('"」の名前を変更できませんでした: " + e.message +',
                       '"。接続が切れた場合は変更済みの可能性があるため、'
                       '押し直す前に"',
                       '"「状態を更新」で現在の名前を確認してください。'
                       '変わっていなければ、"',
                       '"」を失効できませんでした: " + e.message +',
                       '"。接続が切れた場合は失効済みの可能性があるため、'
                       '押し直す前に"',
                       '"「状態を更新」で失効状態を確認してください。'
                       '失効していなければ、"'):
            self.assertIn(marker, settings)

    def test_error_fallback_and_delete_notice(self):
        # detailが無い403/404/409を生のHTTP表示にせず確認先を示し
        # （タスクBP）、SSH/GitHubの削除対象化は結果通知と
        # フォーカス移動で現在位置を見失わせない。
        js = read_static("remote.js")
        for marker in ('function httpErrorText(status) {',
                       'status === 403) return "この操作を行う権限が'
                       'ありません。',
                       'status === 404) return "対象が見つかりません'
                       'でした。',
                       'status === 409) return "ほかの操作と競合'
                       'しました。',
                       ': httpErrorText(res.status)));'):
            self.assertIn(marker, js)
        self.assertNotIn('"HTTP " + res.status + " " + res.statusText',
                         js)
        settings = read_static("remote-settings.js")
        for marker in ('`SSH接続先「${b.dataset.sshDel}」を削除対象に'
                       'しました。`',
                       '$("ssh-editor-summary").focus();',
                       '`GitHubソース「${b.dataset.ghDel}」を削除対象に'
                       'しました。`',
                       '$("gh-editor-summary").focus();'):
            self.assertIn(marker, settings)

    def test_agent_rename_revoke_restore_focus(self):
        # 名前変更・失効の後は一覧再描画（失効ではボタン自体が消える）
        # でフォーカスが body へ落ちていた。同じエージェントの
        # 「名前を変更」ボタンへ移す（タスクBQ）。
        settings = read_static("remote-settings.js")
        for marker in ('function focusSettingsAgentButton(agentId) {',
                       'const hadFocus = document.activeElement === b;',
                       'if (hadFocus) focusSettingsAgentButton('
                       'b.dataset.agentEdit);',
                       'if (hadFocus) focusSettingsAgentButton('
                       'b.dataset.revoke);'):
            self.assertIn(marker, settings)

    def test_audit_rejects_broken_response(self):
        # 監査ログ応答の entries/total/offset が壊れていると
        # 「全undefined件」や生の英語エラーになり、詳細が文字列で
        # ないと [object Object] になるため検証する（タスクBR）。
        js = read_static("remote.js")
        for marker in ('!Array.isArray(r.entries)',
                       'r.entries.some((e) => !e || typeof e !== "object")',
                       '!Number.isFinite(r.total)',
                       '!Number.isFinite(r.offset)',
                       '監査ログの応答を読み取れませんでした',
                       'typeof e.detail === "string" ? e.detail',
                       'JSON.stringify(e.detail)'):
            self.assertIn(marker, js)

    def test_backup_rejects_broken_responses(self):
        # バックアップ状態の応答が壊れていると「undefined日」等の
        # 表示や生の英語エラーになり、backupLoaded だけ立って
        # 前回分と誤案内する。作成応答が壊れていると再作成を招く
        # ため、状態を書き換える前に検証する（タスクBS）。
        js = read_static("remote.js")
        for marker in ('typeof s.configured !== "boolean"',
                       '!Number.isFinite(s.retention_days)',
                       '!Number.isFinite(s.keep_min)',
                       '!Array.isArray(s.backups)',
                       'バックアップ状態の応答を読み取れませんでした',
                       'typeof r.backup !== "string"',
                       '!Array.isArray(r.pruned)',
                       'バックアップ作成の応答を読み取れませんでした',
                       '再作成せず下の一覧で'):
            self.assertIn(marker, js)
        self.assertLess(
            js.index('バックアップ状態の応答を読み取れませんでした'),
            js.index('backupLoaded = true;'))

    def test_models_reject_broken_response(self):
        # モデル一覧の応答が壊れていると生の英語エラーや
        # undefined 表示になり、表示中の一覧まで壊れた内容で
        # 置き換わりかねなかった。描画前に検証し、失敗として
        # 前回分を残す（タスクBT）。
        js = read_static("remote.js")
        for marker in ('!Array.isArray(r.models)',
                       'typeof m.alias !== "string"',
                       'typeof m.model !== "string"',
                       'typeof m.local_digest !== "string"',
                       '!Number.isFinite(m.size_bytes)',
                       'モデル一覧の応答を読み取れませんでした'):
            self.assertIn(marker, js)
        self.assertLess(
            js.index('モデル一覧の応答を読み取れませんでした'),
            js.index('$("models-list").innerHTML'))

    def test_status_and_agent_jobs_reject_broken(self):
        # 状態の応答が壊れていると生の英語エラーや途中まで
        # 描画された表示になり、lastStatus だけ壊れた値で
        # 置き換わった。端末ジョブ一覧の jobs が無い応答は
        # 「ジョブはまだありません」と誤表示し、取得済みの印
        # だけ立った。代入・描画前に検証する（タスクBU）。
        js = read_static("remote.js")
        for marker in ('!Array.isArray(s.ssh_targets)',
                       '!Array.isArray(s.github_sources)',
                       '!Array.isArray(s.agents)',
                       'typeof s.host_test_execution_enabled !== "boolean"',
                       '状態の応答を読み取れませんでした',
                       '!Array.isArray(response.jobs)',
                       'typeof j.job_id !== "string"',
                       'typeof j.agent_id !== "string"',
                       '端末ジョブ一覧の応答を読み取れませんでした'):
            self.assertIn(marker, js)
        self.assertLess(js.index('状態の応答を読み取れませんでした'),
                        js.index('lastStatus = s;'))
        self.assertLess(
            js.index('端末ジョブ一覧の応答を読み取れませんでした'),
            js.index('agentJobsLoadedFor = selected;'))
        self.assertNotIn('(response.jobs || [])', js)

    def test_settings_reject_broken_response(self):
        # 設定の読込・保存・破棄の応答が壊れていると
        # currentRemote を壊れた値で置き換え、生の英語エラーや
        # 「登録なし」誤表示になり、保存済みかも分からなかった。
        # 代入・描画前に検証する（タスクBV）。
        js = read_static("remote-settings.js")
        for marker in ('function validRemoteConfig(r)',
                       'function validSettingsResponse(data)',
                       'groupOk(r.ssh_targets)',
                       'groupOk(r.github_sources)',
                       'typeof a.agent_id === "string"',
                       '設定の応答を読み取れませんでした',
                       'typeof r.saved_to !== "string"',
                       '設定保存の応答を読み取れませんでした',
                       '設定の保存だけ完了している可能性があります'):
            self.assertIn(marker, js)
        self.assertNotIn('data.agents || []', js)
        self.assertLess(js.index('設定の応答を読み取れませんでした'),
                        js.index('currentRemote = data.remote;'))
        self.assertLess(js.index('設定保存の応答を読み取れませんでした'),
                        js.index('currentRemote = r.remote;'))

    def test_resource_grants_reject_broken(self):
        # 資源割当の応答が壊れていると grantState だけ壊れた値で
        # 置き換わり生の英語エラーになり、帰属確認IDや保存後の
        # revision が壊れていると undefined への確認送信や
        # 誤表示になった。代入・送信前に検証する（タスクBW）。
        js = read_static("remote-settings.js")
        for marker in ('!Array.isArray(data.users)',
                       '!Array.isArray(u.workspaces)',
                       '!Number.isFinite(u.revision)',
                       '!Array.isArray(data.available)',
                       '!Array.isArray(data.diagnostics)',
                       '資源割当の応答を読み取れませんでした',
                       'typeof issued.confirmation_id !== "string"',
                       '帰属確認の応答を読み取れませんでした',
                       '!Number.isFinite(r.revision)',
                       '資源割当保存の応答を読み取れませんでした',
                       '保存だけ完了している可能性があります'):
            self.assertIn(marker, js)
        self.assertNotIn('grantState = await api', js)
        self.assertLess(js.index('資源割当の応答を読み取れませんでした'),
                        js.index('grantState = data;'))
        self.assertLess(js.index('帰属確認の応答を読み取れませんでした'),
                        js.index('encodeURIComponent(issued.confirmation_id)'))
        self.assertLess(js.index('資源割当保存の応答を'
                                 '読み取れませんでした'),
                        js.index('保存しました。revision'))

    def test_probe_reject_broken_response(self):
        # SSH接続確認の応答が壊れていると生の英語エラーになり、
        # エージェント接続確認では投入済みか分からないまま
        # 「投入しました」と表示して再投入を招いた（タスクBX）。
        js = read_static("remote.js")
        for marker in ('typeof r.status !== "string"',
                       'SSH接続確認の応答を読み取れませんでした',
                       '接続できたかどうかは確認できていません',
                       'Array.isArray(r)',
                       'probeジョブだけ投入されている可能性があります',
                       '再投入する前に「ジョブ一覧を更新」で'):
            self.assertIn(marker, js)
        self.assertLess(js.index('SSH接続確認の応答を'
                                 '読み取れませんでした'),
                        js.index('if (r.status === "succeeded")'))
        self.assertLess(js.index('probeジョブだけ投入されている'
                                 '可能性があります'),
                        js.index('"probeジョブを投入しました。'))

    def test_advanced_and_github_reject_broken_response(self):
        # 高度操作・GitHub出口の応答が壊れていると "null" 等を
        # 成功表示として出し、完了したかどうか分からないまま
        # 再実行を招いた。表示前に検証して既存の失敗案内へ
        # 回す（タスクBY）。
        js = read_static("remote.js")
        for marker in ('function requireResultObject(value, label)',
                       'label + "の応答を読み取れませんでした"',
                       'requireResultObject(await post("/api/v1/remote/ssh/plan"',
                       'requireResultObject(await post('
                       '\n      "/api/v1/remote/ssh/operation"',
                       '"エージェントジョブ投入"',
                       'requireResultObject(await post("/api/v1/remote/github/verify"',
                       '"GitHub検証の応答を読み取れませんでした"',
                       'requireResultObject(await post(path, data), ghLabel)'):
            self.assertIn(marker, js)
        self.assertNotIn('show("ssh-result", await post(', js)
        self.assertNotIn('show("agent-result", await post(', js)
        self.assertNotIn('show("github-result", await post(path, data))', js)
        self.assertLess(js.index('function requireResultObject'),
                        js.index('async function runAdvanced'))

    def test_account_me_and_audit_detail_broken(self):
        # 主体情報の応答が壊れていると username 等が
        # [object Object] や undefined で表示された。監査ログ詳細は
        # 文字列化前の値を出していたため、オブジェクト詳細が
        # [object Object] になった（タスクBZ）。
        js = read_static("remote.js")
        for marker in ('const validAccountMe = (me) =>',
                       'typeof me.kind === "string"',
                       'typeof me.role === "string"',
                       'if (!validAccountMe(me))',
                       '"アカウント情報の応答を読み取れませんでした"',
                       'if (detail.length <= 120) '
                       'return htmlText(detail);',
                       'htmlText(detail) + "</details>"'):
            self.assertIn(marker, js)
        self.assertNotIn('htmlText(e.detail)', js)
        self.assertLess(js.index('アカウント情報の応答を'
                                 '読み取れませんでした'),
                        js.index('setAccountBadge(me);'))

    def test_model_update_stream_reject_broken_event(self):
        # モデル更新イベントの形が壊れていると null 参照の生英語
        # エラーや [object Object] 表示、digest の slice 例外に
        # なった。成否不明として digest 確認へ誘導する
        # （タスクBZ）。
        js = read_static("remote.js")
        for marker in ('const optText = (v) =>',
                       'const optNum = (v) =>',
                       'typeof event.type !== "string"',
                       '!optNum(event.percent)',
                       '!optText(event.old_digest)',
                       '!optText(event.verify.response)'):
            self.assertIn(marker, js)
        self.assertLess(js.index('typeof event.type !== "string"'),
                        js.index('if (event.type === "progress"'))

    def test_backup_reject_broken_fields(self):
        # 直近実行・定期・各バックアップの日時やサイズが壊れて
        # いると Invalid Date や [object Object] 表示になり成否も
        # 誤るため、状態を書き換える前に検証する（タスクCA）。
        js = read_static("remote.js")
        for marker in ('typeof s.last_run.at !== "string"',
                       'typeof s.last_run.ok !== "boolean"',
                       'typeof s.schedule_enabled !== "boolean"',
                       '!Number.isFinite(s.schedule_interval_hours)',
                       'typeof b.created_at !== "string"',
                       'typeof b.expires_at !== "string"',
                       'typeof b.protected_by_keep_min !== "boolean"',
                       'Number.isFinite(b.size_bytes)'):
            self.assertIn(marker, js)
        self.assertLess(js.index('typeof s.last_run.at !== "string"'),
                        js.index('backupLoaded = true;'))

    def test_api_rejects_broken_success_json(self):
        # 成功応答のJSONが壊れているのを {} に化かすと、
        # キャンセル等が "{}" の成功表示になった。エラー応答
        # だけHTTP番号から案内を作る（タスクCB）。
        js = read_static("remote.js")
        for marker in ('if (res.status === 204) return {};',
                       'body = await res.json();',
                       '"サーバー応答を読み取れませんでした。"',
                       'err.status = res.status;'):
            self.assertIn(marker, js)
        # モデル更新のエラー応答側（字下げ深い方）は残るため1件だけ。
        self.assertEqual(
            js.count('const body = await res.json()'
                     '.catch(() => ({}));'), 1)
        self.assertLess(js.index('body = await res.json();'),
                        js.index('if (!res.ok) {'))

    def test_advanced_and_github_validation_focus_field(self):
        # 高度操作・GitHub操作の入力検証は結果欄の文言だけで、
        # 直す欄を探す必要があった。PRタイトル・PR番号は未入力
        # でも確認ダイアログを通っていたため、対象欄へ
        # aria-invalid とフォーカスを付け確認前に止める
        # （タスクCC）。
        js = read_static("remote.js")
        for marker in ('const inputError = (message, field = null)',
                       'err.field = typeof field === "string"',
                       '"ジョブID", jobRequired, "ssh-job"',
                       '"worktree ID", true, "agent-worktree"',
                       'checkBaseSha($("agent-sha").value, true, '
                       '"agent-sha")',
                       'invalidField = e && e.field ? e.field : null;',
                       'invalidField.setAttribute("aria-invalid", '
                       '"true");',
                       'invalidField.focus({ preventScroll: true });',
                       'prTitle = false, prNumber = false',
                       '"PRタイトルを入力してください"',
                       '"PR番号は1以上の整数で入力してください"',
                       '{ sha: true, job: true, prTitle: true }',
                       '{ sha: true, job: true, prNumber: true }'):
            self.assertIn(marker, js)
        # 検証は入力凍結中に行われるため、フォーカスは凍結解除後。
        self.assertLess(
            js.index('frozen.forEach((el) => { el.disabled = false; });'),
            js.index('invalidField.focus'))
        self.assertNotIn(
            'function ghGuard({ sha = false, baseSha = false, '
            'job = false } = {})', js)

    def test_reduced_motion_identifier_inputs_and_describedby(self):
        # remote画面だけ動きを減らす設定への配慮が無く、編集欄への
        # 移動も滑らかなスクロール固定だった。名前・ホスト・パス・
        # SHA等の識別子欄では自動大文字化・自動修正・綴り検査が
        # 入力を書き換えかねず、監査検索欄と結果欄も関連付いて
        # いなかった（タスクCD）。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        css = read_static("remote.css")
        js = read_static("remote-settings.js")
        self.assertIn('@media(prefers-reduced-motion:reduce)', css)
        for marker in ('function editorScrollBehavior()',
                       'window.matchMedia('
                       '"(prefers-reduced-motion: reduce)")',
                       'behavior: editorScrollBehavior()'):
            self.assertIn(marker, js)
        self.assertNotIn('behavior: "smooth"', js)
        self.assertGreaterEqual(html.count('autocapitalize="off"'), 33)
        self.assertEqual(html.count('autocapitalize="off"'),
                         html.count('spellcheck="false"'))
        for field in ('audit-q', 'audit-event', 'audit-status',
                      'audit-operation'):
            self.assertRegex(
                html, rf'id="{field}"[^>]*aria-describedby="audit-result"')
        self.assertRegex(
            html, r'id="grant-user"[^>]*'
                  r'aria-describedby="grant-diagnostics"')
        # 動的に作るプロファイル行・作業フォルダー行も同じ扱い。
        self.assertEqual(js.count('el.setAttribute("autocapitalize", "off")'), 2)
