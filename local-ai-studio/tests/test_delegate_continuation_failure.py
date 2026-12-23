# -*- coding: utf-8 -*-
"""継続の開始に失敗しても次の継続を塞がず、取消の要求が記録に残ること。

設計ID T-24（委任と調査の設計 §33）。記録は一時フォルダに置き、推論は
代役を使う。失敗は、記録を保存できない・途中で切れるなど実際に起きる形で作る。
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.delegate_service import DelegateService
from studio.delegation import record_partial_answer


class Clean:
    def clean(self, text):
        return text or ''


class Jobs:
    events_store = Clean()


class ContinuationCase(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(root.cleanup)
        base = Path(root.name) / 'local-ai-studio'
        base.mkdir()
        self.answers = []

        async def ask(role, prompt, **_):
            self.answers.append(prompt)
            return '回答'

        self.ask = ask
        self.service = DelegateService(
            {'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'}}, base,
            ask=lambda *a, **k: self.ask(*a, **k), jobs=Jobs())

    def cancelled_work(self):
        """取り消された委任と作業。ここから続きを始める。"""
        async def cancelled(role, prompt, **_):
            raise asyncio.CancelledError
        kept, self.ask = self.ask, cancelled

        async def run():
            with self.assertRaises(asyncio.CancelledError):
                await self.specialist('最初の依頼')
        asyncio.run(run())
        self.ask = kept
        found = self.service.list_delegation_sessions(limit=5)['sessions'][0]
        self.assertEqual(found['status'], 'cancelled')
        return found['session_id'], self.service._sessions.get(
            found['session_id'])['work_session_id']

    async def specialist(self, prompt, **extra):
        return await self.service.specialist(
            'review', prompt, fetch_urls=False, budget_class='quick', **extra)

    def statuses(self):
        return ([s['status'] for s in self.service._sessions._load()],
                [s['status'] for s in self.service._work_sessions._load()])


class ContinuationStartFailureTest(ContinuationCase):
    def assert_can_continue(self, sid, wid):
        """すぐにやり直せて、実行中のまま残った記録が無いこと。"""
        for found in self.statuses():
            self.assertNotIn('running', found)
        result = asyncio.run(self.service.continue_work_session(
            wid, '続けて', budget_class='quick'))
        self.assertEqual(result['status'], 'complete')

    def test_delegation_record_cannot_be_created(self):
        sid, wid = self.cancelled_work()
        with patch.object(self.service._sessions, 'create',
                          side_effect=OSError('locked')):
            with self.assertRaises(OSError):
                asyncio.run(self.specialist('続けて', session_id=sid))
        self.assert_can_continue(sid, wid)

    def test_work_record_cannot_be_created(self):
        sid, wid = self.cancelled_work()
        with patch.object(self.service._work_sessions, 'create',
                          side_effect=OSError('locked')):
            with self.assertRaises(OSError):
                asyncio.run(self.specialist('続けて', session_id=sid))
        self.assert_can_continue(sid, wid)

    def test_previous_outcome_cannot_be_recorded(self):
        sid, wid = self.cancelled_work()
        with patch.object(self.service._sessions, 'record_outcome',
                          side_effect=OSError('locked')):
            with self.assertRaises(OSError):
                asyncio.run(self.service.continue_work_session(
                    wid, '続けて', previous_outcome='rejected',
                    previous_outcome_reason='違う'))
        self.assert_can_continue(sid, wid)

    def test_caller_disconnects_before_the_continuation_starts(self):
        sid, wid = self.cancelled_work()

        async def run():
            gate = asyncio.Event()

            async def slow(prompt):
                gate.set()
                await asyncio.sleep(30)
            with patch.object(self.service, 'with_web_sources', slow):
                task = asyncio.ensure_future(
                    self.service.continue_work_session(wid, '続けて'))
                await gate.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                # 背景に残った準備も、終了時と同じように止める。
                for left in list(self.service._background_tasks):
                    left.cancel()
                await asyncio.sleep(0.05)
        asyncio.run(run())
        self.assert_can_continue(sid, wid)

    def test_unexpected_error_during_generation_is_recorded(self):
        sid, wid = self.cancelled_work()
        kept = self.ask

        async def broken(role, prompt, partial_sink=None, **_):
            raise KeyError('unexpected')
        self.ask = broken
        with self.assertRaises(KeyError):
            asyncio.run(self.specialist('続けて', session_id=sid))
        self.ask = kept
        self.assert_can_continue(sid, wid)

    def test_claim_points_to_the_new_work_while_it_is_running(self):
        # 生成が終わってから結び付けると、長い生成の間に期限が切れる。
        sid, wid = self.cancelled_work()
        seen = []

        async def ask(role, prompt, **_):
            seen.append(self.service._work_sessions.get(wid)[
                'continuation_claimed_by'])
            return '回答'
        self.ask = ask
        result = asyncio.run(self.service.continue_work_session(
            wid, '続けて', budget_class='quick'))
        self.assertEqual(seen, [result['work_session_id']])


class CancelNearCompletionTest(ContinuationCase):
    def cancel_while(self, ask):
        """生成中に取り消し、取消の応答と、最後に残った記録を返す。"""
        self.ask = ask

        async def run():
            started = await self.specialist('答えて', async_mode=True)
            sid = started['session_id']
            await asyncio.sleep(0.1)
            reply = await self.service.cancel_delegation_session(
                sid, wait_seconds=3)
            for left in list(self.service._background_tasks):
                await asyncio.wait({left}, timeout=3)
            return reply, self.service.get_delegation_session(sid)
        return asyncio.run(run())

    def test_answer_is_kept_when_it_was_already_written(self):
        async def ask(role, prompt, partial_sink=None, **_):
            record_partial_answer(partial_sink, 'ほぼ書き終えた回答')
            await asyncio.sleep(30)
        reply, found = self.cancel_while(ask)
        self.assertTrue(reply['cancelled'])
        self.assertEqual(found['status'], 'cancelled')
        self.assertIn('ほぼ書き終えた回答', found['partial_answer'])
        self.assertTrue(found.get('cancel_requested_at'))

    def test_request_is_recorded_when_the_answer_finishes_first(self):
        async def ask(role, prompt, partial_sink=None, **_):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                # 取消が届いたときには、もう最後まで生成できていた。
                return '最後まで書けた回答'
        reply, found = self.cancel_while(ask)
        if reply['cancelled']:
            self.assertEqual(found['status'], 'cancelled')
        else:
            self.assertEqual(found['answer'], '最後まで書けた回答')
        self.assertTrue(reply['cancel_requested'])
        self.assertTrue(found.get('cancel_requested_at'))


if __name__ == '__main__':
    unittest.main()
