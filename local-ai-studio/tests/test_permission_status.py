# 許可可視化（DESIGN_RECORD §51、D-03）の回帰テスト。
import os
import unittest
from unittest.mock import patch

from studio.permission_status import permission_status


def _by(rows, scope, key):
    return next(r for r in rows if r['scope'] == scope and r['key'] == key)


class PermissionStatusTest(unittest.TestCase):
    def test_existing_test_edits_is_listed(self):
        rows = permission_status(
            {'development': {'allow_existing_test_edits': True}})
        row = _by(rows, 'development', 'allow_existing_test_edits')
        self.assertTrue(row['configured'])
        self.assertTrue(row['effective'])

    def test_git_push_configured_but_git_tools_off(self):
        rows = permission_status({'development': {
            'git_tools': False, 'allow_git_push': True}})
        row = _by(rows, 'development', 'allow_git_push')
        self.assertTrue(row['configured'])
        self.assertFalse(row['effective'])
        self.assertIn('git_tools', row['reason'])

    def test_host_test_needs_env(self):
        config = {'development': {'allow_host_test_execution': True}}
        with patch.dict(os.environ, {}, clear=True):
            row = _by(permission_status(config), 'development',
                      'allow_host_test_execution')
            self.assertFalse(row['effective'])
            self.assertIn('LOCALAI_ENABLE_UNSANDBOXED_TESTS', row['reason'])
        with patch.dict(os.environ,
                        {'LOCALAI_ENABLE_UNSANDBOXED_TESTS': '1'}):
            row = _by(permission_status(config), 'development',
                      'allow_host_test_execution')
            self.assertTrue(row['effective'])
            self.assertEqual(row['reason'], '')

    def test_remote_nested_permissions(self):
        config = {'development': {'remote': {
            'allow_ssh': False,
            'ssh_targets': {'example': {'allowed': True,
                                        'allow_public_host': True}},
            'allow_github_source': True,
            'github_sources': {'example': {
                'allow_check_execution': True,
                'allow_github_write': True}}}}}
        with patch.dict(os.environ, {}, clear=True):
            rows = permission_status(config)
        self.assertFalse(_by(rows, 'ssh_target:example',
                             'allowed')['effective'])
        self.assertFalse(_by(rows, 'ssh_target:example',
                             'allow_public_host')['effective'])
        # check実行はホスト試験の二重ゲートが欠けるため実効無効。
        self.assertFalse(_by(rows, 'github_source:example',
                             'allow_check_execution')['effective'])
        self.assertTrue(_by(rows, 'github_source:example',
                            'allow_github_write')['effective'])

    def test_unknown_allow_key_is_not_dropped(self):
        rows = permission_status(
            {'development': {'allow_future_thing': True}})
        row = _by(rows, 'development', 'allow_future_thing')
        self.assertTrue(row['configured'])
        self.assertIsNone(row['effective'])
        self.assertIn('不明', row['reason'])

    def test_broken_config_does_not_raise(self):
        self.assertTrue(permission_status(None))
        self.assertTrue(permission_status({'development': 'broken'}))


if __name__ == '__main__':
    unittest.main()
