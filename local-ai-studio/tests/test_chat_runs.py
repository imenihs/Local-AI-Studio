"""Web UI answers run in the background: a dropped connection neither cancels nor loses them."""
import asyncio
import json
import unittest

from studio07.chat_runs import ChatRuns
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


if __name__ == '__main__':
    unittest.main()
