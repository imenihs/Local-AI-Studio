"""担当AC ワークフロー異常系: 破損表示・queued詰まり・投入時型検証。

表示系(get/list)は壊れたrequest/state・未知statusで全滅せず
data_corruptを明示して劣化表示し、実行系は明示エラー/blockedで止まる。
投入時の型違いはDBへ入る前に拒否する。
"""
import asyncio
import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from studio.workflows import Workflows


class _Events:
    @staticmethod
    def clean(text):
        return text


class _StubJobs:
    """Workflowsが触る面だけの最小スタブ（モデル・実ジョブは使わない）。"""

    def __init__(self, base):
        self.base = base
        self.config = {'development': {'enabled': True}}
        self.events_store = _Events()

    def db(self):
        conn = sqlite3.connect(self.base / 'chats.sqlite3', timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def workspace_root(self, workspace):
        if workspace not in ('self', 'project'):
            raise ValueError('Unknown workspace')
        return self.base

    def parent(self, parent_id, root):
        return None


class WorkflowAbnormalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.jobs = _StubJobs(self.base)
        self.workflows = Workflows(self.jobs)

    def _insert(self, status='blocked', request=None, state=None,
                raw_request=None, raw_state=None):
        workflow_id = uuid.uuid4().hex
        if request is None:
            request = {'title': 't', 'steps': [
                {'goal': 'g', 'files': ['a.py']}]}
        if state is None:
            state = {'index': 0, 'parent_job_id': None,
                     'stages': [{'status': 'blocked', 'attempts': [],
                                 'next_attempt': 1}]}
        with closing(self.jobs.db()) as c:
            c.execute(
                'INSERT INTO dev_workflows VALUES (?,?,?,?,?,?,?,?)',
                (workflow_id, 't', status,
                 raw_request if raw_request is not None
                 else json.dumps(request),
                 raw_state if raw_state is not None else json.dumps(state),
                 'boom', 1.0, 1.0))
            c.commit()
        return workflow_id

    def test_corrupt_rows_degrade_get_and_list(self):
        bad = self._insert(status='mystery', raw_request='{broken',
                           raw_state='[1,2]')
        good = self._insert()
        got = self.workflows.get(bad)
        self.assertEqual(sorted(got['data_corrupt']), ['request', 'state'])
        self.assertEqual(got['steps'], [])
        self.assertEqual(got['completed_steps'], 0)
        self.assertEqual(got['total_steps'], 0)
        self.assertIn('Unknown workflow status', got['next_action'])
        # 1件の破損で一覧全体が落ちない。正常行は従来表示のまま。
        rows = {r['id']: r for r in self.workflows.list()}
        self.assertEqual(sorted(rows[bad]['data_corrupt']),
                         ['request', 'state'])
        self.assertNotIn('data_corrupt', rows[good])
        normal = self.workflows.get(good)
        self.assertNotIn('data_corrupt', normal)
        self.assertEqual(normal['total_steps'], 1)
        # 実行系は劣化表示に寄せず明示エラーで止まる。
        with self.assertRaises(ValueError):
            self.workflows.resume(bad)

    def test_run_head_failure_marks_blocked_and_keeps_state_evidence(self):
        workflow_id = self._insert(status='queued', raw_state='{broken')
        asyncio.run(self.workflows._run(workflow_id))
        with closing(self.jobs.db()) as c:
            row = c.execute(
                'SELECT status,state,error FROM dev_workflows WHERE id=?',
                (workflow_id,)).fetchone()
        self.assertEqual(row['status'], 'blocked')  # queuedのまま詰まらない
        self.assertEqual(row['state'], '{broken')  # 証跡は上書きしない
        self.assertTrue(row['error'])

    def test_launch_without_loop_marks_blocked(self):
        workflow_id = self._insert(status='queued')
        with self.assertRaises(RuntimeError):
            self.workflows._launch(workflow_id)  # 実行中ループなし
        self.assertEqual(self.workflows.get(workflow_id)['status'],
                         'blocked')

    def test_submit_rejects_type_errors_before_insert(self):
        stage = {'goal': 'g', 'files': ['a.py']}
        cases = [
            {'title': '   ', 'steps': [stage]},
            {'title': 't', 'steps': [stage], 'parent_job_id': 123},
            {'title': 't', 'steps': [dict(stage, goal='  ')]},
            {'title': 't', 'steps': [dict(stage, workspace=123)]},
            {'title': 't', 'steps': [dict(stage, local_review='yes')]},
            {'title': 't', 'steps': [dict(stage, test_profile=123)]},
            {'title': 't', 'steps': [dict(stage, plan=123)]},
            {'title': 't', 'steps': [dict(stage, ranges=[1])]},
            {'title': 't', 'steps': [{'goal': 'g', 'files': [123]}]},
        ]
        for request in cases:
            with self.assertRaises(ValueError, msg=str(request)):
                self.workflows.submit(request)
        with closing(self.jobs.db()) as c:
            count = c.execute(
                'SELECT COUNT(*) FROM dev_workflows').fetchone()[0]
        self.assertEqual(count, 0)  # 不正投入はDBに残らない


if __name__ == '__main__':
    unittest.main()
