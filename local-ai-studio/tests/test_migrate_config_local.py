"""config.json へ書かれたユーザ設定を config.local.json へ移すツールのテスト。"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import local_config
import migrate_config_local as migrate


def _defaults():
    return {'models': {'qwen': 'x'},
            'development': {
                'git_tools': False, 'allow_auto_promote': False,
                'remote': {'allow_ssh': False,
                           'ssh_targets': {'old': {'host': '192.168.1.1'}},
                           'github_sources': {}}}}


def _current():
    # 旧保存で配布 config.json へ書かれてしまった状態。
    return {'models': {'qwen': 'x'},
            'development': {
                'git_tools': True, 'allow_auto_promote': False,
                'remote': {'allow_ssh': True,
                           'ssh_targets': {'mine': {
                               'host': '192.168.1.10',
                               'key_file': 'C:/Users/x/.ssh/id_rsa'}},
                           'github_sources': {}}}}


class MigrateConfigLocalTest(unittest.TestCase):
    def _base(self, tmp, local=None):
        base = Path(tmp) / 'local-ai-studio'
        base.mkdir(parents=True)
        (base / 'config.json').write_text(json.dumps(_current()),
                                          encoding='utf-8')
        defaults = Path(tmp) / 'defaults.json'
        defaults.write_text(json.dumps(_defaults()), encoding='utf-8')
        if local is not None:
            (base / 'config.local.json').write_text(json.dumps(local),
                                                    encoding='utf-8')
        return base, defaults

    def test_dry_run_writes_nothing_and_hides_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, defaults = self._base(tmp)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = migrate.main(['--base', str(base),
                                   '--defaults', str(defaults)])
            self.assertEqual(rc, 0)
            self.assertFalse((base / 'config.local.json').exists())
            text = out.getvalue()
            self.assertIn('development.git_tools', text)
            # 鍵パス等の値は表示しない。
            self.assertNotIn('id_rsa', text)
            self.assertNotIn('192.168.1.10', text)

    def test_apply_preserves_effective_config_and_never_writes_distributed(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_old = {'development': {'allow_auto_promote': True}}
            base, defaults = self._base(tmp, local=local_old)
            distributed_before = (base / 'config.json').read_bytes()
            effective_before = local_config.load(base)
            with redirect_stdout(io.StringIO()):
                rc = migrate.main(['--base', str(base),
                                   '--defaults', str(defaults), '--apply'])
            self.assertEqual(rc, 0)
            # ツール自体は配布 config.json を書き換えない。
            self.assertEqual((base / 'config.json').read_bytes(),
                             distributed_before)
            # 配布を復元した状態でも有効設定が一致する。
            (base / 'config.json').write_text(json.dumps(_defaults()),
                                              encoding='utf-8')
            self.assertEqual(local_config.load(base), effective_before)
            remote = effective_before['development']['remote']
            self.assertEqual(sorted(remote['ssh_targets']), ['mine'])
            self.assertTrue(
                effective_before['development']['allow_auto_promote'])

    def test_unrepresentable_deletion_warns(self):
        defaults = _defaults()
        current = _current()
        del current['models']
        _, _, deletions = migrate.build_migration(defaults, current, {})
        self.assertEqual(deletions, ['models'])

    def test_no_diff_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'config.json').write_text(json.dumps(_defaults()),
                                              encoding='utf-8')
            defaults = base / 'defaults.json'
            defaults.write_text(json.dumps(_defaults()), encoding='utf-8')
            with redirect_stdout(io.StringIO()):
                rc = migrate.main(['--base', str(base),
                                   '--defaults', str(defaults), '--apply'])
            self.assertEqual(rc, 0)
            self.assertFalse((base / 'config.local.json').exists())


if __name__ == '__main__':
    unittest.main()
