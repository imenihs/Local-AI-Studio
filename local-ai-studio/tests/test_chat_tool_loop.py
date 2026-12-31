# -*- coding: utf-8 -*-
"""同じ読取を繰り返しても作業を続けられること（§74、C-02・T-16）。"""
import asyncio
import json
import unittest
from unittest.mock import patch

from studio import chat_tool_loop, engine
from studio.chat_tool_loop import (OMITTED, InferenceLock, InferenceTurn,
                                   ReadLog, make_room)
from studio.tool_lanes import spawn
from tests.test_chat_agent import ChatLoopTest as _ChatLoopTest

DONE = {'done': True, 'done_reason': 'stop'}


class InferenceTurnTest(unittest.IsolatedAsyncioTestCase):
    async def test_yielded_turn_lets_others_in_and_still_counts_as_busy(self):
        lock, order = InferenceLock(), []

        async def job():
            async with InferenceTurn(lock):
                order.append('job')
        async with InferenceTurn(lock) as turn:
            waiting = asyncio.create_task(job())
            await asyncio.sleep(0)
            self.assertEqual(order, [])
            async with turn.yielded():
                await waiting
                # 待っている回答があるので、再起動や更新は始めさせない。
                self.assertTrue(lock.locked())
            order.append('chat')
            self.assertTrue(turn.held)
        self.assertEqual(order, ['job', 'chat'])
        self.assertFalse(lock.locked())

    async def test_cancel_while_yielded_does_not_release_others_turn(self):
        lock, waiting = InferenceLock(), asyncio.Event()

        async def chat():
            async with InferenceTurn(lock) as turn:
                async with turn.yielded():
                    waiting.set()
                    await asyncio.sleep(60)
        task = asyncio.create_task(chat())
        await waiting.wait()
        async with InferenceTurn(lock):
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(lock.locked())
        self.assertFalse(lock.locked())


class ReadLogTest(unittest.TestCase):
    def read(self, log, result, text):
        message = {'content': log.text('s', result, text)}
        log.remember('s', message)
        return message

    def test_unchanged_is_short_and_change_is_full(self):
        log, long = ReadLog(), 'x' * 1000
        first = self.read(log, {'v': 1}, long)
        self.assertEqual(first['content'], long)
        self.assertIn('same_as_call',
                      self.read(log, {'v': 1}, long)['content'])
        self.assertEqual(self.read(log, {'v': 2}, long)['content'], long)
        # 前の本文を省いた後は、同じ内容でも全文を返す。
        again = self.read(log, {'v': 1}, long)
        again['content'] = OMITTED
        self.assertEqual(self.read(log, {'v': 1}, long)['content'], long)
        self.assertIn('same_as_call',
                      self.read(log, {'v': 1}, long)['content'])

    def test_a_file_changed_between_two_reads_is_told(self):
        # V-02: 古い行と新しい行を、同じ版のものとして混ぜさせない。
        log = ReadLog()

        def page(file, version):
            return log.versioned({'workspace': 'w', 'file': file, 'text': 't',
                                  'version': version})
        self.assertEqual(page('a.py', 'v1'),
                         {'workspace': 'w', 'file': 'a.py', 'text': 't'})
        self.assertNotIn('changed', page('a.py', 'v1'))
        self.assertNotIn('changed', page('b.py', 'v2'))
        self.assertIn('読み直す', page('a.py', 'v2')['changed'])
        self.assertNotIn('changed', page('a.py', 'v2'))

    def test_repeated_search_says_how_to_go_on(self):
        log, long = ReadLog(), 'x' * 2000
        for result, word in (({'v': 1}, '何度読んでも変わらない'),
                             ({'v': 2, 'next_cursor': 'a.py:3'}, 'cursor'),
                             ({'v': 3, 'status': 'running'}, None)):
            self.read(log, result, long)
            again = json.loads(self.read(log, result, long)['content'])
            self.assertEqual('何度読んでも変わらない' in again['note'],
                             word == '何度読んでも変わらない')
            self.assertEqual(again.get('next_cursor'),
                             result.get('next_cursor'))

    def test_repeated_error_keeps_its_reason(self):
        log = ReadLog()
        text = '{"error": "%s"}' % ('接続できません' * 100)
        for _ in range(2):
            self.assertEqual(self.read(log, {'error': 'e'}, text)['content'],
                             text)

    def test_room_is_made_from_the_oldest_and_the_last_one_is_kept(self):
        messages = [{'role': 'user', 'content': 'q' * 500}]
        for c in 'abc':
            messages += [{'role': 'assistant', 'content': '',
                          'tool_calls': [c]},
                         {'role': 'tool', 'content': c * 500}]
        old = messages[2]
        self.assertTrue(make_room(messages))
        self.assertEqual(old['content'], OMITTED)
        self.assertEqual(messages[4]['content'], 'b' * 500)
        while make_room(messages):
            pass
        self.assertEqual([m['role'] for m in messages],
                         ['user', 'assistant', 'tool'])
        self.assertEqual(messages[0]['content'], 'q' * 500)
        self.assertEqual(messages[2]['content'], 'c' * 500)

    @staticmethod
    def calls(name, *texts):
        return [{'role': 'assistant', 'content': '', 'tool_calls': [
            {'function': {'name': name, 'arguments': {'n': i}}}
            for i in range(len(texts))]},
            *({'role': 'tool', 'content': t} for t in texts)]

    def test_unread_reads_are_taken_back_and_the_list_is_kept(self):
        # 一覧を無くすと、モデルが無いファイル名を作って読みに行く。
        read = 'read_workspace_source'
        messages = self.calls('list_workspace_files', '一覧' * 100) \
            + self.calls(read, 'a' * 4000) \
            + self.calls(read, 'b' * 4000, 'c' * 4000, 'd' * 4000)
        for shown in (['一覧' * 100, OMITTED, 'b' * 4000, 'c' * 4000,
                       'd' * 4000],
                      ['一覧' * 100, OMITTED, 'b' * 4000, 'c' * 4000],
                      ['一覧' * 100, OMITTED, 'b' * 4000],
                      [OMITTED, OMITTED, 'b' * 4000]):
            self.assertTrue(make_room(messages))
            self.assertEqual([m['content'] for m in messages
                              if m['role'] == 'tool'], shown)
            asked = [c for m in messages for c in m.get('tool_calls') or []]
            self.assertEqual(len(asked), len(shown))

    def test_a_call_that_changes_something_is_never_taken_back(self):
        messages = self.calls('git_commit', 'x' * 4000, 'y' * 4000)
        self.assertTrue(make_room(messages))
        self.assertEqual([m['content'] for m in messages[1:]],
                         [OMITTED, 'y' * 4000])
        self.assertEqual(len(messages[0]['tool_calls']), 2)
        self.assertFalse(make_room(messages))

    def test_a_past_call_is_dropped_before_anything_is_read(self):
        # 前の会話の呼び出し（§117）は、読み終えているので最後の1件でも空ける。
        messages = [{'role': 'user', 'content': '前'},
                    {'role': 'assistant', 'content': '', 'tool_calls': ['a']},
                    {'role': 'tool', 'content': '短い'},
                    {'role': 'assistant', 'content': '前の回答'},
                    {'role': 'user', 'content': '今'}]
        self.assertFalse(make_room(list(messages)))
        self.assertTrue(make_room(messages, unread=False))
        self.assertEqual([m['content'] for m in messages],
                         ['前', '前の回答', '今'])
        self.assertFalse(make_room(messages, unread=False))


class RepeatedReadChatTest(_ChatLoopTest):
    """実アプリのチャット経路。モデルの応答だけを模擬する。"""

    def setUp(self):
        super().setUp()
        p = patch.object(chat_tool_loop, 'POLL_SECONDS', 0.02)
        p.start()
        self.addCleanup(p.stop)

    def stub(self, func):
        agent = self.m.dev_jobs.chat_agent
        original = agent.execute
        agent.execute = lambda scope, name, args: (
            func(name, args) or original(scope, name, args))
        self.addCleanup(setattr, agent, 'execute', original)

    def config(self, **values):
        original = engine.chat_agent_config
        p = patch.object(engine, 'chat_agent_config',
                         lambda c: {**original(c), **values})
        p.start()
        self.addCleanup(p.stop)

    # 文脈があふれたときの書き留め（§107）への返事。既定は、書けなかった場合。
    written = 'まとめられません'

    def plan(self, *calls, answer='終わりました。', effort='none'):
        def script(n, _messages):
            asked = [extra for _, extra in self.calls]
            if 'format' in asked[-1]:
                return self.text_frames(self.written)
            n -= sum('format' in extra for extra in asked)
            if n <= len(calls):
                self.assertIn('tools', self.calls[-1][1], n)
                return [self.tool_frame(*calls[n - 1]), DONE]
            return self.text_frames(answer)
        self.install_infer(script)
        _, events = self.chat(effort=effort)
        self.assertEqual(events[-1]['type'], 'done', events[-1])
        return events

    def results(self):
        return [m['content'] for m in self.calls[-1][0]
                if m.get('role') == 'tool']

    def test_an_unreadable_choice_of_steps_is_answered_directly(self):
        # T-13: 工程を読み取れないときに、数分かかる固定の工程へ入らない。
        for reply in ('{"mode":"detail"}', '{"mode":"code","strategy":"?"}',
                      'こわれた返事'):
            with self.subTest(reply=reply):
                self.calls.clear()
                self.install_infer(lambda n, _messages, reply=reply:
                                   self.text_frames(reply if n == 1 else '答え'))
                chat = self.c.post('/api/chats', json={}).json()['id']
                r = self.c.post('/api/chat', json={
                    'chat_id': chat, 'text': '調べて', 'mode': 'auto'})
                self.assertIn('工程: direct', r.text)
                self.assertEqual(len(self.calls), 2)

    def test_a_failure_after_a_tool_tells_the_real_reason(self):
        # ツールの結果を、専門モデルの下書きと取り違えない。
        def script(n, _messages):
            if n == 1:
                return self.text_frames('{"mode":"detail","strategy":"direct"}')
            if n == 2:
                return [self.tool_frame('list_workspace_files', {}), DONE]
            raise RuntimeError('offline')
        self.install_infer(script)
        chat = self.c.post('/api/chats', json={}).json()['id']
        r = self.c.post('/api/chat', json={
            'chat_id': chat, 'text': '調べて', 'mode': 'auto'})
        events = [json.loads(x) for x in r.text.splitlines()]
        self.assertGreater(len(self.calls), 2)
        self.assertEqual((events[-1]['type'], events[-1]['text']),
                         ('error', 'offline'))
        saved = self.c.get('/api/chats/' + chat).json()[-1]['content']
        self.assertIn('list_workspace_files', saved)
        self.assertNotIn('専門処理', saved)

    def test_thinking_gives_way_before_tools_and_unread_results(self):
        # 上限が16,384のモデルでは、道具の説明と思考の分でほぼ埋まる。
        # 前は、少し読んだだけで容量不足のエラーになり、回答が終わっていた。
        self.m.CONFIG.update(max_context=16384, model_context_limits={})
        self.stub(lambda name, args: {'text': 'あ' * 2500})
        events = self.plan(('list_workspace_files', {}), effort=None)
        self.assertIn('あ' * 2000, self.results()[-1])
        self.assertIn('tools', self.calls[-1][1])
        said = [e['text'] for e in events if e['type'] == 'warning']
        self.assertEqual(sum('思考を省いて' in t for t in said), 1, said)
        self.assertFalse([t for t in said if 'ツールなしで' in t], said)

    def test_the_thought_before_a_call_goes_back_in_the_same_answer(self):
        # 渡し返さないと、gemma が空の思考を繰り返して返事が出なくなる。
        self.stub(lambda name, args: {'text': '結果'})

        def script(n, _messages):
            if n == 1:
                return [{'message': {'thinking': '一覧を'}},
                        {'message': {'thinking': '見る。'}},
                        self.tool_frame('list_workspace_files', {}), DONE]
            return self.text_frames('終わりました。')
        self.install_infer(script)
        cid, events = self.chat(effort=None)
        called = [m for m in self.calls[-1][0] if m.get('tool_calls')]
        self.assertEqual([m['thinking'] for m in called], ['一覧を見る。'])
        # 次の質問には持ち越さない。保存もしない。
        shown = ''.join(e['text'] for e in events if e['type'] == 'token')
        self.assertNotIn('一覧を見る', shown)
        self.c.post('/api/chat', json={
            'chat_id': cid, 'text': '次', 'mode': 'qwen'})
        self.assertNotIn('一覧を見る', str(self.calls[-1][0]))

    def test_thinking_stays_while_there_is_room(self):
        self.m.CONFIG.update(max_context=32768, model_context_limits={})
        self.stub(lambda name, args: {'text': 'あ' * 2500})
        events = self.plan(('list_workspace_files', {}), effort=None)
        self.assertFalse([e for e in events if e['type'] == 'warning'
                          and '思考を省いて' in e['text']])

    def test_job_that_needs_the_model_finishes_while_the_chat_waits(self):
        state = {'id': 'j1', 'status': 'queued'}

        async def job():
            async with InferenceTurn(self.m.lock):
                state['status'] = 'needs_review'

        def execute(name, _args):
            if name == 'submit_development_job':
                spawn(job)
                return dict(state)
            if name == 'get_development_job':
                return dict(state)
        self.stub(execute)
        self.plan(('submit_development_job', {'goal': 'x', 'files': ['a']}),
                  ('get_development_job', {'id': 'j1'}),
                  ('get_development_job', {'id': 'j1'}),
                  ('get_development_diff', {'id': 'j1'}))
        self.assertIn('queued', self.results()[1])
        self.assertIn('needs_review', self.results()[2])
        # 確認の後も、別の操作（差分の取得）へ進めている。
        self.assertEqual(len(self.results()), 4)

    def test_rules_reach_the_model_whole_and_are_not_a_success(self):
        # 先に渡した指示書（§100）。ふつうの結果の長さ（8000字）で切らず、
        # 候補を作っていないことを、画面にも実行の記録にも残す。
        rules = 'rule ' * 2000 + '終わり'
        self.stub(lambda name, _args: {
            'status': 'instructions_required', 'instructions': rules}
            if name == 'submit_candidate_patch' else None)
        events = self.plan(('submit_candidate_patch', {'goal': 'x'}))
        self.assertIn('終わり', self.results()[0])
        shown = [e for e in events if e['type'] == 'tool'][-1]
        self.assertEqual(shown['phase'], 'instructions_required')
        self.assertIn('未実行', shown['text'])
        text = ''.join(e.get('text', '') for e in events
                       if e['type'] == 'token')
        self.assertIn('submit_candidate_patch: instructions_required', text)

    def test_every_way_of_asking_about_a_job_lets_it_run(self):
        # 差分や候補の中身を聞き続けても、順番を譲る（§98）。譲らないと、
        # 聞いているチャットのせいで、ジョブが推論を始められない。
        for name, args, reply in (
                ('get_development_diff', {'id': 'j1'}, {'text': ''}),
                ('read_candidate_source', {'id': 'j1', 'file': 'a.py'},
                 {'text': 'old'}),
                ('run_isolated_command',
                 {'command': 'python a.py', 'candidate_id': 'j1'},
                 {'error': '候補を作っている途中です'})):
            with self.subTest(name=name):
                state = {'status': 'running'}

                async def job(state=state):
                    async with InferenceTurn(self.m.lock):
                        state['status'] = 'needs_review'

                def execute(called, _args, name=name, reply=reply,
                            state=state, job=job):
                    if called == 'submit_development_job':
                        spawn(job)
                        return {'id': 'j1', 'status': 'queued'}
                    if called == name:
                        return {**state, **(reply if state['status']
                                            == 'running' else {'text': 'new'})}
                self.stub(execute)
                self.calls.clear()
                self.plan(('submit_development_job',
                           {'goal': 'x', 'files': ['a']}),
                          (name, args), (name, args))
                self.assertIn('running', self.results()[1])
                self.assertIn('needs_review', self.results()[2])

    def test_waiting_for_a_job_does_not_use_up_the_working_time(self):
        # 作業時間1秒に対し、ジョブは2秒かかる。終わった後も操作を続けられる。
        self.config(tool_budget_seconds=1, tool_timeout_seconds=1,
                    wait_seconds=30)
        state = {'id': 'j1', 'status': 'running'}

        async def job():
            await asyncio.sleep(2)
            async with InferenceTurn(self.m.lock):
                state['status'] = 'needs_review'

        def execute(name, _args):
            if name == 'submit_development_job':
                spawn(job)
                return dict(state)
            if name == 'get_development_job':
                return dict(state)
            if name == 'get_development_diff':
                return {'text': 'DIFF', 'status': state['status']}
        self.stub(execute)
        events = self.plan(
            ('submit_development_job', {'goal': 'x', 'files': ['a']}),
            ('get_development_job', {'id': 'j1'}),
            ('get_development_job', {'id': 'j1'}),
            ('get_development_diff', {'id': 'j1'}))
        self.assertIn('needs_review', self.results()[2])
        self.assertIn('DIFF', self.results()[3])
        texts = [e.get('text', '') for e in events]
        self.assertFalse([t for t in texts if '時間予算' in t])
        # 待っている間も、経過を出し続ける。
        self.assertTrue([t for t in texts if '待っています（' in t], texts)

    def test_waiting_for_a_person_is_short_and_counts_as_working(self):
        self.config(tool_budget_seconds=1, tool_timeout_seconds=30,
                    wait_seconds=600)
        self.stub(lambda name, args: {'approval_status': 'pending'}
                  if name == 'get_approval_request' else None)

        def script(n, _messages):
            if 'tools' in self.calls[-1][1]:
                return [self.tool_frame('get_approval_request',
                                        {'approval_request_id': 'a'}), DONE]
            return self.text_frames('承認を待っています。')
        self.install_infer(script)
        _, events = self.chat()
        self.assertEqual(events[-1]['type'], 'done')
        self.assertTrue(any('時間予算' in e.get('text', '') for e in events))

    def test_finished_reading_is_not_waited_for(self):
        for name in ('get_development_diff', 'read_candidate_source'):
            self.assertFalse(chat_tool_loop.in_progress(
                name, {'status': 'needs_review'}))
        self.assertFalse(chat_tool_loop.in_progress(
            'run_isolated_command', {'status': 'completed'}))

    def test_temporary_error_can_be_retried(self):
        answers = [{'error': '一時的に接続できません'}, {'log': '復旧後'}]
        self.stub(lambda name, args: answers.pop(0)
                  if name == 'git_log' else None)
        self.plan(('git_log', {}), ('git_log', {}))
        self.assertIn('一時的', self.results()[0])
        self.assertIn('復旧後', self.results()[1])

    def test_unchanged_read_does_not_close_other_tools(self):
        body = {'log': '同じ履歴' * 200}
        self.stub(lambda name, args: body if name == 'git_log' else None)
        events = self.plan(('git_log', {}), ('git_log', {}), ('git_log', {}),
                           ('list_workspace_files', {'workspace': 'self'}))
        self.assertIn('"unchanged": true', self.results()[1])
        self.assertIn('"times_read": 3', self.results()[2])
        self.assertIn('app.py', self.results()[3])
        self.assertFalse([e for e in events
                          if 'ツールなしで' in e.get('text', '')])

    def test_endless_waiting_ends_by_time_with_an_answer(self):
        # 待つ時間にも作業時間にも上限があり、両方を使い切れば止まる（§98）。
        self.config(tool_budget_seconds=1, tool_timeout_seconds=30,
                    wait_seconds=1)
        self.stub(lambda name, args: {'id': 'j1', 'status': 'running'}
                  if name == 'get_development_job' else None)

        def script(n, _messages):
            if 'tools' in self.calls[-1][1]:
                return [self.tool_frame('get_development_job', {'id': 'j1'}),
                        DONE]
            return self.text_frames('ジョブ j1 は実行中です。')
        self.install_infer(script)
        _, events = self.chat()
        self.assertEqual(events[-1]['type'], 'done')
        self.assertTrue(any('時間予算' in e.get('text', '') for e in events))
        # 待っている間に推論を空回りさせない。
        self.assertLessEqual(len(self.calls), 4)
        self.assertFalse(self.m.lock.locked())

    def test_endless_reading_ends_with_an_answer_not_an_error(self):
        self.config(tool_budget_seconds=3)
        count = []
        self.stub(lambda name, args: {'log': count.append(1) or len(count)}
                  if name == 'git_log' else None)

        def script(n, _messages):
            if 'tools' in self.calls[-1][1]:
                return [self.tool_frame('git_log', {'path': '長' * 3000}),
                        DONE]
            return self.text_frames('ここまでの結果です。')
        self.install_infer(script)
        _, events = self.chat()
        self.assertEqual(events[-1]['type'], 'done', events[-1])
        self.assertGreater(len(count), 12)

    def test_context_overflow_drops_old_results_and_continues(self):
        # 結果1件（約7000トークン）が収まり、8件は収まらない上限に固定する。
        self.m.CONFIG.update(max_context=32768,
                             model_context_limits={'qwen': 32768})
        self.stub(lambda name, args: {'log': str(args['limit']) + '漢' * 7000}
                  if name == 'git_log' else None)
        events = self.plan(*[('git_log', {'limit': n}) for n in range(1, 9)])
        shown = self.results()
        self.assertEqual(shown[0], OMITTED)
        self.assertIn('8漢漢', shown[-1])
        self.assertTrue(any('省略しながら' in e.get('text', '')
                            for e in events))


# 親クラスの試験は test_chat_agent で実行済み。二重に走らせない。
for _name in dir(_ChatLoopTest):
    if _name.startswith('test_') and _name not in vars(RepeatedReadChatTest):
        setattr(RepeatedReadChatTest, _name, None)
del _ChatLoopTest


if __name__ == '__main__':
    unittest.main()
