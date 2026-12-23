"""保持期間（監査ログ日次ローテーション / worktree自動削除）のテスト。

確認すること:
- 監査ログは日次ファイルへ分割され、保持期間（既定90日）を過ぎた
  日次ファイルだけが消える。旧形式・未来日付・他名義は消えない。
- worktreeは保持期間（既定7日）を過ぎ、変更が残っておらず、
  実行中でないものだけが自動削除される。dirty・実行中・未登録・
  作成時刻不明は残る。
実SSH・実ネットワークは使わない（ローカルgitのみ）。
"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent.client_agent import FixedOperations  # noqa: E402

from studio.github_source import GitHubSource, GitHubSourceConfig  # noqa: E402
from studio.remote_ops import AuditLog, OpRequest, Operation  # noqa: E402
from studio.remote_settings import (SettingsError,  # noqa: E402
                                    validate_remote_settings)
from studio.retention import (append_daily_jsonl, dated_log_path,  # noqa: E402
                              prune_dated_logs, validate_retention_days)

DAY = 86400


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args],
                          capture_output=True, text=True, check=True).stdout


def init_repo(root):
    root.mkdir(parents=True)
    git(root, 'init', '-q', '-b', 'main')
    git(root, 'config', 'user.name', 'Tester')
    git(root, 'config', 'user.email', 'tester@example.invalid')
    git(root, 'config', 'commit.gpgsign', 'false')
    (root / 'a.py').write_text('VALUE = 1\n', encoding='utf-8')
    git(root, 'add', '.')
    git(root, 'commit', '-qm', '初期コミット')
    return git(root, 'rev-parse', 'HEAD').strip()


def backdate_tree(root, when):
    """配下すべてのmtimeを when へ戻す（深い順にディレクトリも）。"""
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            os.utime(Path(dirpath) / name, (when, when))
        os.utime(dirpath, (when, when))


class RetentionValidationTest(unittest.TestCase):
    def test_defaults_and_invalid(self):
        self.assertEqual(validate_retention_days(None, default=14), 14)
        self.assertEqual(validate_retention_days(30), 30)
        for bad in (0, -1, True, '14', 1.5, 3651):
            with self.assertRaises(ValueError, msg=repr(bad)):
                validate_retention_days(bad)


class AuditRotationTest(unittest.TestCase):
    def test_daily_split_and_legacy_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'remote-audit.jsonl'
            legacy = base
            legacy.write_text('{"old": true}\n', encoding='utf-8')
            moments = iter([
                datetime(2026, 12, 13, 23, 59, tzinfo=timezone.utc),
                datetime(2026, 12, 14, 0, 1, tzinfo=timezone.utc)])
            audit = AuditLog(base, clock=lambda: next(moments))
            request = OpRequest(Operation.PROBE, job_id='job1')
            audit.started(request, target='t')
            audit.finished(request, _FakeResult(), target='t')
            day1 = Path(tmp) / 'remote-audit-2026-12-13.jsonl'
            day2 = Path(tmp) / 'remote-audit-2026-12-14.jsonl'
            self.assertIn('started', day1.read_text(encoding='utf-8'))
            self.assertIn('finished', day2.read_text(encoding='utf-8'))
            # 旧形式は消えず、追記もされない。
            self.assertEqual(legacy.read_text(encoding='utf-8'),
                             '{"old": true}\n')
            self.assertEqual(audit.retention_days, 90)

    def test_prune_only_expired_dated(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'remote-audit.jsonl'
            today = datetime(2026, 12, 20, tzinfo=timezone.utc).date()
            names = {
                'remote-audit.jsonl': True,               # 旧形式: 保持
                'remote-audit-2026-12-20.jsonl': True,    # 当日
                'remote-audit-2026-12-07.jsonl': True,    # 14日分に含む
                'remote-audit-2026-12-06.jsonl': False,   # 期限切れ
                'remote-audit-2026-11-01.jsonl': False,   # 期限切れ
                'remote-audit-2027-01-01.jsonl': True,    # 未来日付
                'remote-audit-2026-13-40.jsonl': True,    # 実在しない日付
                'other-2026-11-01.jsonl': True,           # 他名義
                'remote-settings-audit-2026-11-01.jsonl': True,
            }
            for name in names:
                (Path(tmp) / name).write_text('x\n', encoding='utf-8')
            removed = prune_dated_logs(base, 14, today=today)
            self.assertEqual(sorted(removed),
                             ['remote-audit-2026-11-01.jsonl',
                              'remote-audit-2026-12-06.jsonl'])
            for name, kept in names.items():
                self.assertEqual((Path(tmp) / name).exists(), kept, name)

    def test_configurable_retention_on_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'audit.jsonl'
            old = dated_log_path(base, datetime(
                2026, 12, 10, tzinfo=timezone.utc).date())
            old.write_text('x\n', encoding='utf-8')
            moment = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
            # 保持3日: 12/10 は範囲外（12/11〜13）で消える。
            append_daily_jsonl(base, {'a': 1}, 3, moment=moment)
            self.assertFalse(old.exists())
            self.assertTrue(dated_log_path(base, moment.date()).exists())
            with self.assertRaises(ValueError):
                AuditLog(base, retention_days=0)


class _FakeResult:
    status = 'succeeded'
    duration_ms = 1
    target_sha = None
    error_message = None


class SettingsRetentionTest(unittest.TestCase):
    def test_defaults_and_validation(self):
        remote = validate_remote_settings({})
        self.assertEqual(remote['audit_retention_days'], 90)
        self.assertEqual(remote['worktree_retention_days'], 7)
        remote = validate_remote_settings(
            {'audit_retention_days': 30, 'worktree_retention_days': 3})
        self.assertEqual(remote['audit_retention_days'], 30)
        self.assertEqual(remote['worktree_retention_days'], 3)
        for bad in ({'audit_retention_days': 0},
                    {'worktree_retention_days': '7'},
                    {'audit_retention_days': True}):
            with self.assertRaises(SettingsError, msg=repr(bad)):
                validate_remote_settings(bad)

    def test_github_source_retention_override_only_when_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = {'repository_root': str(Path(tmp) / 'repo'),
                      'worktree_root': str(Path(tmp) / 'wt'),
                      'branch': 'feat/x'}
            remote = validate_remote_settings(
                {'github_sources': {'s': source}})
            # 個別指定なしでは全体設定が効くようキーを残さない。
            self.assertNotIn('worktree_retention_days',
                             remote['github_sources']['s'])
            remote = validate_remote_settings({'github_sources': {'s': {
                **source, 'worktree_retention_days': 21}}})
            self.assertEqual(
                remote['github_sources']['s']['worktree_retention_days'], 21)
            with self.assertRaises(SettingsError):
                validate_remote_settings({'github_sources': {'s': {
                    **source, 'worktree_retention_days': 0}}})


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class GitHubWorktreeCleanupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.local = self.tmp / 'local'
        self.head = init_repo(self.local)
        self.worktrees = self.tmp / 'worktrees'
        self.worktrees.mkdir()
        self.source = GitHubSource(GitHubSourceConfig(
            repository_root=self.local, worktree_root=self.worktrees,
            branch='feat/x', remote='origin', enabled=True))
        self.now0 = time.time()

    def add_worktree(self, job_id, age_days):
        path = self.worktrees / job_id
        git(self.local, 'worktree', 'add', '--detach', '-q',
            str(path), self.head)
        backdate_tree(path, self.now0 - age_days * DAY)
        return path

    def test_expired_clean_removed_others_kept(self):
        expired = self.add_worktree('expired', 8)
        recent = self.add_worktree('recent', 6)
        boundary = self.add_worktree('boundary', 7)  # ちょうど7日は保持
        dirty = self.add_worktree('dirty', 30)
        (dirty / 'a.py').write_text('VALUE = 2\n', encoding='utf-8')
        backdate_tree(dirty, self.now0 - 30 * DAY)
        active = self.add_worktree('active', 30)
        locked = self.add_worktree('locked', 30)
        git(self.local, 'worktree', 'lock', str(locked))
        unregistered = self.worktrees / 'unregistered'
        unregistered.mkdir()
        backdate_tree(unregistered, self.now0 - 30 * DAY)

        result = self.source.cleanup_expired_worktrees(
            active_job_ids={'active'}, now=self.now0)
        self.assertEqual(result['removed'], ['expired'])
        self.assertEqual(result['retention_days'], 7)
        reasons = {s['job_id']: s['reason'] for s in result['skipped']}
        self.assertEqual(reasons['recent'], 'within_retention')
        self.assertEqual(reasons['boundary'], 'within_retention')
        self.assertEqual(reasons['dirty'], 'dirty')
        self.assertEqual(reasons['active'], 'active')
        self.assertEqual(reasons['locked'], 'locked')
        self.assertEqual(reasons['unregistered'], 'unregistered')
        self.assertFalse(expired.exists())
        for kept in (recent, boundary, dirty, active, locked, unregistered):
            self.assertTrue(kept.exists(), kept)
        # 既存作業ツリーは不変。
        self.assertEqual((self.local / 'a.py').read_text(encoding='utf-8'),
                         'VALUE = 1\n')

    def test_configurable_retention(self):
        path = self.add_worktree('old-ish', 8)
        source = GitHubSource(GitHubSourceConfig(
            repository_root=self.local, worktree_root=self.worktrees,
            branch='feat/x', remote='origin', enabled=True,
            worktree_retention_days=30))
        result = source.cleanup_expired_worktrees()
        self.assertEqual(result['removed'], [])
        self.assertTrue(path.exists())
        with self.assertRaises(Exception):
            GitHubSourceConfig(
                repository_root=self.local, worktree_root=self.worktrees,
                branch='feat/x', worktree_retention_days=0)


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class ClientWorktreeCleanupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'proj'
        self.head = init_repo(self.root)
        self.config = {
            'server_url': 'https://example.invalid',
            'agent_id': 'agent-test', 'token': 'token-test',
            'workspaces': {'proj': str(self.root)},
            'worktree_root': str(self.base / 'worktrees'),
            'state_dir': str(self.base / 'state'),
            'test_profiles': {},
        }
        self.ops = FixedOperations(self.config)

    def create(self, worktree_id):
        result = self.ops.execute('create_worktree', {
            'workspace': 'proj', 'worktree_id': worktree_id,
            'base_sha': self.head})
        self.assertTrue(result['ok'], result)
        return Path(self.ops._load_registry()[worktree_id]['path'])

    def backdate_registry(self, worktree_id, age_days):
        registry = self.ops._load_registry()
        registry[worktree_id]['created_at'] = time.time() - age_days * DAY
        self.ops._save_registry(registry)

    def test_expired_clean_removed_dirty_and_running_kept(self):
        expired = self.create('expired')
        dirty = self.create('dirty')
        (dirty / 'a.py').write_text('VALUE = 2\n', encoding='utf-8')
        running = self.create('running')
        recent = self.create('recent')
        unknown = self.create('unknown')
        for wid, age in (('expired', 8), ('dirty', 30), ('running', 30),
                         ('recent', 6)):
            self.backdate_registry(wid, age)
        registry = self.ops._load_registry()
        del registry['unknown']['created_at']
        self.ops._save_registry(registry)
        # 実行中検査を模す（poll が None を返す間は実行中）。
        self.ops._running['running'] = _FakeProc()

        result = self.ops.cleanup_expired_worktrees()
        self.assertEqual(result['removed'], ['expired'])
        reasons = {s['worktree_id']: s['reason'] for s in result['skipped']}
        self.assertEqual(reasons['dirty'], 'remove_failed')
        self.assertEqual(reasons['running'], 'active')
        self.assertEqual(reasons['recent'], 'within_retention')
        self.assertEqual(reasons['unknown'], 'created_at_unknown')
        self.assertFalse(expired.exists())
        for kept in (dirty, running, recent, unknown):
            self.assertTrue(kept.exists(), kept)
        self.assertNotIn('expired', self.ops._load_registry())

    def test_auto_cleanup_on_startup_and_config(self):
        expired = self.create('expired')
        self.backdate_registry('expired', 8)
        # 再起動（再構築）時に自動で掃除される。
        ops2 = FixedOperations(self.config)
        self.assertEqual(ops2.last_worktree_cleanup['removed'], ['expired'])
        self.assertFalse(expired.exists())
        # 保持日数を長くすれば消えない。
        kept = self.create('kept')
        self.backdate_registry('kept', 8)
        ops3 = FixedOperations({**self.config,
                                'worktree_retention_days': 30})
        self.assertEqual(ops3.last_worktree_cleanup['removed'], [])
        self.assertTrue(kept.exists())
        with self.assertRaises(ValueError):
            FixedOperations({**self.config, 'worktree_retention_days': 0})


class _FakeProc:
    def poll(self):
        return None


if __name__ == '__main__':
    unittest.main()
