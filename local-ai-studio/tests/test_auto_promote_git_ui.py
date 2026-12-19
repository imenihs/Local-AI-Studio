# -*- coding: utf-8 -*-
"""自動適用 (承認なし反映+gitコミット) と Web UI git操作、B出口計画。"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from studio.git_tools import GitTools
from studio.promotion import auto_promote_candidate, promotion_status

ROOT = Path(__file__).resolve().parent.parent
GIT = shutil.which('git')


def git(cwd, *args):
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com'}
    subprocess.run([GIT, '-C', str(cwd), *args], check=True,
                   capture_output=True, env=env)


@unittest.skipUnless(GIT, 'git not available')
class AutoPromoteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.base = self.repo / 'local-ai-studio'
        self.base.mkdir()
        shutil.copy2(ROOT / 'release_guard.py', self.base / 'release_guard.py')
        # 候補ファイルはnewline='\n'で固定する。Windowsのwrite_text既定では
        # CRLF化し、LF前提で計算した期待ハッシュと一致しなくなるため。
        (self.base / 'sample.py').write_text('VALUE = 1\n', encoding='utf-8', newline='\n')
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'initial')
        # §50: 自動適用は作業ブランチ上でのみ成立する。
        git(self.repo, 'checkout', '-q', '-b', 'feat/work')
        self.job_id = 'c' * 32
        folder = self.base / '.localai-work' / self.job_id
        candidate = folder / 'candidate'
        candidate.mkdir(parents=True)
        (candidate / 'sample.py').write_text('VALUE = 2\n', encoding='utf-8', newline='\n')
        diff = '--- a/sample.py\n+++ b/sample.py\n-VALUE = 1\n+VALUE = 2\n'
        (folder / 'changes.diff').write_text(diff, encoding='utf-8', newline='\n')
        self.diff_hash = hashlib.sha256(diff.encode()).hexdigest()
        (folder / 'manifest.json').write_text(json.dumps({
            'root': str(self.base),
            'files': {'sample.py': hashlib.sha256(b'VALUE = 1\n').hexdigest()}}),
            encoding='utf-8', newline='\n')
        result = {'verification': {'status': 'partial'},
                  'diff_hash': self.diff_hash,
                  'candidate_hashes': {
                      'sample.py': hashlib.sha256(b'VALUE = 2\n').hexdigest()}}
        conn = sqlite3.connect(self.base / 'chats.sqlite3')
        conn.execute('CREATE TABLE dev_jobs(id TEXT PRIMARY KEY,status TEXT,result TEXT)')
        conn.execute('INSERT INTO dev_jobs VALUES (?,?,?)',
                     (self.job_id, 'needs_review', json.dumps(result)))
        conn.commit(); conn.close()

    def test_auto_promote_commits_with_job_and_level(self):
        result = auto_promote_candidate(self.base, self.job_id, self.diff_hash,
                                        goal='値を更新', verification_level='related')
        self.assertTrue(result['committed'])
        self.assertEqual(result['paths'], ['local-ai-studio/sample.py'])
        self.assertEqual((self.base / 'sample.py').read_text(), 'VALUE = 2\n')
        # gitの出力はUTF-8。encoding未指定だとWindowsのcp932既定で
        # 日本語コミットメッセージを読めず失敗するため明示する。
        log = subprocess.run([GIT, '-C', str(self.repo), 'log', '-1', '--format=%B'],
                             capture_output=True, text=True, encoding='utf-8').stdout
        self.assertIn('値を更新', log)
        self.assertIn('Job: ' + self.job_id, log)
        self.assertIn('Verification-Level: related', log)
        self.assertEqual(promotion_status(self.base, self.job_id)['status'], 'promoted')
        # 作業ツリーはクリーン (コミットまで完了が適用条件)。
        # git log取得と同様、Windowsのcp932既定に引きずられないようUTF-8を明示する。
        status = subprocess.run([GIT, '-C', str(self.repo), 'status', '--porcelain'],
                                capture_output=True, text=True, encoding='utf-8').stdout
        self.assertNotIn('sample.py', status)

    def _rewrite_job(self, files):
        """候補・manifest・ジョブ記録を files={名前:(旧,新)} へ書き換える。"""
        folder = self.base / '.localai-work' / self.job_id
        candidate = folder / 'candidate'
        manifest_files, candidate_hashes = {}, {}
        for name, (old, new) in files.items():
            if old is not None:
                dest = self.base / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(old)
            cand = candidate / name
            cand.parent.mkdir(parents=True, exist_ok=True)
            if new is None:
                cand.unlink(missing_ok=True)
                candidate_hashes[name] = None
            else:
                cand.write_bytes(new)
                candidate_hashes[name] = hashlib.sha256(new).hexdigest()
            manifest_files[name] = (hashlib.sha256(old).hexdigest()
                                    if old is not None else None)
        diff = 'diff\n'
        (folder / 'changes.diff').write_text(diff, encoding='utf-8',
                                            newline='\n')
        self.diff_hash = hashlib.sha256(diff.encode()).hexdigest()
        (folder / 'manifest.json').write_text(json.dumps(
            {'root': str(self.base), 'files': manifest_files}),
            encoding='utf-8', newline='\n')
        result = {'verification': {'status': 'partial'},
                  'diff_hash': self.diff_hash,
                  'candidate_hashes': candidate_hashes}
        conn = sqlite3.connect(self.base / 'chats.sqlite3')
        conn.execute('UPDATE dev_jobs SET result=? WHERE id=?',
                     (json.dumps(result), self.job_id))
        conn.commit(); conn.close()

    def test_auto_promote_refuses_main_and_detached(self):
        # §50: main・detached HEAD へは自動適用で直接コミットしない。
        for checkout in (['checkout', '-q', '-B', 'main'],
                         ['checkout', '-q', '--detach', 'HEAD']):
            git(self.repo, *checkout)
            with self.assertRaisesRegex(RuntimeError, '自動適用を停止'):
                auto_promote_candidate(self.base, self.job_id,
                                       self.diff_hash, goal='x',
                                       verification_level='related')
            self.assertEqual((self.base / 'sample.py').read_text(),
                             'VALUE = 1\n')
            self.assertIsNone(promotion_status(self.base, self.job_id))

    def test_auto_promote_refuses_existing_regression_test_change(self):
        # §50: 既存の保護対象回帰テストを変える候補は人が差分を見る。
        self._rewrite_job({
            'sample.py': (b'VALUE = 1\n', b'VALUE = 2\n'),
            'tests/test_sample.py': (b'assert True\n', b'assert False\n')})
        with self.assertRaisesRegex(RuntimeError, '保護対象回帰テスト'):
            auto_promote_candidate(self.base, self.job_id, self.diff_hash,
                                   goal='x', verification_level='related')
        self.assertEqual((self.base / 'sample.py').read_text(), 'VALUE = 1\n')
        self.assertIsNone(promotion_status(self.base, self.job_id))

    def test_auto_promote_allows_new_regression_test(self):
        # §50: 新規テストの追加は止めない（既存の書き換えだけを止める）。
        self._rewrite_job({
            'sample.py': (b'VALUE = 1\n', b'VALUE = 2\n'),
            'tests/test_new_sample.py': (None, b'assert True\n')})
        result = auto_promote_candidate(self.base, self.job_id,
                                        self.diff_hash, goal='x',
                                        verification_level='related')
        self.assertTrue(result['committed'])
        self.assertIn('local-ai-studio/tests/test_new_sample.py',
                      result['paths'])

    def test_protected_test_predicate_matches_jobs_paths(self):
        # promotion 側の判定が jobs/paths.py の定義とずれないこと。
        from studio.jobs.paths import is_regression_test
        from studio.promotion import _is_protected_regression_test
        for name in ('test_a.py', 'tests/test_a.py', 'tests/sub/test_a.py',
                     'studio/test_runner.py', 'tests/helper.py',
                     'sample.py'):
            self.assertEqual(_is_protected_regression_test(name),
                             is_regression_test(name), name)


@unittest.skipUnless(GIT, 'git not available')
class GitUiToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        git(self.repo, 'init', '-q')
        git(self.repo, 'config', 'user.email', 't@example.com')
        git(self.repo, 'config', 'user.name', 't')
        (self.repo / 'a.txt').write_text('one\n', encoding='utf-8', newline='\n')
        git(self.repo, 'add', '-A'); git(self.repo, 'commit', '-qm', 'first')
        config = {'development': {'git_tools': True, 'allow_git_commit': True}}
        self.tools = GitTools(self.repo, config, lambda: [])

    def test_ui_status_and_revert(self):
        (self.repo / 'a.txt').write_text('two\n', encoding='utf-8', newline='\n')
        status = self.tools.ui_status()
        self.assertTrue(status['branch'])
        self.assertEqual(status['changed_count'], 1)
        self.assertEqual(status['commits'][0]['subject'], 'first')
        self.tools.commit(['a.txt'], 'second')
        head = self.tools.ui_status()['commits'][0]['hash']
        result = self.tools.revert(head)
        self.assertEqual(result['reverted'], head)
        self.assertEqual((self.repo / 'a.txt').read_text(), 'one\n')

    def test_revert_refuses_dirty_and_bad_id(self):
        (self.repo / 'a.txt').write_text('dirty\n', encoding='utf-8', newline='\n')
        head = self.tools.ui_status()['commits'][0]['hash']
        with self.assertRaises(ValueError):
            self.tools.revert(head)
        with self.assertRaises(ValueError):
            self.tools.revert('not-a-hash!')


class ExitPlanTest(unittest.TestCase):
    def test_exit_plan_steps_and_conflict_policy(self):
        from studio.github_source import GitHubSource, GitHubSourceConfig
        with tempfile.TemporaryDirectory() as tmp:
            config = GitHubSourceConfig(
                remote='https://github.com/example/repo.git', branch='feat/example',
                repository_root=Path(tmp) / 'repo', worktree_root=Path(tmp) / 'wt')
            source = GitHubSource(config)
            plan = source.exit_plan('feat/example', 'a' * 40, 'job-1')
            self.assertEqual([s['step'] for s in plan['steps']],
                             ['create_branch', 'edit', 'verify_sha',
                              'pull_request', 'review', 'merge',
                              'delete_branch', 'reverify'])
            self.assertEqual(plan['conflict_policy'], 'never_auto_resolve')
            self.assertFalse(plan['executed'])
            with self.assertRaises(Exception):
                source.exit_plan('main', 'a' * 40, 'job-1')


if __name__ == '__main__':
    unittest.main()
