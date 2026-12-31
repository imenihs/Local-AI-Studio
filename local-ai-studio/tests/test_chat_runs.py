"""Web UI answers run in the background: a dropped connection neither cancels nor loses them."""
import asyncio
import json
import threading
import unittest

from studio.chat_partial import FAILED, STOPPED, footer, unfinished
from studio.chat_runs import ChatRuns
from tests.test_chat_agent import ChatLoopTest as _ChatLoopTest
from tests.test_web_sources import AppCopyCase


def kinds(lines):
    return [json.loads(line)['type'] for line in lines]


class RunsTest(unittest.TestCase):
    def test_replay_live_and_survive_reader_leaving(self):
        async def go():
            runs = ChatRuns()
            gate = asyncio.Event()

            async def engine():
                yield '{"type":"token","text":"a"}\n'
                await gate.wait()
                yield '{"type":"token","text":"b"}\n'
                yield '{"type":"done"}\n'
            run = runs.start('chat1', 'q', engine())
            first = []
            async for line in runs.follow(run):  # a reader that leaves after the first token
                first.append(line)
                if '"token"' in line:
                    break
            self.assertIs(runs.active_for('chat1'), run)
            gate.set()
            await run.task  # the run still completes without any reader
            self.assertIsNone(runs.active_for('chat1'))
            later = [line async for line in runs.follow(run)]  # a later reader gets everything
            return first, later
        first, later = asyncio.run(go())
        self.assertEqual(kinds(first), ['run', 'token'])
        self.assertEqual(kinds(later), ['run', 'token', 'token', 'done'])
        self.assertTrue(json.loads(later[0])['done'])

    def test_cancel(self):
        async def go():
            runs = ChatRuns()

            async def engine():
                yield '{"type":"token","text":"a"}\n'
                await asyncio.sleep(60)
                yield '{"type":"done"}\n'
            run = runs.start('c', 'q', engine())
            await asyncio.sleep(0.05)
            self.assertTrue(runs.cancel(run.id))
            lines = [line async for line in runs.follow(run)]
            self.assertFalse(runs.cancel(run.id))
            return lines
        self.assertEqual(kinds(asyncio.run(go())), ['run', 'token', 'cancelled'])


class StudioChatRuns(AppCopyCase):
    def test_chat_stream_then_replay(self):
        cid = self.c.post('/api/chats', json={}).json()['id']
        r = self.c.post('/api/chat', json={'chat_id': cid, 'text': 'hello', 'mode': 'qwen', 'reasoning_effort': 'none'})
        lines = [json.loads(x) for x in r.text.splitlines() if x.strip()]
        self.assertEqual(lines[0]['type'], 'run')
        self.assertEqual(lines[-1]['type'], 'done')
        run_id = lines[0]['id']
        self.assertIsNone(self.c.get(f'/api/chats/{cid}/run').json()['run'])  # finished
        replay = [json.loads(x)['type'] for x in self.c.get(f'/api/chat/runs/{run_id}/events').text.splitlines() if x.strip()]
        self.assertEqual(replay[0], 'run')
        self.assertIn('done', replay)
        msgs = self.c.get(f'/api/chats/{cid}/messages').json()['messages']
        self.assertEqual([m['role'] for m in msgs], ['user', 'assistant'])
        self.assertEqual(self.c.get('/api/chat/runs/unknown/events').status_code, 404)
        self.assertEqual(self.c.delete('/api/chat/runs/unknown').status_code, 404)


class UnfinishedReplyTest(_ChatLoopTest):
    """途中で終わっても、質問・回答・始めた操作が会話に残る（§118）。"""

    def begin(self, text, script):
        self.install_infer(script)
        cid = self.c.post('/api/chats', json={}).json()['id']
        got = []
        reader = threading.Thread(target=lambda: got.append(self.c.post(
            '/api/chat', json={'chat_id': cid, 'text': text, 'mode': 'qwen',
                               'reasoning_effort': 'none'}).text))
        reader.start()
        self.addCleanup(reader.join, 10)
        return cid, reader, got

    def saved(self, cid):
        return [(m['role'], m['content']) for m in self.c.get(
            f'/api/chats/{cid}/messages').json()['messages']]

    def stop(self, cid):
        run = self.c.get(f'/api/chats/{cid}/run').json()['run']
        return self.c.delete('/api/chat/runs/' + run['id']).json()

    def held(self, name='list_workspace_files'):
        """ツールを1つ使い、次のツールの途中で止まる。"""
        agent = self.m.dev_jobs.chat_agent
        original, inside = agent.execute, threading.Event()
        gate = threading.Event()

        def execute(scope, tool, args, *rest):
            if tool == 'git_commit':
                inside.set()
                gate.wait(20)
                return {'ok': True}
            return {'id': 'a' * 32, 'status': 'queued'}
        agent.execute = execute
        self.addCleanup(setattr, agent, 'execute', original)
        self.addCleanup(gate.set)

        def script(n, _messages):
            done = {'done': True, 'done_reason': 'stop'}
            if n == 1:
                return [{'message': {'content': '直します。'}},
                        self.tool_frame('submit_candidate_patch', {}), done]
            return [self.tool_frame('git_commit', {}), done]
        return script, inside

    def test_stop_keeps_the_question_reply_and_operations(self):
        script, inside = self.held()
        cid, reader, got = self.begin('直して', script)
        self.assertTrue(inside.wait(20))
        reply = self.stop(cid)
        self.assertTrue(reply['cancelled'])
        reader.join(10)
        (role, asked), (_, answer) = self.saved(cid)
        self.assertEqual((role, asked), ('user', '直して'))
        self.assertTrue(answer.startswith('直します。\n\n' + STOPPED), answer)
        self.assertIn('ジョブID: ' + 'a' * 32, answer)
        self.assertIn('- git_commit: 途中で終わったため、結果は不明', answer)
        lines = [json.loads(x) for x in got[0].splitlines()]
        self.assertEqual([x['type'] for x in lines[-2:]],
                         ['kept', 'cancelled'])
        self.assertEqual(reply['kept'], {k: lines[-2][k] for k in (
            'user_id', 'assistant_id')})
        # 次の質問では、始めた操作をモデルが知っている。
        self.install_infer(lambda n, m: self.text_frames('はい。'))
        self.c.post('/api/chat', json={
            'chat_id': cid, 'text': '続けて', 'mode': 'qwen'})
        self.assertIn('a' * 32, str(self.calls[-1][0]))

    def test_stop_while_waiting_for_a_job_keeps_its_number(self):
        agent = self.m.dev_jobs.chat_agent
        original, waited = agent.execute, threading.Event()
        asked = []

        def execute(*args, **kwargs):
            asked.append(1)
            if len(asked) > 3:
                waited.set()  # 同じ読取の3回目から、変化を待っている
            return {'id': 'c' * 32, 'status': 'running'}
        agent.execute = execute
        self.addCleanup(setattr, agent, 'execute', original)
        cid, reader, got = self.begin('進み具合は？', lambda n, m: [
            self.tool_frame('get_development_job', {'id': 'c' * 32}),
            {'done': True, 'done_reason': 'stop'}])
        self.assertTrue(waited.wait(30))
        self.stop(cid)
        reader.join(10)
        answer = self.saved(cid)[-1][1]
        self.assertIn('ジョブID: ' + 'c' * 32, answer)
        self.assertNotIn('結果は不明', answer)

    def test_error_keeps_only_what_had_begun(self):
        def fail(n, _messages):
            raise RuntimeError('落ちた')
        cid, reader, got = self.begin('はい', fail)
        reader.join(20)
        self.assertIn('落ちた', got[0])
        self.assertNotIn('"kept"', got[0])
        self.assertEqual(self.saved(cid), [])
        agent = self.m.dev_jobs.chat_agent
        original = agent.execute
        agent.execute = lambda *a, **k: {'id': 'b' * 32, 'status': 'queued'}
        self.addCleanup(setattr, agent, 'execute', original)

        def later(n, messages):
            if messages[-1]['role'] != 'tool':
                return [self.tool_frame('submit_candidate_patch', {}),
                        {'done': True, 'done_reason': 'stop'}]
            raise RuntimeError('落ちた')
        cid, reader, got = self.begin('直して', later)
        reader.join(20)
        self.assertTrue(self.saved(cid), got)
        answer = self.saved(cid)[-1][1]
        self.assertTrue(answer.startswith(FAILED), answer)
        self.assertIn('b' * 32, answer)
        self.assertEqual(json.loads(got[0].splitlines()[-1])['type'], 'error')

    def test_a_record_is_not_added_twice(self):
        records = [{'name': 'git_push', 'status': 'ok'}]
        done = '送りました。' + footer(records)
        self.assertEqual(unfinished(done, records, None, FAILED),
                         '\n\n' + FAILED)


# 借りた準備だけを使う。元のクラスの試験を、ここでもう一度動かさない。
for _name in dir(_ChatLoopTest):
    if _name.startswith('test_'):
        setattr(UnfinishedReplyTest, _name, None)
del _ChatLoopTest


if __name__ == '__main__':
    unittest.main()
