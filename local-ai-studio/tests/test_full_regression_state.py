# -*- coding: utf-8 -*-
"""全件回帰の自動昇格・試験なし文書範囲・作業ブランチ一致（§53）。"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from studio.full_regression import (escalation_reason, health_summary,
                                    is_docs_only, load_state,
                                    record_auto_promote, record_full_result)
from studio.promotion import auto_promote_candidate

ROOT = Path(__file__).resolve().parent.parent
GIT = shutil.which('git')


class FullRegressionStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_no_record_is_due(self):
        self.assertIsNotNone(escalation_reason(load_state(self.base)))

    def test_pass_resets_and_count_and_age_trigger(self):
        now = time.time()
        record_full_result(self.base, {'status': 'pass', 'test_count': 10}, now=now)
        self.assertIsNone(escalation_reason(load_state(self.base), now=now))
        for _ in range(10):
            record_auto_promote(self.base)
        self.assertIn('10回', escalation_reason(load_state(self.base), now=now))
        record_full_result(self.base, {'status': 'pass', 'test_count': 10}, now=now)
        self.assertIsNone(escalation_reason(load_state(self.base), now=now))
        self.assertIn('12時間', escalation_reason(
            load_state(self.base), now=now + 12 * 3600 + 1))

    def test_failure_keeps_due_and_records_names(self):
        now = time.time()
        record_full_result(self.base, {'status': 'pass', 'test_count': 10}, now=now)
        record_full_result(self.base, {
            'status': 'fail', 'test_count': 10,
            'log_tail': 'FAIL: test_x (tests.test_y)\nRan 10 tests'}, now=now + 1)
        state = load_state(self.base)
        self.assertEqual(state['last_full_failures'],
                         ['FAIL: test_x (tests.test_y)'])
        self.assertIn('失敗', escalation_reason(state, now=now + 2))
        summary = health_summary(self.base, now=now + 2)
        self.assertTrue(summary['full_regression_due'])
        self.assertEqual(summary['last_full_status'], 'fail')

    def test_corrupt_record_is_due_not_pass(self):
        path = self.base / '.localai-work' / 'full-regression-state.json'
        path.parent.mkdir(parents=True)
        path.write_text('{broken', encoding='utf-8')
        self.assertTrue(load_state(self.base)['corrupt'])
        self.assertIsNotNone(escalation_reason(load_state(self.base)))

    def test_docs_only_scope(self):
        self.assertTrue(is_docs_only(['docs/DESIGN_RECORD.md']))
        self.assertTrue(is_docs_only(['local-ai-studio/docs/UI_LAYOUT.md']))
        self.assertFalse(is_docs_only(['CHANGELOG.md']))
        self.assertFalse(is_docs_only(['CLAUDE.md']))
        self.assertFalse(is_docs_only(['docs/x.py']))
        self.assertFalse(is_docs_only(['studio/promotion.py']))
        self.assertFalse(is_docs_only([]))


def _git(cwd, *args):
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't',
           'GIT_AUTHOR_EMAIL': 't@example.com',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com'}
    subprocess.run([GIT, '-C', str(cwd), *args], check=True,
                   capture_output=True, env=env)


@unittest.skipUnless(GIT, 'git not available')
class AutoPromoteExit53Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.base = self.repo / 'local-ai-studio'
        self.base.mkdir()
        shutil.copy2(ROOT / 'release_guard.py', self.base / 'release_guard.py')
        (self.base / 'sample.py').write_text(
            'VALUE = 1\n', encoding='utf-8', newline='\n')
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'config', 'user.email', 't@example.com')
        _git(self.repo, 'config', 'user.name', 't')
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-qm', 'initial')
        _git(self.repo, 'checkout', '-q', '-b', 'feat/work')
        self.job_id = 'd' * 32
        folder = self.base / '.localai-work' / self.job_id
        candidate = folder / 'candidate'
        candidate.mkdir(parents=True)
        (candidate / 'sample.py').write_text(
            'VALUE = 2\n', encoding='utf-8', newline='\n')
        diff = 'diff\n'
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
        conn.commit()
        conn.close()

    def test_none_with_code_is_stopped(self):
        with self.assertRaisesRegex(RuntimeError, '試験なし'):
            auto_promote_candidate(self.base, self.job_id, self.diff_hash,
                                   verification_level='none')
        self.assertEqual((self.base / 'sample.py').read_text(), 'VALUE = 1\n')

    def test_work_branch_mismatch_is_stopped(self):
        with self.assertRaisesRegex(RuntimeError, '作業ブランチ'):
            auto_promote_candidate(self.base, self.job_id, self.diff_hash,
                                   verification_level='related',
                                   work_branch='feat/other')
        self.assertEqual((self.base / 'sample.py').read_text(), 'VALUE = 1\n')

    def test_work_branch_match_promotes_and_counts(self):
        result = auto_promote_candidate(
            self.base, self.job_id, self.diff_hash,
            verification_level='related', work_branch='feat/work')
        self.assertTrue(result['committed'])
        self.assertEqual(
            load_state(self.base)['auto_promotes_since_full_pass'], 1)


if __name__ == '__main__':
    unittest.main()
