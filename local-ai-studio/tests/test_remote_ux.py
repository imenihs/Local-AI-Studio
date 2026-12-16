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
