# -*- coding: utf-8 -*-
"""一言への返事を、下準備で待たせない（§125、T-13・T-17）。"""
import asyncio
import json
import time
import unittest
from contextlib import closing
from unittest.mock import patch

from studio import memory
from studio.chat_records import MARK, for_model
from studio.chat_tool_loop import InferenceLock
from studio.memory import KEEP_RECENT, SUMMARY_STEP
from tests.test_chat_agent import ChatLoopTest as _ChatLoopTest

SUMMARIZER = '会話記録の要約担当'


class IdleWorkTest(unittest.TestCase):
    def test_idle_work_gives_way_at_once_and_is_not_counted_as_busy(self):
        async def main():
            lock, started, stopped = InferenceLock(), asyncio.Event(), []

            async def work():
                started.set()
                try:
                    await asyncio.sleep(60)
                finally:
                    stopped.append(True)
            idle = asyncio.create_task(lock.run_idle(work))
            await started.wait()
            self.assertFalse(lock.locked())
            began = time.monotonic()
            async with lock:
                self.assertTrue(lock.locked())
                self.assertEqual(stopped, [True])
            self.assertLess(time.monotonic() - began, 1)
            self.assertFalse(await idle)
            self.assertFalse(lock.locked())
        asyncio.run(main())

    def test_idle_work_waits_behind_everyone_and_reports_its_end(self):
        async def main():
            lock, order = InferenceLock(), []

            async def user():
                async with lock:
                    order.append('user')

            async def work():
                order.append('idle')
            await lock.acquire()
            idle = asyncio.create_task(lock.run_idle(work))
            await asyncio.sleep(0)
            other = asyncio.create_task(user())
            await asyncio.sleep(0)
            lock.release()
            # 先に並んでいても、待っている人がいれば、動かさずに譲る。
            self.assertFalse(await idle)
            await other
            self.assertTrue(await lock.run_idle(work))
            self.assertEqual(order, ['user', 'idle'])

            async def broken():
                raise RuntimeError('x')
            with self.assertRaises(RuntimeError):
                await lock.run_idle(broken)
            self.assertFalse(lock.locked())
        asyncio.run(main())

    def test_cancelling_the_owner_stops_the_work_and_frees_the_turn(self):
        async def main():
            lock, started, stopped = InferenceLock(), asyncio.Event(), []

            async def work():
                started.set()
                try:
                    await asyncio.sleep(60)
                finally:
                    stopped.append(True)
            idle = asyncio.create_task(lock.run_idle(work))
            await started.wait()
            idle.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await idle
            self.assertEqual(stopped, [True])
            async with asyncio.timeout(1):
                async with lock:
                    pass
        asyncio.run(main())


class RecordsStayTheSameTest(unittest.TestCase):
    def test_reading_again_does_not_change_the_note(self):
        def note(*records):
            return for_model([{'role': 'assistant', 'content': '答え\n\n'
                               + MARK + '\n' + r} for r in records],
                             lambda _id: None)[1]
        once = note('- search_workspace_text: ok\n- git_status: ok')
        self.assertEqual(once, note(
            '- search_workspace_text: ok\n- git_status: ok',
            '- git_status: ok\n- search_workspace_text: ok'))
        # 番号や状態の違う行は、別の事実なので残す。
        job = '- get_development_job: ok（ジョブID: %s）'
        text = note(job % ('a' * 32), job % ('b' * 32), job % ('a' * 32))
        self.assertEqual(text.count('ジョブID'), 2)


class QuickReplyTest(_ChatLoopTest):
    def setUp(self):
        super().setUp()
        # 裏の仕事は、始めさせるテストだけで始める。
        self.idle = patch.object(memory, 'IDLE_AFTER', 60)
        self.idle.start()
        self.addCleanup(self.idle.stop)
        self.m.CONFIG['web_fetch'] = {'enabled': False}
        self.chat_id = self.c.post('/api/chats', json={}).json()['id']

    def fill(self, count, size=20):
        with closing(self.m.S.db()) as c:
            for i in range(count):
                c.execute('INSERT INTO messages(chat_id,role,content)'
                          ' VALUES (?,?,?)',
                          (self.chat_id, 'assistant' if i % 2 else 'user',
                           '発言%03d ' % i + 'あ' * size))
            c.commit()

    def ask(self, text='OK', mode='auto'):
        r = self.c.post('/api/chat', json={
            'chat_id': self.chat_id, 'text': text, 'mode': mode})
        events = [json.loads(x) for x in r.text.splitlines()]
        self.assertEqual(events[-1]['type'], 'done', events[-1])
        return events

    def answering(self):
        """要約と、工程の選択と、回答を見分けて返す。"""
        def script(_n, messages):
            if SUMMARIZER in messages[0]['content']:
                return self.text_frames('要約した内容')
            if 'format' in self.calls[-1][1]:
                return self.text_frames('{"mode":"normal","strategy":"direct"}')
            return self.text_frames('答え')
        self.install_infer(script)

    def kinds(self):
        return ['要約' if SUMMARIZER in m[0]['content'] else
                '選択' if 'format' in extra else '回答'
                for m, extra in self.calls]

    def summary(self):
        return self.c.get('/api/chats/%s/summary' % self.chat_id).json()

    def wait_for(self, ready):
        for _ in range(100):
            if ready():
                return
            time.sleep(.05)
        self.fail('裏の仕事が終わらない')

    def test_choosing_and_answering_read_the_same_text_once(self):
        self.answering()
        self.fill(4)
        self.ask()
        (chosen, c_extra), (answered, a_extra) = self.calls
        self.assertEqual(chosen[:-1], answered)
        self.assertEqual(c_extra['tools'], a_extra['tools'])
        self.assertEqual(c_extra['options']['num_ctx'],
                         a_extra['options']['num_ctx'])
        self.assertFalse(c_extra['think'])
        self.assertLessEqual(c_extra['options']['num_predict'], 128)

    def test_the_next_question_only_adds_to_what_was_read(self):
        self.answering()
        self.fill(14)
        self.ask('OK')
        self.ask('あ発言')
        first, second = self.calls[1][0], self.calls[3][0]
        self.assertEqual(second[:len(first)], first)

    def test_the_answer_ends_before_the_summary_is_made(self):
        self.answering()
        self.fill(KEEP_RECENT + SUMMARY_STEP - 2)
        memory.IDLE_AFTER = 0
        self.ask()
        self.assertEqual(self.kinds()[:2], ['選択', '回答'])
        self.wait_for(lambda: self.summary()['content'])
        with closing(self.m.S.db()) as c:
            left = c.execute('SELECT count(*) FROM messages WHERE chat_id=?'
                             ' AND id>?', (self.chat_id,
                                           self.summary()['through_id'])
                             ).fetchone()[0]
        self.assertEqual(left, KEEP_RECENT)
        # 次の質問では、要約と、要約していない発言の全部が渡る。
        self.wait_for(lambda: len(self.calls) == 4)
        self.calls.clear()
        self.ask()
        sent = self.calls[1][0]
        self.assertIn('要約した内容', sent[0]['content'])
        self.assertEqual(len(sent), 1 + KEEP_RECENT + 1)

    def test_what_changed_is_read_before_the_next_question(self):
        # 調べた直後は道具の記録が増え、先頭の文が変わる。質問の前に読んでおく。
        self.answering()
        self.fill(4)
        memory.IDLE_AFTER = 0
        self.ask()
        self.wait_for(lambda: len(self.calls) == 3)
        ahead, extra = self.calls[2]
        self.assertEqual(extra['options']['num_predict'], 1)
        memory.IDLE_AFTER = 60
        self.ask('次の質問')
        chosen, c_extra = self.calls[3]
        self.assertEqual(ahead[:-1], chosen[:len(ahead) - 1])
        self.assertEqual(extra['tools'], c_extra['tools'])
        self.assertEqual(extra['options']['num_ctx'],
                         c_extra['options']['num_ctx'])
        # 読ませるだけで、会話には何も残らない。
        with closing(self.m.S.db()) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM messages')
                             .fetchone()[0], 8)

    def test_a_summary_stopped_halfway_goes_on_from_there(self):
        self.fill(8, 1300)
        asked = []

        def script(_n, messages):
            asked.append(messages[1]['content'])
            if len(asked) == 2:
                raise RuntimeError('譲った')
            return self.text_frames('要約%d' % len(asked))
        self.install_infer(script)
        with self.assertRaises(RuntimeError):
            asyncio.run(self.m.S.summarize_locked(self.chat_id))
        # 渡す範囲は、全部済むまで動かさない。
        self.assertEqual(self.summary()['through_id'], 0)
        asyncio.run(self.m.S.summarize_locked(self.chat_id))
        self.assertGreater(self.summary()['through_id'], 0)
        self.assertIn('要約1', asked[2])
        self.assertEqual(sum('発言000' in t for t in asked), 1)

    def test_a_half_summary_is_dropped_when_its_talk_was_taken_out(self):
        self.fill(8, 1300)
        asked = []

        def script(_n, messages):
            asked.append(messages[1]['content'])
            if len(asked) == 2:
                raise RuntimeError('譲った')
            return self.text_frames('要約%d' % len(asked))
        self.install_infer(script)
        with self.assertRaises(RuntimeError):
            asyncio.run(self.m.S.summarize_locked(self.chat_id))
        with closing(self.m.S.db()) as c:
            c.execute("UPDATE messages SET chat_id='脇' WHERE chat_id=?",
                      (self.chat_id,))
            c.commit()
        self.fill(2)
        asyncio.run(self.m.S.summarize_locked(self.chat_id))
        self.assertNotIn('要約1', asked[2])

    def test_what_is_not_summarized_yet_is_still_passed(self):
        self.answering()
        self.m.S.summarize_later = lambda *a, **k: None
        self.fill(30)
        self.ask()
        self.assertEqual(self.kinds(), ['選択', '回答'])
        text = json.dumps(self.calls[1][0], ensure_ascii=False)
        self.assertTrue(all('発言%03d' % i in text for i in range(30)))

    def test_only_what_does_not_fit_is_summarized_first(self):
        self.answering()
        self.m.CONFIG.update(max_context=16384, model_context_limits={})
        self.fill(30, 700)
        events = self.ask()
        self.assertEqual(self.kinds()[0], '要約')
        self.assertIn('選択', self.kinds())
        self.assertTrue(any('入り切らない' in str(e.get('text'))
                            for e in events))
        sent = self.calls[self.kinds().index('回答')][0]
        self.assertIn('要約した内容', sent[0]['content'])
        # 要約した所と、本文で渡した所の間に、抜けが無い。
        numbers = [int(m['content'][2:5]) for m in sent[1:-1]]
        self.assertEqual(numbers, list(range(numbers[0], 30)))

    def test_a_summary_edited_meanwhile_is_not_overwritten(self):
        self.fill(4)

        def script(_n, _messages):
            with closing(self.m.S.db()) as c:
                c.execute('INSERT INTO summaries VALUES (?,?,?,?) ON CONFLICT'
                          '(chat_id) DO UPDATE SET content=excluded.content',
                          (self.chat_id, '本人が直した', 0, 0))
                c.commit()
            return self.text_frames('機械の要約')
        self.install_infer(script)
        asyncio.run(self.m.S.summarize_locked(self.chat_id))
        self.assertEqual(self.summary()['content'], '本人が直した')

    def test_the_search_does_not_repeat_what_is_passed_as_talk(self):
        self.answering()
        self.fill(6)
        self.ask('発言001')
        self.assertNotIn('資料検索結果', self.calls[1][0][0]['content'])


# 土台にしたクラスのテストは、ここでは動かさない。
for _name in dir(_ChatLoopTest):
    if _name.startswith('test_'):
        setattr(QuickReplyTest, _name, None)
del _ChatLoopTest

if __name__ == '__main__':
    unittest.main()
