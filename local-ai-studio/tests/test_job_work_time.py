# -*- coding: utf-8 -*-
"""ジョブの期限が、GPUの順番待ちを数えないこと（自律作業設計 §5.1・§99）。"""
import asyncio
import json
import time
import unittest
from unittest.mock import patch

from studio.jobs.work_time import GpuWaitTimeout, WorkClock, within
from tests import test_v073 as harness
from tests import test_v090_stall_visibility as stall


class WithinTest(unittest.IsolatedAsyncioTestCase):
    async def test_waiting_is_not_counted_but_work_is(self):
        clock = WorkClock()

        async def work():
            clock.wait_started()
            await asyncio.sleep(.4)
            clock.wait_finished()
            return 'ok'
        self.assertEqual(await within(work(), clock, .2), 'ok')
        self.assertGreaterEqual(clock.waited(), .35)

        async def slow():
            await asyncio.sleep(5)
        started = time.monotonic()
        with self.assertRaises(asyncio.TimeoutError):
            await within(slow(), clock, .2)
        self.assertLess(time.monotonic() - started, 2)

    async def test_total_wait_has_its_own_limit(self):
        clock = WorkClock()

        async def work():
            for _ in range(5):
                clock.wait_started()
                await asyncio.sleep(.1)
                clock.wait_finished()
            clock.wait_started()
            await asyncio.sleep(5)
        with self.assertRaises(GpuWaitTimeout):
            await within(work(), clock, 60, wait_seconds=.6)
        self.assertGreaterEqual(clock.waited(), .6)

    async def test_cancel_and_errors_pass_through_after_cleanup(self):
        clock, seen = WorkClock(), []

        async def work():
            try:
                await asyncio.sleep(5)
            finally:
                await asyncio.sleep(.05)
                seen.append('cleaned')
        task = asyncio.ensure_future(within(work(), clock, 60))
        await asyncio.sleep(.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(seen, ['cleaned'])

        async def fail():
            raise ValueError('x')
        with self.assertRaises(ValueError):
            await within(fail(), clock, 60)


class JobTest(unittest.TestCase):
    """本物の推論の入口を使い、GPUの順番だけを他の推論が握った状態にする。"""
    post = harness.TestIntegrated.post
    get = harness.TestIntegrated.get
    wait = harness.TestIntegrated.wait
    direct = harness.TestIntegrated.direct
    tearDown = harness.TestIntegrated.tearDown

    def setUp(self):
        harness.TestIntegrated.setUp(self)
        self.m.dev_jobs.ask = self.m.ask_specialist

        async def complete(*args, **kwargs):
            self.calls.append('code')
            return json.dumps(
                {'edits': [{'old': 'return 1', 'new': 'return 2'}]})
        self.m.complete = complete

    def events(self, job, kind):
        return [e for e in self.get('jobs/' + job + '/events')['events']
                if e['kind'] == kind]

    def start_blocked(self):
        self.c.portal.call(self.m.lock.acquire)
        job = self.post('jobs', self.direct())['id']
        end = time.monotonic() + 5
        while not self.events(job, 'waiting_gpu'):
            self.assertLess(time.monotonic(), end)
            time.sleep(.02)
        return job

    def release(self):
        async def release():
            self.m.lock.release()
        self.c.portal.call(release)

    def test_step_survives_a_wait_longer_than_its_deadline(self):
        with patch.object(self.m.dev_jobs, 'step_deadline', return_value=.3):
            job = self.start_blocked()
            time.sleep(1.5)
            running = self.get('jobs/' + job)
            self.assertEqual(running['current_model_state'], 'waiting_gpu')
            self.assertGreaterEqual(running['current_gpu_wait_seconds'], 1)
            self.release()
            done = self.wait('jobs/' + job)
        self.assertEqual(done['status'], 'needs_review', done)
        step = self.events(job, 'step_finished')[0]['payload']
        self.assertGreaterEqual(step['gpu_wait_seconds'], 1)

    def test_endless_wait_ends_with_its_own_reason(self):
        real = harness.importlib.import_module('studio.jobs.runner').within

        def short(work, clock, seconds, wait_seconds=None):
            return real(work, clock, seconds,
                        None if wait_seconds is None else .5)
        with patch('studio.jobs.runner.within', short):
            job = self.start_blocked()
            done = self.wait('jobs/' + job)
        self.release()
        self.assertEqual(done['status'], 'failed')
        self.assertEqual(done['failure_kind'], 'gpu_wait_timeout')
        self.assertIn('順番が来なかった', done['next_action'])
        self.assertEqual(self.calls, [])
        self.assertTrue(self.events(job, 'gpu_wait_timeout'))
        # 止めた後に、次のジョブが順番を取れる。
        after = self.post('jobs', self.direct(goal='again'))['id']
        self.assertEqual(self.wait('jobs/' + after)['status'],
                         'needs_review')


class WaitShownTest(unittest.TestCase):
    setUp = stall.TestStallVisibility.setUp
    tearDown = stall.TestStallVisibility.tearDown
    seed_job = stall.TestStallVisibility.seed_job
    get_job = stall.TestStallVisibility.get_job

    def test_only_waits_of_the_current_step_are_added(self):
        now = self.now
        self.seed_job('w', [
            ('waiting_gpu', now - 190, {}), ('gpu_acquired', now - 150, {}),
            ('waiting_gpu', now - 90, {}), ('gpu_acquired', now - 60, {}),
            ('waiting_gpu', now - 10, {})], step_created=now - 100)
        self.assertEqual(self.get_job('w')['current_gpu_wait_seconds'], 40)


if __name__ == '__main__':
    unittest.main()
