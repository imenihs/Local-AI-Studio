# -*- coding: utf-8 -*-
"""予約と実ジョブ投入の所有者付き原子接続・再起動照合の回帰試験。

実行入口は閉じたままであり、本試験は内部基盤の契約だけを検証する。
個別ユーザーの実行解禁・OS隔離成立とは扱わない。
"""
import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from studio.jobs import Jobs
from studio.resource_grants import ResourceGrantError, WorkspaceGrants


class ReservationJobTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'studio-project' / 'app'
        self.base.mkdir(parents=True)
        self.ws = root / 'alice'
        self.ws.mkdir()
        (self.ws / 'note.txt').write_text('hello\n', encoding='utf-8')
        self.database = root / 'db.sqlite3'
        self.config = {'development': {
            'enabled': True, 'allow_deterministic_patch': True,
            'allow_auto_promote': True,
            'workspaces': {'self': str(self.base),
                           'project': str(self.base.parent),
                           'a': str(self.ws)}}}
        self.grants = WorkspaceGrants(self.db, self.base, self.config)
        self.grants.replace_with_revision('alice-id', ['a'], 0)

        async def ask(*args, **kwargs):
            raise AssertionError('local model must not be called')
        self.jobs = Jobs(self.db, self.base, self.config, ask)

    def db(self):
        c = sqlite3.connect(self.database)
        c.row_factory = sqlite3.Row
        return c

    def counts(self):
        with closing(self.db()) as c:
            return {
                'jobs': c.execute(
                    "SELECT count(*) FROM dev_jobs").fetchone()[0],
                'reservations': c.execute(
                    "SELECT count(*) FROM dev_resource_reservations"
                ).fetchone()[0],
                'bindings': c.execute(
                    "SELECT count(*) FROM dev_reservation_jobs"
                ).fetchone()[0],
            }

    def request(self, key='req-1'):
        return {
            'goal': 'noteを書き換える', 'files': ['note.txt'],
            'workspace': 'a', 'mode': 'deterministic_patch',
            'patches': {'note.txt': {'edits': [
                {'old': 'hello', 'new': 'hello world'}]}},
            'verification_level': 'none', 'client_request_id': key,
        }

    async def test_owned_submit_binds_atomically_and_drains(self):
        result = self.jobs.submit(self.request(), owner_id='alice-id')
        self.assertEqual(result['status'], 'queued')
        bound = self.grants.reservation_for_job(result['id'])
        self.assertEqual(len(bound), 1)
        self.assertEqual(bound[0]['owner_id'], 'alice-id')
        self.assertIn(bound[0]['state'], ('held', 'running', 'draining'))
        # 本文owner_id偽装は未知フィールドとして拒否する。
        forged = self.request('req-forged')
        forged['owner_id'] = 'alice-id'
        with self.assertRaises(ValueError):
            self.jobs.submit(forged)
        await self.jobs.active[result['id']]
        row = self.jobs.get(result['id'])
        self.assertEqual(row['status'], 'needs_review')
        self.assertEqual(row['request']['owner_id'], 'alice-id')
        # 終端でrunning→draining。証拠なしでは解放されない。
        bound = self.grants.reservation_for_job(result['id'])
        self.assertEqual(bound[0]['state'], 'draining')
        with self.assertRaises(ResourceGrantError):
            self.grants.release(bound[0]['reservation_id'])
        self.assertEqual(
            self.grants.release(
                bound[0]['reservation_id'],
                evidence={'complete': True,
                          'result_collected': True})['state'],
            'released')
        # 冪等再送は二重予約・二重ジョブを作らない。
        before = self.counts()
        dup = self.jobs.submit(self.request(), owner_id='alice-id')
        self.assertTrue(dup['duplicate'])
        self.assertEqual(self.counts(), before)

    async def test_ungranted_owner_leaves_no_job_or_reservation(self):
        before = self.counts()
        with self.assertRaises(ResourceGrantError):
            self.jobs.submit(self.request('req-bob'), owner_id='bob-id')
        self.assertEqual(self.counts(), before)

    async def test_busy_resource_leaves_no_job(self):
        self.grants.reserve('alice-id', ['a'], 'op-busy')
        before = self.counts()
        with self.assertRaises(ResourceGrantError) as cm:
            self.jobs.submit(self.request('req-busy'), owner_id='alice-id')
        self.assertEqual(cm.exception.code, 'RESOURCE_BUSY')
        after = self.counts()
        self.assertEqual(after['jobs'], before['jobs'])
        self.assertEqual(after['bindings'], before['bindings'])

    def _insert_bound(self, job_id, job_status, reservation_state):
        rid = self.grants.reserve(
            'alice-id', ['a'], 'op-' + job_id)[0]['reservation_id']
        now = time.time()
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute(
                "INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)",
                (job_id, job_status, job_status,
                 json.dumps({'goal': 'x', 'files': ['note.txt'],
                             'workspace': 'a', 'owner_id': 'alice-id'}),
                 None, None, now, now))
            self.grants.bind_job_in_tx(
                c, 'alice-id', [{'reservation_id': rid}], job_id)
            if reservation_state != 'held':
                c.execute(
                    "UPDATE dev_resource_reservations SET state=? "
                    "WHERE reservation_id=?", (reservation_state, rid))
            c.commit()
        return rid

    async def test_claim_dispatches_reservation_atomically(self):
        rid = self._insert_bound('job-claim', 'queued', 'held')
        self.assertTrue(self.jobs.claim('job-claim'))
        self.assertEqual(
            self.grants.reservation_for_job('job-claim')[0]['state'],
            'running')
        self.assertFalse(self.jobs.claim('job-claim'))
        # 終端でdrainingへ。解放は証拠必須のまま。
        self.assertTrue(self.jobs.update(
            'job-claim', from_statuses=('running',), status='failed'))
        self.assertEqual(
            self.grants.reservation_for_job('job-claim')[0]['state'],
            'draining')
        self.assertEqual(rid, self.grants.reservation_for_job(
            'job-claim')[0]['reservation_id'])

    async def test_restart_reconciliation(self):
        # queued+heldは未起動確定で解放、runningはdraining保持。
        self._insert_bound('job-queued', 'queued', 'held')
        # 資源が競合するため先に解放してから次を作る。
        summary = self.grants.reconcile_restart()
        self.assertEqual(summary['interrupted_jobs'], 1)
        self.assertEqual(summary['released_held'], 1)
        self.assertEqual(
            self.grants.reservation_for_job('job-queued')[0]['state'],
            'released')
        self.assertEqual(self.jobs.get('job-queued')['status'],
                         'interrupted')

        self._insert_bound('job-running', 'running', 'running')
        # 束縛のないrunning予約（旧世代）もdrainingへ倒す。
        summary = self.grants.reconcile_restart()
        self.assertEqual(summary['interrupted_jobs'], 1)
        self.assertGreaterEqual(summary['draining'], 1)
        self.assertEqual(
            self.grants.reservation_for_job('job-running')[0]['state'],
            'draining')
        # draining中は割当解除できない。
        with self.assertRaises(ResourceGrantError) as cm:
            self.grants.replace_with_revision('alice-id', [], 1)
        self.assertEqual(cm.exception.code, 'RESOURCE_BUSY')


if __name__ == '__main__':
    unittest.main()
