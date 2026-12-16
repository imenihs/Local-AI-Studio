# -*- coding: utf-8 -*-
"""PR #2 Codex指摘 (2/5/7/16/18/24) の回帰テスト。

- 2: テストプロファイル選択時に全体 test_timeout_seconds が
  プロファイルの timeout_seconds を上書きしない (修復再実行も同じ経路)。
- 5: Agents.md のみ存在する場合も読み込む (case-sensitive FS)。
- 7/16: snapshot_self が agent パッケージとネストパッケージを含む。
- 18: config.local.json 上書きがある状態で UI 削除した SSH対象 /
  GitHubソースがマージで復活しない。
- 24: 最終改行のみの変更でも差分が空にならない。
"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import local_config
import studio.jobs.runner as runner
import studio.test_runner as test_runner
from studio.jobs.runner import JobRunnerMixin, make_diff
from studio.project_instructions import collect_instructions
from studio.remote_settings import RemoteSettingsStore
from studio.test_runner import snapshot_self


class ProfileTimeoutTest(unittest.TestCase):
    def _runner(self):
        class _R(JobRunnerMixin):
            config = {'development': {'test_timeout_seconds': 180}}
        return _R()

    def test_profile_timeout_not_overridden_by_global(self):
        captured = {}

        async def fake_profile(candidate, config, profile, timeout=None):
            captured['timeout'] = timeout
            return {'status': 'pass'}

        profile = {'name': 'default', 'workspace': 'ws',
                   'commands': [['python', '-c', 'pass']],
                   'timeout_seconds': 60}
        with patch.object(runner, 'run_test_profile', fake_profile):
            # runner 本体は全体値 180 を渡す。プロファイル経路では
            # それを捨て、プロファイル自身の 60 秒を使わせる。
            result = asyncio.run(self._runner()._run_verification_tests(
                Path('.'), profile, 180, ['a.py'], {}, False))
        self.assertEqual(result['status'], 'pass')
        self.assertIsNone(captured['timeout'])

    def test_run_test_profile_uses_profile_budget(self):
        remaining = {}

        async def fake_argv(argv, candidate, env, timeout, config=None):
            remaining['timeout'] = timeout
            return 'pass', 0, ''

        profile = {'name': 'default', 'workspace': 'ws',
                   'commands': [['python', '-c', 'pass']],
                   'timeout_seconds': 60}
        config = {'development': {'allow_host_test_execution': True}}
        with patch.dict(os.environ, {'LOCALAI_ENABLE_UNSANDBOXED_TESTS': '1'}), \
                patch.object(test_runner, '_run_argv', fake_argv):
            result = asyncio.run(
                test_runner.run_test_profile(Path('.'), config, profile, None))
        self.assertEqual(result['status'], 'pass')
        self.assertLessEqual(remaining['timeout'], 60)
        self.assertGreater(remaining['timeout'], 50)

    def test_regressions_still_get_global_timeout(self):
        captured = {}

        async def fake_regressions(candidate, config, timeout, **kwargs):
            captured['timeout'] = timeout
            return {'status': 'pass'}

        with patch.object(runner, 'run_regressions', fake_regressions):
            asyncio.run(self._runner()._run_verification_tests(
                Path('.'), None, 180, ['a.py'], {}, False))
        self.assertEqual(captured['timeout'], 180)


class AgentsMdOnlyTest(unittest.TestCase):
    def test_agents_md_only_is_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Agents.md').write_text('Agents固有の規約\n',
                                            encoding='utf-8')
            (root / 'src').mkdir()
            (root / 'src' / 'Agents.md').write_text('src規約\n',
                                                    encoding='utf-8')
            result = collect_instructions(root, ['src/a.py'])
            self.assertFalse(result['missing'])
            paths = [f['path'].casefold() for f in result['files']]
            self.assertEqual(paths, ['agents.md', 'src/agents.md'])
            self.assertIn('Agents固有の規約', result['text'])
            self.assertIn('src規約', result['text'])


class SnapshotSelfTest(unittest.TestCase):
    def test_agent_and_nested_packages_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'source'
            candidate = Path(tmp) / 'candidate'
            (root / 'agent').mkdir(parents=True)
            (root / 'studio' / 'jobs').mkdir(parents=True)
            candidate.mkdir()
            (root / 'config.json').write_text(
                json.dumps({'ollama_servers': []}), encoding='utf-8')
            (root / 'agent' / '__init__.py').write_text('', encoding='utf-8')
            (root / 'agent' / 'client_agent.py').write_text(
                'VALUE = 1\n', encoding='utf-8')
            (root / 'studio' / '__init__.py').write_text('', encoding='utf-8')
            (root / 'studio' / 'jobs' / '__init__.py').write_text(
                '', encoding='utf-8')
            (root / 'studio' / 'jobs' / 'runner.py').write_text(
                'VALUE = 2\n', encoding='utf-8')
            snapshot_self(root, candidate, {'models': {}})
            # tests.test_agent が import する agent パッケージ (指摘7)。
            self.assertTrue((candidate / 'agent' / 'client_agent.py').is_file())
            # ネストパッケージ (指摘16)。
            self.assertTrue(
                (candidate / 'studio' / 'jobs' / 'runner.py').is_file())


def _ssh_target(root='/srv/x'):
    return {'host': '192.168.1.50', 'port': 22, 'user': 'dev',
            'key_file': '/home/test/.ssh/id_ed25519',
            'project_root': root, 'allowed': True, 'test_profiles': {}}


def _github_source(base):
    return {'repository_root': str(Path(base) / 'repo'),
            'worktree_root': str(Path(base) / 'worktrees'),
            'branch': 'feat/example', 'remote': 'origin',
            'enabled': True, 'test_profiles': {}}


class RemoteDeletionTest(unittest.TestCase):
    def test_deleted_entries_do_not_resurrect_via_local_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'config.json').write_text(json.dumps({'development': {
                'remote': {
                    'allow_ssh': True,
                    'ssh_targets': {'old': _ssh_target(),
                                    'keep': _ssh_target()},
                    'allow_github_source': True,
                    'github_sources': {'oldsrc': _github_source(base),
                                       'keepsrc': _github_source(base)},
                }}}), encoding='utf-8')
            distributed_before = (base / 'config.json').read_bytes()
            (base / 'config.local.json').write_text(json.dumps(
                {'development': {'remote': {'allow_ssh': True}}}),
                encoding='utf-8')
            store = RemoteSettingsStore(base)
            saved = store.save({
                'allow_ssh': True,
                'ssh_targets': {'keep': _ssh_target(),
                                'localonly': _ssh_target('/srv/local')},
                'agent': {'enabled': False, 'lease_seconds': 120},
                'allow_github_source': True,
                'github_sources': {'keepsrc': _github_source(base)},
            })
            self.assertEqual(saved['saved_to'], 'config.local.json')
            self.assertIsNone(saved['config_backup'])
            # 保存直後の再読込でも、再起動時の local_config 読み込みでも
            # 削除した項目は復活せず、残した項目は残る。
            for merged in (store.load_merged_config(),
                           local_config.load(base)):
                remote = merged['development']['remote']
                self.assertEqual(sorted(remote['ssh_targets']),
                                 ['keep', 'localonly'])
                self.assertEqual(sorted(remote['github_sources']), ['keepsrc'])
            # 配布 config.json は一切書き換えない（削除は墓標で表す）。
            self.assertEqual((base / 'config.json').read_bytes(),
                             distributed_before)
            on_disk_local = json.loads(
                (base / 'config.local.json').read_text(
                    encoding='utf-8'))['development']['remote']
            self.assertIsNone(on_disk_local['ssh_targets']['old'])
            self.assertIsNone(on_disk_local['github_sources']['oldsrc'])
            # 削除した名前を再登録すれば墓標は消えて復活する。
            store.save({
                'allow_ssh': True,
                'ssh_targets': {'old': _ssh_target('/srv/back')},
                'agent': {'enabled': False, 'lease_seconds': 120},
                'allow_github_source': True,
                'github_sources': {},
            })
            remote = local_config.load(base)['development']['remote']
            self.assertEqual(sorted(remote['ssh_targets']), ['old'])
            self.assertEqual(remote['ssh_targets']['old']['project_root'],
                             '/srv/back')
            self.assertEqual(remote['github_sources'], {})
            self.assertEqual((base / 'config.json').read_bytes(),
                             distributed_before)


class MakeDiffFinalNewlineTest(unittest.TestCase):
    def test_final_newline_added(self):
        diff = make_diff('a\nb', 'a\nb\n', 'x.py')
        self.assertIn('-b\n\\ No newline at end of file\n', diff)
        self.assertIn('+b\n', diff)

    def test_final_newline_removed(self):
        diff = make_diff('a\nb\n', 'a\nb', 'x.py')
        self.assertIn('-b\n', diff)
        self.assertIn('+b\n\\ No newline at end of file\n', diff)

    def test_unchanged_and_crlf_only_are_empty(self):
        self.assertEqual(make_diff('a\n', 'a\n', 'x.py'), '')
        self.assertEqual(make_diff('a\r\n', 'a\n', 'x.py'), '')

    def test_changed_last_line_without_newline_not_merged(self):
        diff = make_diff('VALUE = 1', 'VALUE = 2', 'a.py')
        self.assertIn('-VALUE = 1\n\\ No newline at end of file\n', diff)
        self.assertIn('+VALUE = 2\n\\ No newline at end of file\n', diff)
        self.assertNotIn('-VALUE = 1+VALUE', diff)


if __name__ == '__main__':
    unittest.main()
