"""B方式の出口実行（固定作業ブランチ・PR・マージ・削除）のテスト。

GitHubの代替としてローカルbareリポジトリ（ブランチ作成・削除は
実git push）と、状態を持つ偽gh（PR作成・マージ）を使う。作業
ブランチはプロジェクト固定の1本（feat/work）で、マージ後に削除
して同名で作り直せること、検証合格記録（SHA+job_id）と束縛
されること、競合・同名・未検証では停止することを確認する。
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from studio.github_source import (GitHubSource, GitHubSourceConfig,
                                  GitHubSourceError)
from studio.remote_settings import SettingsError, validate_remote_settings

PYTHON_EXE = Path(sys.executable).name
BRANCH = 'feat/work'
PROFILES = {
    'default': {'commands': [[PYTHON_EXE, '-B', '-c',
                              'import a; assert a.VALUE == 2; print("ok")']],
                'timeout_seconds': 30},
    'failing': {'commands': [[PYTHON_EXE, '-B', '-c',
                              'import sys; sys.exit(3)']],
                'timeout_seconds': 30},
}


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args],
                          capture_output=True, text=True, check=True).stdout


def configure(root):
    git(root, 'config', 'user.name', 'Tester')
    git(root, 'config', 'user.email', 'tester@example.invalid')
    git(root, 'config', 'commit.gpgsign', 'false')


class FakeGh:
    """gh CLI の代替。PR状態を持ち、呼び出しを記録する。"""

    def __init__(self, head_tip):
        self.head_tip = head_tip  # () -> 現在の作業ブランチ先端SHA
        self.prs = []
        self.calls = []
        self.merge_commit_sha = 'f' * 40

    def runner(self, args):
        self.calls.append(list(args))
        if args[:2] == ['pr', 'list']:
            return 0, json.dumps(self.prs), ''
        if args[:2] == ['pr', 'create']:
            number = len(self.prs) + 1
            pr = {'number': number, 'state': 'OPEN',
                  'url': f'https://github.com/example/repo/pull/{number}',
                  'title': args[args.index('--title') + 1],
                  'body': args[args.index('--body') + 1],
                  'headRefOid': self.head_tip(),
                  'baseRefName': 'main', 'headRefName': BRANCH,
                  'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN',
                  'mergedAt': None, 'mergeCommit': None, 'isDraft': False}
            self.prs.append(pr)
            return 0, pr['url'] + '\n', ''
        if args[:2] == ['pr', 'view']:
            pr = self._find(int(args[2]))
            return (0, json.dumps(pr), '') if pr else (1, '', 'not found')
        if args[:2] == ['pr', 'merge']:
            pr = self._find(int(args[2]))
            if not pr or pr['state'] != 'OPEN':
                return 1, '', 'not open'
            pinned = args[args.index('--match-head-commit') + 1]
            if pinned != pr['headRefOid']:
                return 1, '', 'head commit mismatch'
            pr['state'] = 'MERGED'
            pr['mergedAt'] = '2026-12-13T00:00:00Z'
            pr['mergeCommit'] = {'oid': self.merge_commit_sha}
            return 0, 'merged\n', ''
        return 1, '', f'unknown gh args: {args}'

    def _find(self, number):
        return next((p for p in self.prs if p['number'] == number), None)


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class GitHubExitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

        # 基底ブランチだけがremoteにある状態から始める。
        seed = self.tmp / 'seed'
        seed.mkdir()
        git(seed, 'init', '-q', '-b', 'main')
        configure(seed)
        (seed / 'a.py').write_text('VALUE = 1\n')
        git(seed, 'add', '.')
        git(seed, 'commit', '-qm', '初期コミット')
        self.base_sha = git(seed, 'rev-parse', 'HEAD').strip()
        self.seed = seed

        self.bare = self.tmp / 'remote.git'
        git(self.tmp, 'init', '-q', '--bare', '-b', 'main', str(self.bare))
        git(seed, 'remote', 'add', 'origin', str(self.bare))
        git(seed, 'push', '-q', 'origin', 'main')

        self.local = self.tmp / 'local'
        git(self.tmp, 'clone', '-q', str(self.bare), str(self.local))
        configure(self.local)
        (self.local / 'a.py').write_text('VALUE = 99  # 未コミット\n')
        self.local_status = git(self.local, 'status', '--short')

        self.config = GitHubSourceConfig(
            repository_root=self.local, worktree_root=self.tmp / 'worktrees',
            branch=BRANCH, base_branch='main', remote='origin',
            base_sha=self.base_sha, enabled=True, allow_check_execution=True,
            allow_github_write=True, github_repo='example/repo',
            test_profiles=PROFILES,
            verification_record_path=self.tmp / 'records' / 'verification.json',
            exit_record_path=self.tmp / 'records' / 'exit.json')
        self.source = GitHubSource(self.config)
        self.gh = FakeGh(lambda: self.remote_tip(BRANCH))
        self.source.gh_runner = self.gh.runner
        self.work_sha = None

    def remote_tip(self, branch):
        result = subprocess.run(
            ['git', '-C', str(self.bare), 'rev-parse', '--verify', '--quiet',
             f'refs/heads/{branch}'], capture_output=True, text=True)
        return result.stdout.strip() or None

    def assert_local_untouched(self):
        self.assertEqual(git(self.local, 'status', '--short'),
                         self.local_status)
        self.assertEqual(git(self.local, 'branch', '--show-current').strip(),
                         'main')

    def create_branch_and_work(self, job_id='job-1'):
        """固定ブランチ作成→編集push→検証合格まで進める。"""
        created = self.source.create_work_branch(
            self.base_sha, job_id, confirm=True)
        self.assertTrue(created['executed'])
        git(self.seed, 'checkout', '-qb', BRANCH)
        (self.seed / 'a.py').write_text('VALUE = 2\n')
        git(self.seed, 'commit', '-qam', '値を2へ変更')
        self.work_sha = git(self.seed, 'rev-parse', 'HEAD').strip()
        git(self.seed, 'push', '-q', 'origin', BRANCH)
        self.source.fetch_sha(self.work_sha)
        self.source.create_worktree(self.work_sha, job_id)
        result = self.source.run_checks_in_worktree(
            job_id, 'default', expected_sha=self.work_sha)
        self.assertTrue(result['passed'])
        return created

    # --- 主経路: 作成→検証→PR→マージ→削除→同名で再作成 --------------
    def test_full_exit_cycle_and_recreate_same_branch(self):
        # dry-run は何も作らない。confirm 無しも実行しない。
        plan = self.source.create_work_branch(
            self.base_sha, 'job-1', dry_run=True)
        self.assertFalse(plan['executed'])
        self.assertIsNone(self.remote_tip(BRANCH))
        with self.assertRaisesRegex(GitHubSourceError, 'confirm=true'):
            self.source.create_work_branch(self.base_sha, 'job-1')
        self.assertIsNone(self.remote_tip(BRANCH))

        self.create_branch_and_work()
        self.assertEqual(self.remote_tip(BRANCH), self.work_sha)
        # 同名ブランチは上書きせず停止する。
        with self.assertRaisesRegex(GitHubSourceError, '既に存在'):
            self.source.create_work_branch(
                self.base_sha, 'job-2', confirm=True)
        self.assertEqual(self.remote_tip(BRANCH), self.work_sha)

        status = self.source.exit_status('job-1')
        self.assertTrue(status['branch_exists'])
        self.assertEqual(status['branch_tip'], self.work_sha)
        self.assertEqual(status['base_tip'], self.base_sha)
        self.assertTrue(status['verification']['passed'])
        self.assertEqual(status['pull_requests'], [])
        self.assertIsNone(status['pr_unavailable_reason'])

        pr = self.source.create_pull_request(
            self.work_sha, 'job-1', '値を2へ変更', '理由を書く', confirm=True)
        self.assertTrue(pr['executed'])
        self.assertEqual(pr['pr_number'], 1)
        # 検証記録（SHA+job_id）がPR本文へ添付される。
        self.assertIn(self.work_sha, self.gh.prs[0]['body'])
        self.assertIn('job-1', self.gh.prs[0]['body'])
        # 二重PRは作らない。
        with self.assertRaisesRegex(GitHubSourceError, '既にあります'):
            self.source.create_pull_request(
                self.work_sha, 'job-1', '重複', confirm=True)

        # 競合は自動解決せず停止する。
        self.gh.prs[0]['mergeable'] = 'CONFLICTING'
        self.gh.prs[0]['mergeStateStatus'] = 'DIRTY'
        with self.assertRaisesRegex(GitHubSourceError, '競合'):
            self.source.merge_pull_request(
                1, self.work_sha, 'job-1', confirm=True)
        self.gh.prs[0]['mergeable'] = 'MERGEABLE'
        self.gh.prs[0]['mergeStateStatus'] = 'CLEAN'

        merged = self.source.merge_pull_request(
            1, self.work_sha, 'job-1', confirm=True)
        self.assertTrue(merged['executed'])
        self.assertEqual(merged['merge_commit_sha'], 'f' * 40)
        self.assertTrue(any('再検証' in step
                            for step in merged['next_steps']))
        # マージ呼び出しは先端SHA固定で、保護迂回フラグを使わない。
        merge_call = next(c for c in self.gh.calls if c[:2] == ['pr', 'merge'])
        self.assertIn('--match-head-commit', merge_call)
        self.assertNotIn('--admin', merge_call)
        self.assertNotIn('--auto', merge_call)
        self.assertNotIn('--delete-branch', merge_call)

        deleted = self.source.delete_work_branch(
            self.work_sha, 'job-1', confirm=True)
        self.assertTrue(deleted['executed'])
        self.assertIn('マージ済みPR', deleted['evidence'])
        self.assertIsNone(self.remote_tip(BRANCH))
        again = self.source.delete_work_branch(
            self.work_sha, 'job-1', confirm=True)
        self.assertTrue(again['already_absent'])
        self.assertFalse(again['executed'])

        # 次回は同名で作り直せる（ブランチを増やさない）。
        recreated = self.source.create_work_branch(
            self.base_sha, 'job-2', confirm=True)
        self.assertTrue(recreated['executed'])
        self.assertEqual(self.remote_tip(BRANCH), self.base_sha)

        # 出口記録が成否とも残る。
        records = self.source.list_exit_records()
        operations = [(r['operation'], r['status']) for r in records]
        self.assertIn(('create_branch', 'succeeded'), operations)
        self.assertIn(('create_pull_request', 'succeeded'), operations)
        self.assertIn(('merge_pull_request', 'failed'), operations)
        self.assertIn(('merge_pull_request', 'succeeded'), operations)
        self.assertIn(('delete_branch', 'succeeded'), operations)
        self.assert_local_untouched()

    # --- ゲートと事前条件 ---------------------------------------------
    def test_write_disabled_and_bad_base_sha(self):
        source = GitHubSource(replace(self.config, allow_github_write=False))
        with self.assertRaisesRegex(GitHubSourceError, 'allow_github_write'):
            source.create_work_branch(self.base_sha, 'job-1', confirm=True)
        # dry-run は書き込み無効でも事前条件だけ確認できる。
        plan = source.create_work_branch(self.base_sha, 'job-1', dry_run=True)
        self.assertFalse(plan['executed'])
        # 基底ブランチ履歴に無いSHAからは作らない。
        git(self.seed, 'checkout', '-qb', 'other')
        (self.seed / 'b.py').write_text('X = 1\n')
        git(self.seed, 'add', '.')
        git(self.seed, 'commit', '-qm', '別系統')
        other_sha = git(self.seed, 'rev-parse', 'HEAD').strip()
        with self.assertRaisesRegex(GitHubSourceError, '履歴にありません'):
            self.source.create_work_branch(other_sha, 'job-1', confirm=True)
        self.assertIsNone(self.remote_tip(BRANCH))

    def test_pr_requires_passed_verification_bound_to_sha_and_job(self):
        self.source.create_work_branch(self.base_sha, 'job-1', confirm=True)
        git(self.seed, 'checkout', '-qb', BRANCH)
        (self.seed / 'a.py').write_text('VALUE = 2\n')
        git(self.seed, 'commit', '-qam', '値を2へ変更')
        self.work_sha = git(self.seed, 'rev-parse', 'HEAD').strip()
        git(self.seed, 'push', '-q', 'origin', BRANCH)
        # 未検証ではPR不可。
        with self.assertRaisesRegex(GitHubSourceError, '検証記録がありません'):
            self.source.create_pull_request(
                self.work_sha, 'job-1', '題名', confirm=True)
        # 不合格記録でもPR不可（not_run/fail を合格扱いしない）。
        self.source.fetch_sha(self.work_sha)
        self.source.create_worktree(self.work_sha, 'job-1')
        failed = self.source.run_checks_in_worktree(
            'job-1', 'failing', expected_sha=self.work_sha)
        self.assertFalse(failed['passed'])
        with self.assertRaisesRegex(GitHubSourceError, '進めません'):
            self.source.create_pull_request(
                self.work_sha, 'job-1', '題名', profile='failing',
                confirm=True)
        # 合格しても別jobの記録では進めない。
        passed = self.source.run_checks_in_worktree(
            'job-1', 'default', expected_sha=self.work_sha)
        self.assertTrue(passed['passed'])
        with self.assertRaisesRegex(GitHubSourceError, '検証記録がありません'):
            self.source.create_pull_request(
                self.work_sha, 'job-other', '題名', confirm=True)
        # 先端が検証済みSHAから動いたら停止する。
        (self.seed / 'a.py').write_text('VALUE = 3\n')
        git(self.seed, 'commit', '-qam', '値を3へ変更')
        git(self.seed, 'push', '-q', 'origin', BRANCH)
        with self.assertRaisesRegex(GitHubSourceError, '一致しません'):
            self.source.create_pull_request(
                self.work_sha, 'job-1', '題名', confirm=True)
        self.assertEqual(self.gh.prs, [])

    def test_merge_guards(self):
        self.create_branch_and_work()
        self.source.create_pull_request(
            self.work_sha, 'job-1', '題名', confirm=True)
        # PR先端が検証済みSHAと違う場合はマージしない。
        self.gh.prs[0]['headRefOid'] = self.base_sha
        with self.assertRaisesRegex(GitHubSourceError, '一致しません'):
            self.source.merge_pull_request(
                1, self.work_sha, 'job-1', confirm=True)
        self.gh.prs[0]['headRefOid'] = self.work_sha
        for mergeable, status, pattern in (
                ('UNKNOWN', 'UNKNOWN', '確定していません'),
                ('MERGEABLE', 'BLOCKED', 'BLOCKED')):
            self.gh.prs[0]['mergeable'] = mergeable
            self.gh.prs[0]['mergeStateStatus'] = status
            with self.assertRaisesRegex(GitHubSourceError, pattern):
                self.source.merge_pull_request(
                    1, self.work_sha, 'job-1', confirm=True)
        self.gh.prs[0].update(mergeable='MERGEABLE',
                               mergeStateStatus='CLEAN', isDraft=True)
        with self.assertRaisesRegex(GitHubSourceError, 'ドラフト'):
            self.source.merge_pull_request(
                1, self.work_sha, 'job-1', confirm=True)
        self.assertEqual(self.gh.prs[0]['state'], 'OPEN')

    def test_delete_requires_merged_evidence(self):
        self.create_branch_and_work()
        # 未マージ（PRなし）では削除しない。
        with self.assertRaisesRegex(GitHubSourceError, 'マージ済み証拠'):
            self.source.delete_work_branch(
                self.work_sha, 'job-1', confirm=True)
        self.assertEqual(self.remote_tip(BRANCH), self.work_sha)
        # 開いているPRがある場合も削除しない。
        self.source.create_pull_request(
            self.work_sha, 'job-1', '題名', confirm=True)
        with self.assertRaisesRegex(GitHubSourceError, '開いているPR'):
            self.source.delete_work_branch(
                self.work_sha, 'job-1', confirm=True)
        # 先端SHA指定が違う場合も削除しない。
        with self.assertRaisesRegex(GitHubSourceError, '一致しません'):
            self.source.delete_work_branch(
                self.base_sha, 'job-1', confirm=True)
        self.assertEqual(self.remote_tip(BRANCH), self.work_sha)

    def test_config_and_slug_validation(self):
        with self.assertRaises(GitHubSourceError):
            replace(self.config, branch='main')
        with self.assertRaises(GitHubSourceError):
            replace(self.config, base_branch=BRANCH)
        with self.assertRaises(GitHubSourceError):
            replace(self.config, github_repo='not a repo')
        default = GitHubSourceConfig(
            repository_root=self.local, worktree_root=self.tmp / 'wt2',
            branch=BRANCH)
        self.assertFalse(default.allow_github_write)
        self.assertEqual(default.base_branch, 'main')
        # remote URL から owner/repo を導出できる。ローカルパスは明示エラー。
        source = GitHubSource(replace(self.config, github_repo=None))
        self.assertEqual(
            source._github_repo_slug('https://github.com/owner/repo.git'),
            'owner/repo')
        self.assertEqual(
            source._github_repo_slug('git@github.com:owner/repo.git'),
            'owner/repo')
        with self.assertRaisesRegex(GitHubSourceError, 'owner/repo の形で'):
            source._github_repo_slug(str(self.bare))
        # gh が無ければ明示エラー（PATを受け取る代替経路は作らない）。
        source.gh_runner = None
        with mock.patch('studio.github_source.exit_ops.shutil.which',
                        return_value=None):
            with self.assertRaisesRegex(GitHubSourceError, 'gh CLI'):
                source._gh(['pr', 'list'])

    def test_remote_settings_round_trip(self):
        payload = {'allow_github_source': True, 'github_sources': {'proj': {
            'repository_root': str(self.local),
            'worktree_root': str(self.tmp / 'worktrees'),
            'branch': BRANCH, 'base_branch': 'main', 'remote': 'origin',
            'github_repo': 'example/repo', 'allow_github_write': True,
            'test_profiles': {}}}}
        out = validate_remote_settings(payload)
        source = out['github_sources']['proj']
        self.assertEqual(source['branch'], BRANCH)
        self.assertEqual(source['base_branch'], 'main')
        self.assertTrue(source['allow_github_write'])
        self.assertEqual(source['github_repo'], 'example/repo')
        payload['github_sources']['proj']['allow_github_write'] = 'yes'
        with self.assertRaises(SettingsError):
            validate_remote_settings(payload)


class IntegrationExitTest(unittest.TestCase):
    """MCPツール公開とREST面。fastapi が無い環境ではスキップする。"""

    def test_tools_and_rest(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest('fastapi not installed')
        from studio.integration import install
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp) / 'local-ai-studio'
            (base / 'static').mkdir(parents=True)
            for name in ('remote.html', 'remote.css', 'remote.js',
                         'remote-settings.js', 'dev.html'):
                (base / 'static' / name).write_text('x', encoding='utf-8')
            config = {'models': {}, 'development': {'enabled': True, 'remote': {
                'allow_github_source': True,
                'github_sources': {'proj': {
                    'repository_root': str(Path(tmp) / 'repo'),
                    'worktree_root': str(Path(tmp) / 'wt'),
                    'branch': BRANCH, 'base_branch': 'main',
                    'remote': 'origin', 'allow_github_write': False,
                    'test_profiles': {}}}}}}
            (base / 'config.json').write_text(
                json.dumps(config), encoding='utf-8')

            def db():
                import sqlite3
                conn = sqlite3.connect(':memory:')
                conn.execute(
                    'CREATE TABLE vram_measurements'
                    '(id INTEGER PRIMARY KEY, measurement TEXT, created REAL)')
                return conn

            app = FastAPI()
            install(app, db, base, config, ask=None,
                    url='http://127.0.0.1:11434')
            client = TestClient(app, raise_server_exceptions=False)
            res = client.post('/mcp', json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
            names = {t['name'] for t in res.json()['result']['tools']}
            self.assertTrue({
                'github_exit_status', 'github_create_work_branch',
                'github_create_pull_request', 'github_merge_pull_request',
                'github_delete_work_branch'} <= names)
            # 書き込み無効・リポジトリ無しは明示エラー（成功扱いしない）。
            res = client.post('/api/v1/remote/github/branch/create', json={
                'source': 'proj', 'base_sha': 'a' * 40, 'job_id': 'job-1',
                'confirm': True})
            self.assertEqual(res.status_code, 400)
            self.assertIn('allow_github_write', res.json()['detail'])


if __name__ == '__main__':
    unittest.main()
