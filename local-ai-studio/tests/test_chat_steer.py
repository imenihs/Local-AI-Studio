# -*- coding: utf-8 -*-
"""回答の途中で言葉を足す（チャットエージェント設計 §132）。"""
import asyncio
import json
import threading
import time
import unittest

from studio import chat_steer
from studio.chat_partial import INTERRUPTED, STOPPED
from tests.test_chat_agent import ChatLoopTest as _ChatLoopTest

DONE = {'done': True, 'done_reason': 'stop'}
FOREVER = 'forever'


class SteerTest(_ChatLoopTest):
    def setUp(self):
        super().setUp()

        async def no_pages(_text):
            return []
        self.m.S.web_sources_for = no_pages

    def install(self, script):
        """script のフレームに FOREVER があれば、そこで止まったままになる。"""
        async def infer(h, model, messages, stream=False, **extra):
            self.calls.append([dict(m) for m in messages])
            for frame in script(len(self.calls), messages):
                if frame == FOREVER:
                    self.stuck.set()
                    await asyncio.sleep(60)
                else:
                    yield frame
        self.stuck = threading.Event()
        self.m.infer = infer

    def new(self):
        return self.c.post('/api/chats', json={}).json()['id']

    def post(self, cid, text, **extra):
        return self.c.post('/api/chat', json={
            'chat_id': cid, 'text': text, 'mode': 'qwen',
            'reasoning_effort': 'none', **extra})

    def begin(self, cid, text, **extra):
        got = []
        thread = threading.Thread(
            target=lambda: got.append(self.post(cid, text, **extra).text))
        thread.start()
        self.addCleanup(thread.join, 20)
        return thread, got

    def run_id(self, cid, text=None):
        for _ in range(200):
            run = self.c.get(f'/api/chats/{cid}/run').json()['run']
            if run and text in (None, run['text']):
                return run['id']
            time.sleep(.02)
        self.fail('回答が始まらない')

    def saved(self, cid):
        return [(m['role'], m['content']) for m in self.c.get(
            f'/api/chats/{cid}/messages').json()['messages']]

    @staticmethod
    def events(text):
        return [json.loads(x) for x in text.splitlines() if x.strip()]

    def hold_tool(self, result):
        """ツールの途中で止まり、合図で result を返す。"""
        agent = self.m.dev_jobs.chat_agent
        original = agent.execute
        inside, gate, ran = threading.Event(), threading.Event(), []

        def execute(scope, tool, args, *rest):
            ran.append(tool)
            inside.set()
            gate.wait(20)
            return result
        agent.execute = execute
        self.addCleanup(setattr, agent, 'execute', original)
        self.addCleanup(gate.set)
        return inside, gate, ran

    def test_words_added_while_writing_continue_the_same_talk(self):
        self.install(lambda n, m: [
            {'message': {'content': '書きかけ'}}, FOREVER] if n == 1
            else self.text_frames('続きです'))
        cid = self.new()
        first, got = self.begin(cid, '選び方は？')
        self.assertTrue(self.stuck.wait(20))
        reply = self.events(self.post(
            cid, '予算は3万円', interrupt_run_id=self.run_id(cid)).text)
        first.join(20)
        self.assertEqual(self.events(got[0])[-1]['type'], 'interrupted')
        before = next(e for e in reply if e['type'] == 'before')
        self.assertEqual((before['question'], before['text']), (
            '選び方は？', '書きかけ\n\n' + INTERRUPTED))
        self.assertEqual(reply[-1]['type'], 'done')
        # 読み直さずに済むよう、前に渡した文はそのままで、後ろに足すだけ。
        self.assertEqual(self.calls[1], self.calls[0] + [
            {'role': 'assistant', 'content': '書きかけ'},
            {'role': 'user', 'content': '予算は3万円'}])
        self.assertEqual(self.saved(cid), [
            ('user', '選び方は？'), ('assistant', '書きかけ\n\n' + INTERRUPTED),
            ('user', '予算は3万円'), ('assistant', '続きです')])
        # その後の質問は、ふつうの会話として渡る。
        self.post(cid, 'ありがとう').raise_for_status()
        self.assertEqual([m['content'] for m in self.calls[-1][1:]], [
            '選び方は？', '書きかけ\n\n' + INTERRUPTED, '予算は3万円',
            '続きです', 'ありがとう'])

    def test_nothing_is_put_between_when_nothing_was_written(self):
        self.install(lambda n, m: [
            {'message': {'content': '', 'thinking': '考え中'}}, FOREVER]
            if n == 1 else self.text_frames('はい'))
        cid = self.new()
        first, _ = self.begin(cid, '旅行先は？')
        self.assertTrue(self.stuck.wait(20))
        self.post(cid, '車は無い', interrupt_run_id=self.run_id(cid))
        first.join(20)
        self.assertEqual(self.calls[1], self.calls[0] + [
            {'role': 'user', 'content': '車は無い'}])
        self.assertEqual([t for _, t in self.saved(cid)], [
            '旅行先は？', INTERRUPTED, '車は無い', 'はい'])

    def test_a_running_tool_ends_first_and_its_result_is_used(self):
        inside, gate, ran = self.hold_tool({'files': ['a.py']})
        self.install(lambda n, m: [
            self.tool_frame('list_workspace_files', {'path': 'x'}),
            self.tool_frame('git_commit', {}), DONE] if n == 1
            else self.text_frames('a.py です'))
        cid = self.new()
        first, _ = self.begin(cid, '調べて')
        self.assertTrue(inside.wait(20))
        second, got = self.begin(
            cid, '短く', interrupt_run_id=self.run_id(cid))
        self.run_id(cid, '短く')
        time.sleep(1.3)
        self.assertEqual(len(self.calls), 1)  # 終わるまで、区切らない
        gate.set()
        first.join(20)
        second.join(20)
        events = self.events(got[0])
        self.assertIn(chat_steer.WAITING, [e.get('text') for e in events])
        self.assertEqual(events[-1]['type'], 'done')
        self.assertEqual(ran, ['list_workspace_files'])  # 次の操作は始めない
        asked, result, added = self.calls[1][-3:]
        self.assertEqual(
            [c['function']['name'] for c in asked['tool_calls']],
            ['list_workspace_files'])
        self.assertIn('a.py', result['content'])
        self.assertEqual(added, {'role': 'user', 'content': '短く'})
        kept = self.saved(cid)[1][1]
        self.assertIn('- list_workspace_files: ok', kept)
        self.assertNotIn('不明', kept)

    def test_waiting_for_a_job_is_cut_at_once(self):
        agent = self.m.dev_jobs.chat_agent
        original, asked, waited = agent.execute, [], threading.Event()

        def execute(*args, **kwargs):
            asked.append(1)
            if len(asked) > 3:
                waited.set()
            return {'id': 'c' * 32, 'status': 'running'}
        agent.execute = execute
        self.addCleanup(setattr, agent, 'execute', original)
        self.install(lambda n, m: self.text_frames('はい')
                     if m[-1]['content'] == 'もういい' else [
            self.tool_frame('get_development_job', {'id': 'c' * 32}), DONE])
        cid = self.new()
        first, _ = self.begin(cid, '進み具合は？')
        self.assertTrue(waited.wait(30))
        self.post(cid, 'もういい', interrupt_run_id=self.run_id(cid))
        first.join(20)
        saved = self.saved(cid)
        self.assertIn('c' * 32, saved[1][1])
        self.assertNotIn('不明', saved[1][1])
        self.assertEqual(saved[-1], ('assistant', 'はい'))

    def test_two_additions_stay_in_order(self):
        inside, gate, _ = self.hold_tool({'files': ['a.py']})
        self.install(lambda n, m: [
            self.tool_frame('list_workspace_files', {}), DONE] if n == 1
            else self.text_frames('はい'))
        cid = self.new()
        threads = [self.begin(cid, '調べて')[0]]
        self.assertTrue(inside.wait(20))
        for text in ('1つ目', '2つ目'):
            threads.append(self.begin(
                cid, text, interrupt_run_id=self.run_id(cid))[0])
            self.run_id(cid, text)
        gate.set()
        for thread in threads:
            thread.join(20)
        saved = self.saved(cid)
        self.assertEqual([t for r, t in saved if r == 'user'],
                         ['調べて', '1つ目', '2つ目'])
        self.assertEqual(saved[3][1], INTERRUPTED)
        self.assertEqual(saved[5][1], 'はい')
        self.assertEqual([m['content'] for m in self.calls[-1][-2:]],
                         ['1つ目', '2つ目'])
        self.assertIn('a.py', str(self.calls[-1]))

    def test_stop_while_waiting_stops_both(self):
        inside, _, _ = self.hold_tool({'ok': True})
        self.install(lambda n, m: [self.tool_frame('git_commit', {}), DONE])
        cid = self.new()
        first, _ = self.begin(cid, 'コミットして')
        self.assertTrue(inside.wait(20))
        second, got = self.begin(
            cid, '待って', interrupt_run_id=self.run_id(cid))
        ident = self.run_id(cid, '待って')
        time.sleep(.3)
        reply = self.c.delete('/api/chat/runs/' + ident).json()
        first.join(20)
        second.join(20)
        self.assertEqual((reply['cancelled'], reply['kept']), (True, None))
        self.assertEqual([e['type'] for e in self.events(got[0])][-2:],
                         ['before', 'cancelled'])
        saved = self.saved(cid)
        self.assertEqual(len(saved), 2)
        self.assertIn('git_commit: 途中で終わったため、結果は不明', saved[1][1])
        self.assertIsNone(self.c.get(f'/api/chats/{cid}/run').json()['run'])

    def test_plain_stop_is_still_a_stop(self):
        self.install(lambda n, m: [{'message': {'content': 'あ'}}, FOREVER])
        cid = self.new()
        first, _ = self.begin(cid, '話して')
        self.assertTrue(self.stuck.wait(20))
        self.c.delete('/api/chat/runs/' + self.run_id(cid))
        first.join(20)
        self.assertEqual(self.saved(cid)[1][1], 'あ\n\n' + STOPPED)

    def test_the_first_question_was_lost(self):
        entered, gate = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        original = self.m.S.build_context

        def broken(*args, **kwargs):
            entered.set()
            gate.wait(20)
            raise RuntimeError('読めない')
        self.m.S.build_context = broken
        self.addCleanup(setattr, self.m.S, 'build_context', original)
        self.install(lambda n, m: self.text_frames('はい'))
        cid = self.new()
        first, _ = self.begin(cid, '1つ目')
        self.assertTrue(entered.wait(20))
        second, got = self.begin(
            cid, '2つ目', interrupt_run_id=self.run_id(cid))
        self.run_id(cid, '2つ目')
        gate.set()
        first.join(20)
        second.join(20)
        events = self.events(got[0])
        before = next(e for e in events if e['type'] == 'before')
        self.assertNotIn('assistant_id', before)
        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('読めない', events[-1]['text'])
        self.assertEqual((self.saved(cid), self.calls), ([], []))

    def test_the_first_answer_had_just_finished(self):
        self.install(lambda n, m: self.text_frames(f'答え{n}'))
        cid = self.new()
        ident = self.events(self.post(cid, '1つ目').text)[0]['id']
        events = self.events(self.post(
            cid, '2つ目', interrupt_run_id=ident).text)
        before = next(e for e in events if e['type'] == 'before')
        self.assertEqual(before['text'], '答え1')
        self.assertEqual([t for _, t in self.saved(cid)],
                         ['1つ目', '答え1', '2つ目', '答え2'])

    def test_a_talk_too_long_to_carry_is_rebuilt(self):
        original = chat_steer.carry_over
        chat_steer.carry_over = lambda *a: [
            {'role': 'system', 'content': '指示'},
            {'role': 'user', 'content': '長い話。' * 60000}]
        self.addCleanup(setattr, chat_steer, 'carry_over', original)
        self.install(lambda n, m: [{'message': {'content': 'あ'}}, FOREVER]
                     if n == 1 else self.text_frames('はい'))
        cid = self.new()
        first, _ = self.begin(cid, '話して')
        self.assertTrue(self.stuck.wait(20))
        events = self.events(self.post(
            cid, '短く', interrupt_run_id=self.run_id(cid)).text)
        first.join(20)
        self.assertEqual(events[-1]['type'], 'done', events[-3:])
        self.assertEqual([m['content'] for m in self.calls[-1][1:]],
                         ['話して', 'あ\n\n' + INTERRUPTED, '短く'])

    def test_refused_without_touching_the_running_answer(self):
        self.install(lambda n, m: [{'message': {'content': 'あ'}}, FOREVER])
        cid, other = self.new(), self.new()
        first, _ = self.begin(cid, '話して')
        self.assertTrue(self.stuck.wait(20))
        ident = self.run_id(cid)
        for chat, extra, code in (
                (cid, {}, 409), (cid, {'interrupt_run_id': 'x'}, 409),
                (other, {'interrupt_run_id': ident}, 404),
                (cid, {'interrupt_run_id': ident, 'mode': 'cloud',
                       'localai': {'allow_cloud': True}}, 409)):
            self.assertEqual(self.post(
                chat, 'え', **extra).status_code, code, extra)
        self.assertEqual(self.run_id(cid), ident)
        self.c.delete('/api/chat/runs/' + ident)
        first.join(20)


class CarryTest(unittest.TestCase):
    def test_only_what_ran_is_carried(self):
        call = {'role': 'assistant', 'content': '', 'tool_calls': ['a', 'b']}
        ask, got = {'role': 'user', 'content': 'q'}, {
            'role': 'tool', 'content': '1'}
        carry = chat_steer.carry_over
        self.assertEqual(carry([ask, call, got]), [
            ask, {**call, 'tool_calls': ['a']}, got])
        self.assertEqual(carry([ask, call]), [ask])
        self.assertEqual(carry([ask, {**call, 'content': '見ます'}]), [
            ask, {'role': 'assistant', 'content': '見ます'}])
        limit = {'role': 'user', 'content': '予算切れ'}
        self.assertEqual(carry([ask, limit], '途中', limit), [
            ask, {'role': 'assistant', 'content': '途中'}])
        self.assertEqual(call['tool_calls'], ['a', 'b'])  # 元は変えない


# 借りた準備だけを使う。元のクラスの試験を、ここでもう一度動かさない。
for _name in dir(_ChatLoopTest):
    if _name.startswith('test_'):
        setattr(SteerTest, _name, None)
del _ChatLoopTest


if __name__ == '__main__':
    unittest.main()
