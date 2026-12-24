# -*- coding: utf-8 -*-
"""ジョブの処理が全部終わったときだけ、対象の利用予約を解放すること（§94）。"""
import asyncio
import os
import subprocess
import sys
import threading
import time
import unittest
from contextlib import closing
from unittest import mock

from studio import job_work, test_runner
from studio.jobs import Jobs
from studio.resource_grants import ResourceGrantError
from tests import test_reservation_jobs as base


class ReleaseTest(base.ReservationJobTest):
    # 継承した検査をもう一度走らせない。
    test_owned_submit_binds_atomically_and_releases = None
    test_ungranted_owner_leaves_no_job_or_reservation = None
    test_busy_resource_leaves_no_job = None
    test_claim_dispatches_reservation_atomically = None
    test_restart_reconciliation = None

    def state(self, job_id):
        return self.grants.reservation_for_job(job_id)[0]['state']

    async def until(self, check, seconds=15):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, '時間内に変わらない')
            await asyncio.sleep(0.02)

    async def test_the_next_job_and_unassigning_work_after_one_ends(self):
        for n, text in ((1, 'hello'), (2, 'hello')):
            request = self.request('req-%d' % n)
            job = self.jobs.submit(request, owner_id='alice-id')
            await self.jobs.active[job['id']]
            self.assertEqual(self.jobs.get(job['id'])['status'], 'needs_review')
            self.assertEqual(self.state(job['id']), 'released')
        self.assertEqual(self.grants.replace_with_revision(
            'alice-id', [], 1)['workspaces'], [])

    async def test_a_thread_left_by_cancel_keeps_the_reservation(self):
        entered, finish = threading.Event(), threading.Event()

        def slow(*_args, **_kwargs):
            entered.set()
            finish.wait(20)
        self.addCleanup(finish.set)
        with mock.patch('studio.jobs.runner.snapshot_workspace', slow), \
                mock.patch('studio.jobs.runner.resolve_test_profile',
                           return_value={'commands': [], 'timeout_seconds': 1}):
            request = self.request()
            del request['verification_level']
            job = self.jobs.submit(request, owner_id='alice-id')
            await self.until(entered.is_set)
            task = self.jobs.active[job['id']]
            self.jobs.cancel(job['id'])
            await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(self.jobs.get(job['id'])['status'], 'cancelled')
            # タスクは終わったが、スレッドがまだ対象を読んでいる。
            self.assertEqual(self.state(job['id']), 'draining')
            with self.assertRaises(ResourceGrantError):
                self.jobs.submit(self.request('next'), owner_id='alice-id')
            finish.set()
            await self.until(lambda: self.state(job['id']) == 'released')

    def bound(self, job_id, runner, contained=1):
        rid = self._insert_bound(job_id, 'running', 'running')
        with closing(self.db()) as c:
            c.execute('INSERT OR REPLACE INTO dev_reservation_runs'
                      ' VALUES (?,?,?)', (rid, runner, contained))
            c.commit()
        return rid

    async def test_restart_releases_only_what_surely_ended(self):
        gone = subprocess.Popen([sys.executable, '-c', 'pass'])
        gone.wait()
        cases = (
            # 前の Studio が終わっていて、プロセスも一緒に終わる形だった。
            ('ended', '%d:1' % gone.pid, 1, 'released'),
            # この Studio はまだ動いている。
            ('alive', job_work.process_tag(), 1, 'draining'),
            # 落ちてもプロセスが残り得た。PCの再起動までは確かめられない。
            ('loose', '%d:1' % gone.pid, 0, 'draining'),
            # だれが動かしたか分からない古い記録。
            ('unknown', '', 1, 'draining'))
        for name, runner, contained, expected in cases:
            with self.subTest(name):
                rid = self.bound('job-' + name, runner, contained)
                Jobs(self.db, self.base, self.config, None)
                self.assertEqual(self.state('job-' + name), expected)
                with closing(self.db()) as c:
                    c.execute('UPDATE dev_resource_reservations SET '
                              "state='released' WHERE reservation_id=?", (rid,))
                    c.commit()

    async def test_a_pc_restart_proves_the_end(self):
        gone = subprocess.Popen([sys.executable, '-c', 'pass'])
        gone.wait()
        self.bound('job-loose', '%d:1' % gone.pid, 0)
        with mock.patch('studio.resource_grants_reservation.booted_at',
                        return_value=time.time() + 3600):
            Jobs(self.db, self.base, self.config, None)
        self.assertEqual(self.state('job-loose'), 'released')

    def test_this_process_is_not_gone(self):
        tag = job_work.process_tag()
        self.assertTrue(tag.startswith('%d:' % os.getpid()))
        self.assertFalse(job_work.process_gone(tag))
        self.assertTrue(job_work.process_gone('%d:1' % os.getpid()))
        for broken in ('', None, 'x', '12', '12:', '12:None'):
            self.assertFalse(job_work.process_gone(broken))
        self.assertLess(job_work.booted_at(), time.time())


class ProcessTest(unittest.TestCase):
    """実プロセス。子が残した孫まで止めてから、終わりと数える。"""

    def run_code(self, code, close_after=None):
        import tempfile
        from pathlib import Path
        done, loose = [], []
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                tempfile.TemporaryFile() as output:
            def body():
                with job_work.job_work('j', done.append,
                                       loose.append) as work:
                    work.claimed()
                    if close_after:
                        threading.Timer(close_after, work.close).start()
                    return test_runner._run_guarded(
                        [sys.executable, '-c', code], Path(tmp),
                        dict(os.environ), 40, output, None)
            started = time.monotonic()
            state = body()[0]
            return state, done, loose, time.monotonic() - started

    @unittest.skipUnless(os.name == 'nt', 'Job Object は Windows だけ')
    def test_grandchildren_are_stopped_before_it_counts_as_ended(self):
        state, done, loose, _ = self.run_code(
            'import subprocess,sys\nsubprocess.Popen([sys.executable,"-c",'
            '"import time;time.sleep(60)"])')
        self.assertEqual((state, done, loose), ('pass', ['j'], []))

    def test_cancel_stops_the_running_test(self):
        state, _done, _loose, seconds = self.run_code(
            'import time\ntime.sleep(30)', close_after=1)
        self.assertNotEqual(state, 'pass')
        self.assertLess(seconds, 20)

    def test_an_end_that_cannot_be_proved_is_not_reported(self):
        done = []
        with job_work.job_work('j', done.append, lambda _id: None) as work:
            work.claimed()
            work.ended(object(), {'complete': False, 'result_collected': True})
        self.assertEqual(done, [])

    def test_a_task_that_did_not_start_the_job_reports_nothing(self):
        done = []
        with job_work.job_work('j', done.append, lambda _id: None):
            pass
        self.assertEqual(done, [])


if __name__ == '__main__':
    unittest.main()
