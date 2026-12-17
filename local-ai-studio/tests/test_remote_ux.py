"""外部開発画面の情報構造と既存操作のDOM契約。ブラウザ実機検証は別途。"""
import re
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'static'


class RemoteUXTest(unittest.TestCase):
    def test_navigation_and_dom_contract(self):
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertFalse([key for key, n in Counter(ids).items() if n > 1])
        for panel in ('status', 'flow-ssh', 'flow-agent', 'flow-github', 'settings'):
            self.assertIn(f'data-panel="{panel}"', html)
            self.assertRegex(html, rf'<section id="{panel}" class="remote-panel"')
        for script in ('remote.js', 'remote-settings.js'):
            js = (ROOT / script).read_text(encoding='utf-8')
            for key in re.findall(r'\$\("([^"]+)"\)', js):
                self.assertIn(key, ids, f'{script}: {key}')

    def test_management_before_edit_and_advanced(self):
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        for listing, editor in (('ssh-target-list', 'ssh-editor'),
                                ('settings-agents', 'agent-editor'),
                                ('github-source-list', 'gh-editor')):
            self.assertLess(html.index(f'id="{listing}"'), html.index(f'id="{editor}"'))
            self.assertRegex(html, rf'<details id="{editor}"')
        self.assertIn('id="settings-result"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertEqual(html.count('class="settings-save-btn primary"'), 1)

    def test_saved_and_unsaved_states_are_distinct(self):
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        self.assertIn('pendingEditors.add(editor.id)', js)
        self.assertIn('if (pendingEditors.size)', js)
        self.assertIn('beforeunload', js)
        self.assertIn('renderSettings(false)', js)
        self.assertIn('if (!settingsDirty && !pendingEditors.size)', js)
        self.assertIn('location.origin + appBase', js)

    def test_resource_grants_wording_matches_family_unlock(self):
        # 家族限定解禁後も「実行入口は閉じたまま」等の古い文言が残ると、
        # 割当した管理者が実行可否を誤解する。現仕様の文言であること。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for stale in ('実行入口は閉じたまま', '隔離未成立'):
            self.assertNotIn(stale, html)
            self.assertNotIn(stale, js)
        self.assertIn('実行前確認', html)
        self.assertIn('割当済み資源のみ可', js)

    def test_settings_save_scope_back_and_edit_labels(self):
        # 保存範囲（設定全体か資源割当だけか）・概要へ戻る導線・
        # 編集/削除の対象名が画面文言だけで分かること。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        # 概要へ戻る導線は各パネルに1つ（モデル更新パネル追加で8つ、担当F）。
        self.assertEqual(html.count('class="panel-back" href="#status"'), 8)
        self.assertIn('資源割当・バックアップ設定は対象外', html)
        self.assertIn('資源割当は対象外で、「割当を保存」で別に保存', html)
        self.assertIn('この接続先を保存（設定全体）', html)
        self.assertIn('このソースを保存（設定全体）', html)
        self.assertIn('id="ssh-editor-summary"', html)
        self.assertIn('id="gh-editor-summary"', html)
        self.assertIn('まとめて保存します（資源割当・バックアップ設定は対象外）', js)
        for marker in ('SSH接続先「${esc(n)}」を編集', 'SSH接続先「${esc(n)}」を削除',
                       'GitHubソース「${esc(n)}」を編集', 'GitHubソース「${esc(n)}」を削除',
                       'エージェント「${esc(a.name)}」の名前を変更',
                       '名前は変更できません。別名にする場合は新規登録して旧名を削除',
                       '$(kind + "-editor-summary").focus()',
                       '$("set-ssh-host").focus()', '$("set-gh-repo").focus()'):
            self.assertIn(marker, js)

    def test_advanced_operation_fields_are_not_json(self):
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        # 高度操作の引数はJSON直接入力ではなく操作ごとの意味欄で入力する。
        for old_id in ('ssh-params', 'agent-args'):
            self.assertNotIn(f'id="{old_id}"', html)
        self.assertNotIn('JSON.parse($("ssh-params")', js)
        self.assertNotIn('JSON.parse($("agent-args")', js)
        for field_id in ('ssh-paths', 'ssh-directory', 'ssh-profile',
                         'ssh-file-rows', 'agent-workspace',
                         'agent-worktree', 'agent-sha', 'agent-paths',
                         'agent-directory', 'agent-profile',
                         'agent-force', 'agent-file-rows'):
            self.assertIn(f'id="{field_id}"', html)
        # 送信直前変換と明示エラー（必須・重複・前提競合）がJS側にある。
        for marker in ('buildSshOperation', 'buildAgentJob',
                       'collectApplyFiles', 'expect_absent',
                       'must_not_exist', '入力エラー'):
            self.assertIn(marker, js)

    def test_agent_workspace_fields_and_direct_save(self):
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        self.assertIn('id="agent-workspace-rows"', html)
        self.assertNotIn('id="set-agent-workspaces"', html)
        self.assertIn('workspaces: collectAgentWorkspaces()', js)
        self.assertIn('Object.hasOwn(result, name)', js)
        self.assertIn('await saveSettings()', js)
        self.assertIn('readOnly = true', js)

    def test_connection_failure_message_is_specific(self):
        # 再起動の瞬間の502や接続不可が「HTTP 502 Bad Gateway」だけの
        # 汎用表示にならず、原因と次の行動（待って状態確認してから
        # 再実行）が出ること。バックアップ作成失敗時も状態を読み直して
        # 作成済みかどうかを一覧で確認できる案内になること。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('サーバーに接続できませんでした',
                       'アプリが再起動中または停止している可能性',
                       'SERVER_UNREACHABLE',
                       '現在の状態を再読み込みしました',
                       '一覧を確認するまでは作成を押し直さないでください',
                       'backupRunning'):
            self.assertIn(marker, js)
        # 接続不可の案内はSSH向け「接続できません」ヒントより先に
        # 判定しないと、対象PC確認という的外れな案内になる。
        self.assertLess(js.index('サーバーに接続できませんでした|HTTP 50'),
                        js.index('対象PCが起動してSSHが待ち受けているか'))

    def test_audit_labels_empty_state_and_paging_recovery(self):
        # 監査ログのイベント・状態を生値だけで出さず、0件時の次アクションと
        # 検索失敗時のページ位置復旧・二重検索防止があること（タスクL）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('AUDIT_EVENT_LABELS', 'AUDIT_STATUS_LABELS',
                       '開始', '成功', '条件に合う記録はありません',
                       '保持期間内にSSH固定操作が実行されたか',
                       '検索中…', 'auditLoading',
                       'auditOffset = previousOffset',
                       '"audit-q", "audit-status", "audit-operation"'):
            self.assertIn(marker, js)
        self.assertNotIn('"<p class=\'note\'>条件に合う記録はありません。</p>"', js)

    def test_empty_states_and_confirm_wording(self):
        # 空状態は次アクション付き、削除・失効・キャンセル確認は対象名と
        # 保存前／即時反映の区別・結果が分かること（タスクL）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('登録端末はありません。下の「＋ 端末を登録',
                       'この端末のジョブはまだありません',
                       'jobStatusLabels', 'data-operation'):
            self.assertIn(marker, js)
        self.assertNotIn('"<p>ジョブなし</p>"', js)
        for marker in ('SSH接続先はまだ登録されていません',
                       'GitHubソースはまだ登録されていません',
                       '登録エージェントはまだありません',
                       'まだ保存されていません。「設定を保存」で反映され',
                       '保存前なら「変更を破棄」で戻せます',
                       'その端末は接続できなくなり、再び使うには再登録が必要です',
                       'data-agent-name="${esc(a.name)}"'):
            self.assertIn(marker, settings)
        for stale in ('SSHターゲット未登録', 'GitHubソース未登録',
                      '登録エージェントなし', '（保存で反映）'):
            self.assertNotIn(stale, settings)

    def test_grant_unsaved_state_and_double_submit_guard(self):
        # 資源割当は別保存のため、未保存表示・切替確認・二重送信防止を
        # 割当側でも持ち、未保存バナー自体も読み上げられること（タスクN）。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        self.assertIn('id="dirty-banner" class="dirty" role="status" '
                      'aria-live="polite"', html)
        self.assertIn('id="grant-dirty"', html)
        self.assertIn('上部の「設定を保存」の対象外', html)
        for marker in ('let grantDirty = false', 'let savingGrants = false',
                       'function refreshGrantDirty()',
                       '$("grant-resources").addEventListener("change"',
                       '未保存の割当変更があります。保存せずにユーザーを切り替えますか',
                       'if (savingGrants || loadingGrants) return;',
                       'grantDirty) { e.preventDefault()'):
            self.assertIn(marker, js)

    def test_tables_have_captions_and_column_scopes(self):
        # モデル更新表だけ caption/scope があり、他の表は読み上げ時に
        # 表の用途と列見出しの対応が伝わらなかった（タスクO）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for caption in ('登録端末の一覧', 'この端末のジョブ一覧',
                        'バックアップ一覧', '監査ログの検索結果'):
            self.assertIn(f'<caption>{caption}</caption>', js)
        for caption in ('登録済みSSH接続先', '登録済みGitHubソース',
                        '登録済みエージェント'):
            self.assertIn(f'<caption>{caption}</caption>', settings)
        # 空の見出しセルや scope なし見出しを残さない。
        self.assertNotIn('<th></th>', js)
        self.assertNotIn('<th></th>', settings)
        self.assertNotIn('<table><tr><th>', js)
        self.assertNotIn('<table><tr><th>', settings)
        # ジョブのキャンセルも対象ジョブ名で判別できること。
        self.assertIn('aria-label="ジョブ「', js)

    def test_github_exit_and_agent_cancel_double_submit_guard(self):
        # GitHub出口操作（ブランチ/PR/マージ/削除）とジョブキャンセルは
        # 実行中に二重送信できないこと（タスクQ）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('let ghBusy = false;',
                       'if (ghBusy) return;',
                       'GH_BUTTONS.forEach',
                       '実行中…完了するまで他の出口操作はできません',
                       'setGhBusy(false);'):
            self.assertIn(marker, js)
        self.assertIn('if (b.disabled || cancellingAgentJobs.has(b.dataset.cancel)) return;', js)
        self.assertIn('cancellingAgentJobs.delete(b.dataset.cancel);', js)
        self.assertIn('if (!cancelled && !advancedRunning) b.disabled = false;', js)

    def test_no_json_textarea_for_test_profiles_and_key_normalization(self):
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        # テストプロファイルはJSON直接入力ではなく意味ごとの入力欄で編集する。
        for old_id in ('set-ssh-profiles', 'set-gh-profiles',
                       'set-agent-profiles'):
            self.assertNotIn(f'id="{old_id}"', html)
        for rows in ('set-ssh-profile-rows', 'set-gh-profile-rows',
                     'set-agent-profile-rows'):
            self.assertIn(f'id="{rows}"', html)
            self.assertIn(f'data-profile-add="{rows}"', html)
            self.assertIn(f'collectProfiles("{rows}")', js)
        self.assertNotIn('JSON.parse($("set-', js)
        # 鍵パスはバックスラッシュを / へ正規化して保存する。
        self.assertIn('replace(/\\\\/g, "/")', js)

    def test_advanced_operations_double_submit_guard(self):
        # 高度操作（SSH計画・SSH実行・エージェント投入）は実行系を
        # 含むため、実行中は3ボタンとも止めて二重投入を防ぐ。
        # 投入成功後の一覧再読込失敗は投入失敗と混同しない（タスクS）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('let advancedRunning = false',
                       'const ADVANCED_BUTTONS = ["ssh-plan", "ssh-run", '
                       '"agent-submit"]',
                       'if (advancedRunning) return;',
                       '実行中…完了するまで他の高度操作はできません',
                       'advancedRunning = false;',
                       '投入は完了しましたが、ジョブ一覧を再読み込み'
                       'できませんでした: '):
            self.assertIn(marker, js)
        self.assertIn('await loadAgentJobs();', js)

    def test_agent_rename_revoke_double_guard_and_reload_split(self):
        # エージェント名前変更・失効は実行中の二重押しを防ぎ、
        # 成功後の状態再読込失敗を操作失敗と混同しない（タスクT）。
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('の名前を変更できませんでした: ',
                       '名前は変更しましたが、状態表示を再読み込み'
                       'できませんでした。',
                       'を失効できませんでした: ',
                       '失効は完了しましたが、状態表示を再読み込み'
                       'できませんでした。',
                       'loadStatus().catch(() => {})'):
            if marker.startswith('loadStatus'):
                self.assertNotIn(marker, settings)
            else:
                self.assertIn(marker, settings)

    def test_refresh_and_discard_double_guard_and_wording(self):
        # 「状態を更新」と設定破棄の二重押しを防ぎ、破棄成功後の
        # 再読込失敗を区別する。接続失敗案内のボタン名は実ボタン
        # 「状態を更新」にそろえる（タスクT）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        self.assertIn('if ($("refresh").disabled) return;', js)
        self.assertIn('状態を更新できませんでした: ', js)
        self.assertIn('表示中の状態は更新前のままです', js)
        self.assertNotIn('「状態を再読み込み」などで再確認', js)
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        self.assertIn('discardingSettings = true;', settings)
        self.assertIn('破棄は完了しましたが、状態表示を再読み込み'
                      'できませんでした。', settings)

    def test_agent_backup_settings_reload_split(self):
        # エージェントジョブのキャンセル・probe投入・バックアップ作成・
        # エージェント登録/名前変更/失効・設定保存は、成功後の再読込
        # 失敗で成功表示を上書きせず、再実行を促さない（タスクV）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('キャンセル要求は完了しましたが、ジョブ一覧を再読み込み',
                       '再キャンセルは不要です。',
                       'probeジョブは投入済みですが、ジョブ一覧を再読み込み',
                       'バックアップは作成しましたが、一覧を再読み込み',
                       '再作成は不要です。'):
            self.assertIn(marker, js)
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('try { await loadSettings(); await loadStatus(); }',
                       'の登録は完了しましたが、一覧・状態表示を',
                       '再登録は不要です。',
                       '登録は完了しました（agent_id: ',
                       '失効してから再登録してください。',
                       '設定は保存しましたが、状態表示を再読み込み'
                       'できませんでした。',
                       '再保存は不要です。'):
            self.assertIn(marker, settings)
        self.assertNotIn('loadStatus().catch((e) => '
                         'showError("settings-result", e))', settings)


    def test_grant_reload_and_save_reload_split(self):
        # 資源割当は未保存変更を黙って捨てて再読込せず、保存・再読込中は
        # 対象ユーザーと選択も固定する。保存成功後の再読込失敗を保存
        # 失敗と混同せず、失敗時は選択を復元する。帰属確認の中止でも
        # 割当未保存を明示する（タスクW）。
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('let loadingGrants = false;',
                       '$("grant-user").disabled = busy;',
                       '未保存の割当変更があります。再読み込みすると変更は破棄されます。',
                       '資源割当を再読み込みできませんでした: ',
                       '帰属確認を中止したため、割当は保存していません。',
                       'の帰属確認は完了しましたが、割当状態を',
                       '保存は完了しましたが、割当表示を再読み込みできませんでした: ',
                       '再保存は不要です。',
                       '保存しようとした選択を復元しました。',
                       'function restoreGrantSelection(wanted)'):
            self.assertIn(marker, settings)
        self.assertNotIn('$("grant-reload").onclick = loadGrants;', settings)
        self.assertNotIn('catch (e) { showError("grant-result", e); '
                         'await loadGrants(); }', settings)

    def test_detail_array_error_wording(self):
        # detail配列（入力検証エラー）を「[object Object]」にせず
        # 項目名付き文言へ整える（タスクX）。モデル更新側も同じ。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('function detailText(detail) {',
                       'item.loc.filter((x) => x !== "body")',
                       'detailText(body.detail) || body.error'):
            self.assertIn(marker, js)
        self.assertNotIn('new Error(body.detail || body.error', js)

    def test_stale_load_responses_do_not_overwrite_newer_state(self):
        # 状態・ジョブ・バックアップ・設定の取得を重ねたとき、遅れた
        # 古い応答や古い失敗が新しい表示を上書きしない（タスクY）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('let statusLoadTicket = 0;',
                       'let agentJobsLoadTicket = 0;',
                       'let backupLoadTicket = 0;',
                       'const ticket = ++statusLoadTicket;',
                       'const ticket = ++agentJobsLoadTicket;',
                       'const ticket = ++backupLoadTicket;',
                       'if (ticket !== statusLoadTicket) return null; throw e;',
                       'if (ticket !== agentJobsLoadTicket) return; throw e;',
                       'if (ticket !== backupLoadTicket) return; throw e;'):
            self.assertIn(marker, js)
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('let settingsLoadTicket = 0;',
                       'const ticket = ++settingsLoadTicket;',
                       'if (ticket !== settingsLoadTicket) return;'):
            self.assertIn(marker, settings)
    def test_account_badge_stale_response_guard(self):
        # アカウント表示の取得を重ねたとき、遅れた古い応答や古い
        # 失敗が新しい主体表示を上書きしない（タスクZ）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('let accountBadgeTicket = 0;',
                       'const ticket = ++accountBadgeTicket;',
                       'if (ticket !== accountBadgeTicket) return;'):
            self.assertIn(marker, js)

    def test_audit_conditions_frozen_and_model_reload_failure_split(self):
        # 監査検索中は条件欄も固定し、表示結果と条件・次ページを
        # 食い違わせない。モデル更新後の一覧再読込失敗は黙って
        # 捨てず、更新成功時は再更新不要を明示する（タスクAA）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('for (const id of ["audit-q", "audit-event", "audit-status",',
                       '$(id).disabled = true;',
                       '$(id).disabled = false;',
                       '$("audit-entries").setAttribute("aria-busy", "true");',
                       '$("audit-entries").removeAttribute("aria-busy");',
                       'モデル一覧を再読み込みできませんでした: ',
                       '表示中の一覧は更新前のままです。',
                       '更新自体は完了しているため、再更新は不要です。',
                       '再更新する前に、一覧で現在のdigestを確認してください。'):
            self.assertIn(marker, js)
        self.assertNotIn('await loadModels(true).catch(() => {});', js)

    def test_github_verify_exit_mutual_exclusion_and_backup_creating_guard(self):
        # GitHub検証と出口操作は同じ入力を共有するため相互に止め、
        # 実行中は入力欄も固定して結果の対象を取り違えない。
        # バックアップ作成中は状態再読込で作成ボタンを再有効化
        # しない（タスクAB）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('let ghBusy = false;',
                       'const GH_BUTTONS = ["github-verify", "github-exit-status",',
                       'const GH_INPUTS = ["github-source", "github-sha", "github-base-sha",',
                       '"github-pr-body", "github-merge-method"];',
                       'function setGhBusy(busy) {',
                       'GH_INPUTS.forEach((id) => { $(id).disabled = busy; });',
                       '$("github-result").setAttribute("aria-busy", "true");',
                       'let backupCreating = false;',
                       'if (!backupConfigured || backupCreating) return;',
                       'backupCreating = true;',
                       '!backupConfigured || backupRunning || backupCreating',
                       '$("backup-result").setAttribute("aria-busy", "true");',
                       'backupCreating = false;'):
            self.assertIn(marker, js)
        self.assertNotIn('ghExitRunning', js)
        self.assertNotIn('$("github-verify").disabled = true;', js)

    def test_settings_save_discard_race_and_refresh_partial_failure(self):
        # 設定保存と未保存変更の破棄は相互に止め、開始前に始まった
        # 設定再取得の古い応答で結果を上書きしない。破棄中は編集・
        # 登録操作も止め、破棄完了後に破棄ボタンを無条件に再有効化
        # しない。「状態を更新」の部分失敗は失敗した取得を名指しし、
        # 更新済みの状態表示を「更新前のまま」と案内しない（タスクAC）。
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('let discardingSettings = false;',
                       'savingSettings || discardingSettings || registeringAgent || '
                       'busyAgents.size > 0 || !settingsDirty',
                       'if (savingSettings || discardingSettings) return;',
                       'function freezeSettingsControls() {',
                       'const restoreControls = freezeSettingsControls();',
                       'restoreControls();',
                       '未保存の変更を破棄できませんでした: ',
                       '編集内容はそのまま残っています。',
                       '無条件に再有効化せず',
                       'if ($("settings-result").textContent === savedText)'):
            self.assertIn(marker, settings)
        # 保存・破棄の両方で、開始前の再取得応答を無効化する。
        self.assertGreaterEqual(settings.count('settingsLoadTicket++;'), 2)
        self.assertNotIn('finally { $("settings-discard").disabled = false; }',
                         settings)
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('let stage = "状態";',
                       'await loadAccountBadge(); await loadStatus();',
                       'stage = "ジョブ一覧"; await loadAgentJobs();',
                       'stage = "バックアップ一覧"; await loadBackup();',
                       'stage = "モデル一覧"; await loadModels(false);',
                       'の取得に失敗しました（',
                       '状態表示は更新済みで、'):
            self.assertIn(marker, js)

    def test_grant_empty_state_disables_save(self):
        # 対象ユーザーがいない・未読込のとき「割当を保存」が押せて
        # 無反応にならないよう初期状態と再描画の両方で無効化し、
        # 空状態では次にやることと診断表示の消去を示す（タスクAD）。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        self.assertIn('<button type="button" id="grant-save" class="primary" disabled',
                      html)
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('$("grant-save").disabled = busy || !currentGrantUser();',
                       '$("grant-resources").setAttribute("aria-busy", "true");',
                       '$("grant-resources").removeAttribute("aria-busy");',
                       '対象ユーザーがいません。ユーザーを登録してから',
                       '$("grant-diagnostics").textContent = "";',
                       '対象ユーザーがいないため、割当は保存していません。'):
            self.assertIn(marker, js)

    def test_probe_freezes_target_during_check(self):
        # 接続確認中に対象を切り替えると結果と選択が食い違うため、
        # SSH／エージェントとも対象欄を固定し、結果欄へ aria-busy を
        # 付け、SSH側にも二重実行ガードを入れる（タスクAF）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('if ($("ssh-probe").disabled || sshProbeRunning) return;',
                       '$("ssh-target").disabled = true;',
                       '$("ssh-target").disabled = false;',
                       '$("ssh-result").setAttribute("aria-busy", "true");',
                       '$("ssh-result").removeAttribute("aria-busy");',
                       '接続確認中…（対象: " + target + "）',
                       '$("agent-probe-target").disabled = true;',
                       '$("agent-probe-target").disabled = false;',
                       '$("agent-result").setAttribute("aria-busy", "true");',
                       '$("agent-result").removeAttribute("aria-busy");'):
            self.assertIn(marker, js)

    def test_manual_reload_buttons_double_guard(self):
        # ジョブ一覧・バックアップ状態の手動再読込は連打で重ねず、
        # 再読込中は対象欄へ aria-busy を付ける（タスクAG）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('let agentJobsRefreshing = false;',
                       'if (agentJobsRefreshing || advancedRunning) return;',
                       '$("agent-jobs-refresh").disabled = true;',
                       '$("agent-jobs").setAttribute("aria-busy", "true");',
                       '$("agent-jobs").removeAttribute("aria-busy");',
                       'let backupReloading = false;',
                       'if (backupReloading) return;',
                       '$("backup-reload").disabled = true;',
                       '$("backup-status").setAttribute("aria-busy", "true");',
                       '$("backup-status").removeAttribute("aria-busy");'):
            self.assertIn(marker, js)
        self.assertNotIn('$("agent-jobs-refresh").onclick = () => loadAgentJobs()', js)
        self.assertNotIn('$("backup-reload").onclick = () =>', js)

    def test_probe_empty_state_and_advanced_input_freeze(self):
        # 接続確認は対象未登録・未選択では押せないようにし、高度操作中は
        # 入力欄と接続確認も固定して結果と入力の食い違いを防ぐ。
        # 接続確認と高度操作は互いに重ねない（タスクAH）。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        self.assertIn('<button id="ssh-probe" class="primary" disabled', html)
        self.assertIn('<button id="agent-probe" class="primary" disabled', html)
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('function syncProbeButtons() {',
                       'let sshProbeRunning = false;',
                       'let agentProbeRunning = false;',
                       '$("ssh-probe").disabled = sshProbeRunning || advancedRunning ||',
                       '$("agent-probe").disabled = agentProbeRunning || advancedRunning ||',
                       'SSH接続先が未登録です。手順1で接続先を登録して保存してから選択してください',
                       'エージェントが未登録です。手順1で端末を登録してから選択してください',
                       '高度操作の実行中は接続確認できません',
                       '接続確認の実行中は高度操作を実行できません',
                       'const ADVANCED_INPUTS = ["ssh-target", "ssh-operation", "ssh-job",',
                       '"agent-probe-target", "agent-jobs-refresh"];',
                       '"#ssh-file-rows input,#ssh-file-rows textarea,#ssh-file-rows button,"',
                       '].filter((el) => el && !el.disabled);',
                       'frozen.forEach((el) => { el.disabled = true; });',
                       'frozen.forEach((el) => { el.disabled = false; });',
                       '$(resultId).setAttribute("aria-busy", "true");',
                       '$(resultId).removeAttribute("aria-busy");',
                       '入力欄も固定しています'):
            self.assertIn(marker, js)
        self.assertNotIn('new Error("ターゲットが未登録です")', js)

    def test_agent_cancel_rename_revoke_rerender_guard(self):
        # キャンセル・名前変更・失効の実行中に一覧が再描画されても、
        # 同じ対象のボタンが再有効化されて二重に送られない（タスクAI）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('const cancellingAgentJobs = new Set();',
                       'cancellingAgentJobs.has(j.job_id) || advancedRunning) ? " disabled"',
                       'if (b.disabled || cancellingAgentJobs.has(b.dataset.cancel)) return;',
                       'cancellingAgentJobs.add(b.dataset.cancel);',
                       'cancellingAgentJobs.delete(b.dataset.cancel);'):
            self.assertIn(marker, js)
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('const busyAgents = new Set();',
                       'busyAgents.has(a.agent_id) || savingSettings || discardingSettings',
                       'if (b.disabled || busyAgents.has(b.dataset.agentEdit) || savingSettings',
                       'busyAgents.add(b.dataset.agentEdit);',
                       'busyAgents.delete(b.dataset.agentEdit);',
                       'if (b.disabled || busyAgents.has(b.dataset.revoke) || savingSettings',
                       'busyAgents.add(b.dataset.revoke);',
                       'busyAgents.delete(b.dataset.revoke);'):
            self.assertIn(marker, settings)

    def test_advanced_cancel_and_settings_rerender_guards(self):
        # 高度操作中はエージェントジョブのキャンセルも止め、再描画で
        # 作り直した行が再有効化も無効のまま残ることもない。設定の
        # 保存・破棄中も編集・削除・名前変更・失効を再描画で再有効化
        # せず、完了後は現在の行を戻す（タスクAJ）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('"#agent-file-rows button,[data-cancel]")]',
                       'if (!cancellingAgentJobs.has(b.dataset.cancel)) '
                       'b.disabled = false;',
                       'x.dataset.cancel === b.dataset.cancel && '
                       '!advancedRunning'):
            self.assertIn(marker, js)
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('savingSettings || discardingSettings || '
                       'registeringAgent || busyAgents.size ? " disabled"',
                       'if (b.disabled || savingSettings || '
                       'discardingSettings || registeringAgent || '
                       'busyAgents.size) return;',
                       'function restoreSettingsRowButtons() {',
                       'restoreSettingsRowButtons();'):
            self.assertIn(marker, settings)

    def test_agent_operations_block_settings_save_discard(self):
        # エージェント登録・名前変更・失効と設定保存・破棄を重ねると、
        # 完了後の再読込や結果表示が互いを上書きする。登録中は設定入力も
        # 固定し、保存・破棄・接続先保存は完了まで止める（タスクAK）。
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        for marker in ('let registeringAgent = false;',
                       'registeringAgent || busyAgents.size > 0',
                       'savingSettings || discardingSettings || registeringAgent',
                       'registeringAgent = true;',
                       'const restoreControls = freezeSettingsControls();',
                       'registeringAgent = false;',
                       'エージェント操作の実行中は設定を保存できません',
                       'busyAgents.add(b.dataset.agentEdit);\n      refreshDirty();',
                       'busyAgents.add(b.dataset.revoke);\n      refreshDirty();'):
            self.assertIn(marker, settings)

    def test_agent_operations_block_ssh_github_edit_delete_rerender(self):
        # 登録・名前変更・失効中に「状態を更新」等で設定一覧が再描画
        # されても、SSH／GitHubの編集・削除が再有効化されて実行中の
        # 操作と重ならない。完了時の行復旧でも実行中は戻さない
        # （タスクAL）。
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        self.assertEqual(
            settings.count('registeringAgent || busyAgents.size ? " disabled"'),
            4)
        self.assertEqual(
            settings.count(
                'discardingSettings || registeringAgent || busyAgents.size) '
                'return;'),
            4)
        self.assertIn(
            'if (!registeringAgent && !busyAgents.size) b.disabled = false;',
            settings)

    def test_github_buttons_disabled_until_source_selected(self):
        # ソース未登録・未選択の初期状態では検証・出口操作を押しても
        # エラーになるだけなので、接続確認と同じく無効化して理由を
        # title で示す。状態取得・選択変更・操作完了で再判定し、
        # 実行中は戻さない（タスクAM）。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        for bid in ('github-verify', 'github-exit-status',
                    'github-branch-create', 'github-pr-create',
                    'github-pr-merge', 'github-branch-delete'):
            self.assertRegex(
                html, rf'id="{bid}"[^>]*disabled title="GitHubソースを'
                      '登録して選択すると実行できます"')
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('const noSource = !$("github-source").value;',
                       '$(id).disabled = busy || noSource;',
                       '"GitHubソースを登録して選択すると実行できます"',
                       'function syncGhButtons() '
                       '{ if (!ghBusy) setGhBusy(false); }',
                       '$("github-source").addEventListener('
                       '"change", syncGhButtons);',
                       'syncProbeButtons();\n  syncGhButtons();'):
            self.assertIn(marker, js)

    def test_models_load_double_guard_and_update_block(self):
        # ハッシュ遷移・再読み込み・更新確認が重なってもモデル一覧
        # 取得は1つだけにし、後発で先発を捨てて「確認中…」表示が
        # 残らないようにする。取得中の旧一覧から更新も始められない
        # （タスクAN）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('if (modelsUpdating || modelsLoading) return null;',
                       'if (modelsUpdating || modelsLoading) return;',
                       '$("models-reload").onclick = () => {\n'
                       '  if (modelsLoading || modelsUpdating) return;',
                       'markModelUpdateButtonsBusy(() => '
                       '"モデル一覧を取得中です");',
                       'if (!modelsUpdating) {\n'
                       '      clearModelUpdateButtonsBusy();'):
            self.assertIn(marker, js)

    def test_agent_jobs_refresh_and_advanced_mutual_exclusion(self):
        # ジョブ一覧の手動更新と高度操作を相互に止め、どちらが先に
        # 終わっても相手の実行中は更新ボタンを再有効化しない。
        # 監査検索のEnterはIME変換中には発火させない（タスクAO）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('if (agentJobsRefreshing || advancedRunning) '
                       'return;',
                       '$("agent-jobs-refresh").disabled = '
                       'advancedRunning;',
                       '$("agent-jobs-refresh").disabled = '
                       'agentJobsRefreshing;',
                       'location.hash === "#flow-agent" && '
                       '!advancedRunning',
                       'e.key === "Enter" && !e.isComposing'):
            self.assertIn(marker, js)

    def test_advanced_buttons_disabled_until_target_ready(self):
        # SSH対象未選択・エージェントID未入力では高度操作を押しても
        # エラーになるだけなので無効化して理由を title で示す。状態
        # 取得・選択変更・入力・操作完了で再判定し、完了処理が対象
        # 無しでも無条件に再有効化しない（タスクAP）。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        for bid in ('ssh-plan', 'ssh-run'):
            self.assertRegex(
                html, rf'id="{bid}" disabled title="SSH接続先を'
                      '登録して選択すると実行できます"')
        self.assertRegex(
            html, r'id="agent-submit" disabled title="エージェントIDを'
                  '入力すると投入できます"')
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('function syncAdvancedButtons() {',
                       'const noSsh = !$("ssh-target").value;',
                       'const noAgent = !$("agent-id").value.trim();',
                       '$(id).disabled = advancedRunning || noSsh;',
                       '$("agent-submit").disabled = '
                       'advancedRunning || noAgent;',
                       '$("agent-id").addEventListener('
                       '"input", syncAdvancedButtons);',
                       'syncGhButtons();\n  syncAdvancedButtons();'):
            self.assertIn(marker, js)
        self.assertNotIn(
            'ADVANCED_BUTTONS.forEach((id) => { $(id).disabled = false; });',
            js)

    def test_dynamic_row_remove_keeps_input_and_focus(self):
        # 適用ファイル・テストプロファイル・作業フォルダーの行削除は、
        # 同じ削除ボタンが並ぶため対象名入りの読み上げ名にし、入力済み
        # の行は確認なしに消さない。追加時は新しい行の先頭欄へ、削除
        # 後は隣の行か追加ボタンへフォーカスを移す（タスクAQ）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('function addApplyFileRow(containerId, '
                       'focusPath = false) {',
                       '`適用ファイル「${path}」を削除`',
                       'pathInput.addEventListener("input", '
                       'syncRemoveLabel);',
                       '"入力した内容は消えます。"',
                       'row.nextElementSibling?.querySelector('
                       '".apply-path")',
                       'addApplyFileRow("ssh-file-rows", true)',
                       'if (focusPath) pathInput.focus();'):
            self.assertIn(marker, js)
        settings = (ROOT / 'remote-settings.js').read_text(
            encoding='utf-8')
        for marker in ('`テストプロファイル「${n.value.trim()}」行を削除`',
                       '"を削除しますか？入力したプロファイル名と'
                       'コマンドは消えます。"',
                       'addProfileRow(b.dataset.profileAdd, "", [], true)',
                       '`作業フォルダー「${n.value.trim()}」行を削除`',
                       '"を削除しますか？入力した作業名とパスは消えます。"',
                       'addAgentWorkspace("", "", true)',
                       'if (focusName) n.focus();'):
            self.assertIn(marker, settings)

    def test_backup_audit_grant_disabled_reasons(self):
        # バックアップ作成・監査ページ送り・資源割当保存が押せない
        # 理由（未指定・作成中・検索中・端・未読込）を title で示す
        # （タスクAR）。
        html = (ROOT / 'remote.html').read_text(encoding='utf-8')
        for marker in ('id="backup-create" class="primary" disabled '
                       'title="バックアップ状態を確認すると使えます"',
                       'id="audit-prev" disabled title="検索すると使えます"',
                       'id="audit-next" disabled title="検索すると使えます"',
                       'title="対象ユーザーを読み込むと使えます'):
            self.assertIn(marker, html)
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('function syncBackupCreate() {',
                       '"保存先が未指定です。下の「保存先・定期実行の'
                       '設定方法」で指定してください"',
                       'function syncAuditPaging() {',
                       '"これより新しい記録はありません"',
                       '"これより古い記録はありません"',
                       'const prevTitle = $("audit-prev").title;'):
            self.assertIn(marker, js)
        settings = (ROOT / 'remote-settings.js').read_text(
            encoding='utf-8')
        for marker in ('$("grant-save").title = savingGrants ? '
                       '"資源割当を保存中です"',
                       ': loadingGrants ? "資源割当を読み込み中です"',
                       '$("grant-reload").title = busy ? '
                       '"資源割当を処理中です"'):
            self.assertIn(marker, settings)

    def test_probe_advanced_github_disabled_reasons(self):
        # 接続確認・高度操作・適用ファイル行追加・ジョブ一覧更新・
        # GitHub操作・状態更新が押せない理由（実行中・対象未準備）を
        # title で示し、実行中に初期文言が残らないようにする（タスクAT）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('sshProbeRunning ? "接続確認中です"',
                       'agentProbeRunning ? "接続確認中です"',
                       '"高度操作の実行中は接続確認できません"',
                       'advancedRunning ? "高度操作を実行中です"',
                       '"高度操作の実行中は適用ファイル行を追加できません"',
                       'function syncAgentJobsRefreshTitle() {',
                       '"ジョブ一覧を更新中です"',
                       '"高度操作の実行中はジョブ一覧を更新できません"',
                       'busy ? "GitHub操作を実行中です"',
                       '$("refresh").title = "状態を更新中です";',
                       '$("refresh").setAttribute("aria-busy", "true");'):
            self.assertIn(marker, js)

    def test_settings_and_search_disabled_reasons(self):
        # 設定保存・破棄と、バックアップ再読込・監査検索・モデル
        # 一覧／更新確認が押せない理由を title で示し、モデル更新
        # ボタンの読み上げ名に対象モデルを入れる（タスクAS）。
        settings = (ROOT / 'remote-settings.js').read_text(
            encoding='utf-8')
        for marker in ('const busyReason = savingSettings ? '
                       '"設定を保存中です"',
                       '$("settings-save").title = busyReason',
                       '"登録・編集フォームの入力を先に一覧へ反映するか、'
                       '入力を取り消してください"',
                       '"未保存の設定変更はありません"',
                       '$("settings-discard").title = busyReason',
                       '"破棄する未保存の変更はありません"'):
            self.assertIn(marker, settings)
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('$("backup-reload").title = '
                       '"バックアップ状態を再読み込み中です";',
                       '$("audit-search").title = "監査ログを検索中です";',
                       'function syncModelsButtons() {',
                       'modelsUpdating ? "モデルを更新中です"',
                       'modelsLoading ? "モデル一覧を取得中です"',
                       '"\' aria-label=\'モデル「" + htmlText(m.alias)'):
            self.assertIn(marker, js)

    def test_settings_editor_buttons_disabled_reasons(self):
        # 登録・編集フォームの保存・登録・行追加／削除・入力取消は、
        # 保存・破棄・登録・名前変更／失効中と権限なしでは理由付きで
        # 止め、行削除の対象名入りtitleは完了後に戻す（タスクAU）。
        settings = (ROOT / 'remote-settings.js').read_text(
            encoding='utf-8')
        for marker in ('const editorReason = busyReason',
                       '"現在の権限では設定を変更できません"',
                       '"#set-ssh-add,#set-gh-add,#set-agent-register,"',
                       '"[data-profile-add],[data-discard-editor],'
                       '#agent-workspace-add,"',
                       '".profile-row button,.workspace-row button"',
                       'b.disabled = !!editorReason;',
                       'b.title = editorReason || '
                       'b.dataset.enabledTitle || "";',
                       'remove.dataset.enabledTitle = label;'):
            self.assertIn(marker, settings)
        self.assertEqual(
            settings.count('remove.dataset.enabledTitle = label;'), 2)


    def test_model_update_buttons_busy_reasons(self):
        # モデル一覧取得・更新中は更新ボタンへ理由を title で示し、
        # 実行中で止めたものだけ完了時に戻す。最新・エラー等で
        # 元々止まっていたボタンは上書き・再有効化しない（タスクAV）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('function markModelUpdateButtonsBusy(reasonFor) {',
                       'if (b.title && !b.dataset.modelsBusy) return;',
                       'b.dataset.modelsBusy = "1";',
                       'function clearModelUpdateButtonsBusy() {',
                       '"[data-model-update][data-models-busy]"',
                       'markModelUpdateButtonsBusy(() => '
                       '"モデル一覧を取得中です");',
                       '"このモデルを更新中です"',
                       '"別のモデルを更新中です。完了を待ってください"',
                       'clearModelUpdateButtonsBusy();'):
            self.assertIn(marker, js)
        self.assertEqual(js.count('clearModelUpdateButtonsBusy();'), 2)

    def test_backup_failure_names_destination_and_next_step(self):
        # バックアップ失敗時は保存先と確認手順を示し、保存先が
        # 読めない状態は「未指定」と取り違えない（タスクAW）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        remote = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
        for marker in ('function agentAgeText(seconds) {',
                       'return "約" + Math.floor(seconds / 60) + "分前";',
                       'return "約" + Math.floor(seconds / 86400) + "日前";',
                       'Number.isFinite(a.stale_seconds) ? a.stale_seconds',
                       'return age ? when + "（" + age + "）" : when;'):
            self.assertIn(marker, js)
        # 設定側の一覧も同じ関数を使うため、両表で鮮度表示がそろう。
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
        self.assertIn('esc(agentLastSeen(a))', settings)

    def test_audit_search_failure_explains_stale_list_and_retry(self):
        # 監査ログ検索の失敗は生エラーだけにせず、表示中が前回検索分
        # か初回未表示かと、権限確認・再検索の次アクションを示す
        # （タスクBE）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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
        # URL検証は登録確認ダイアログより前に行う。
        self.assertLess(js.index('サーバーURLは https://'),
                        js.index('エージェント「${name}」を登録し'))

    def test_agent_jobs_load_failure_explains_stale_and_retry(self):
        # 端末ジョブ一覧の取得失敗は生エラーだけにせず、表示中が
        # 前回取得分か切替前の端末分か初回未表示かと次アクションを
        # 示す。初回表示で一覧だけ失敗した場合に状態取得失敗と
        # 誤表示しない。キャンセル要求の失敗も対象と次アクションを
        # 示す（タスクBH）。
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        settings = (ROOT / 'remote-settings.js').read_text(
            encoding='utf-8')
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
        js = (ROOT / "remote.js").read_text(encoding="utf-8")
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
        js = (ROOT / "remote.js").read_text(encoding="utf-8")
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
        js = (ROOT / "remote.js").read_text(encoding="utf-8")
        for marker in ('accountLabel = "主体表示の取得失敗: " + e.message +',
                       '"。ログイン主体と権限は確認できていません。"',
                       '"接続を確認して「状態を更新」を押してください"',
                       'el.title = accountLabel.startsWith'
                       '("主体表示の取得失敗")'):
            self.assertIn(marker, js)
        self.assertNotIn('accountLabel = "主体表示の取得失敗";', js)
        settings = (ROOT / "remote-settings.js").read_text(
            encoding="utf-8")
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
        js = (ROOT / "remote.js").read_text(encoding="utf-8")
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
        settings = (ROOT / "remote-settings.js").read_text(
            encoding="utf-8")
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
        settings = (ROOT / "remote-settings.js").read_text(
            encoding="utf-8")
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        settings = (ROOT / 'remote-settings.js').read_text(
            encoding='utf-8')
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
        settings = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        js = (ROOT / 'remote.js').read_text(encoding='utf-8')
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
        css = (ROOT / 'remote.css').read_text(encoding='utf-8')
        js = (ROOT / 'remote-settings.js').read_text(encoding='utf-8')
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


