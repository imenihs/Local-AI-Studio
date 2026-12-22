# -*- coding: utf-8 -*-
"""実行枠（§73）: 戻らない処理が1つあっても、他の要求が止まらないこと。"""
import asyncio
import contextvars
import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

import mcp_gateway
from studio import tool_lanes
from studio.tool_lanes import LaneBusy, NoResponse, ToolLanes, spawn


class Log:
    def __init__(self):
        self.lines = []

    def note(self, text):
        self.lines.append(text)


class ToolLanesTest(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.log = Log()
        self.lanes = ToolLanes({'control': 1, 'work': 2}, watchdog=self.log)

    def test_result_error_and_context_are_passed_through(self):
        who = contextvars.ContextVar('who', default=None)

        async def main():
            who.set('caller')
            self.assertEqual(await self.lanes.run(
                'work', 'x', lambda a, b=0: (who.get(), a + b), 1, b=2),
                ('caller', 3))
            with self.assertRaises(KeyError):
                await self.lanes.run('work', 'x', lambda: {}['missing'])
        asyncio.run(main())
        self.assertEqual(self.lanes.snapshot()['work']['running'], 0)

    def test_no_response_is_reported_and_late_finish_is_recorded(self):
        async def main():
            with self.assertRaises(NoResponse) as raised:
                await self.lanes.run('work', 'stuck', self.release.wait,
                                     limit=0.1)
            self.assertIn('続いている可能性', str(raised.exception))
            shown = self.lanes.snapshot()['work']
            self.assertEqual(shown['running'], 1)
            self.assertEqual(shown['no_response'][0]['name'], 'stuck')
            self.release.set()
            for _ in range(100):
                if not self.lanes.snapshot()['work']['running']:
                    break
                await asyncio.sleep(0.02)
        asyncio.run(main())
        self.assertEqual(self.lanes.snapshot()['work']['running'], 0)
        self.assertIn('[no-response]', self.log.lines[0])
        self.assertIn('[late] stuck', self.log.lines[1])

    def test_stuck_lane_refuses_with_reason_and_other_lane_works(self):
        async def main():
            for _ in range(2):
                with self.assertRaises(NoResponse):
                    await self.lanes.run('work', 'stuck', self.release.wait,
                                         limit=0.05)
            ran = []
            started = time.monotonic()
            with self.assertRaises(LaneBusy) as raised:
                await self.lanes.run('work', 'next', ran.append, 1, limit=5)
            self.assertLess(time.monotonic() - started, 1)
            self.assertIn('stuck', str(raised.exception))
            self.assertEqual(ran, [])
            self.assertEqual(await self.lanes.run(
                'control', 'health', lambda: 'ok'), 'ok')
        asyncio.run(main())

    def test_full_but_moving_lane_waits_instead_of_refusing(self):
        async def main():
            return await asyncio.gather(*(self.lanes.run(
                'control', 'quick', lambda n=n: time.sleep(0.05) or n)
                for n in range(6)))
        self.assertEqual(asyncio.run(main()), list(range(6)))

    def test_spawn_registers_before_the_task_can_finish(self):
        async def main():
            active, seen = {}, []

            async def job():
                seen.append(dict(active))

            def submit():
                def register(task):
                    active['j'] = True
                    task.add_done_callback(lambda _: active.pop('j'))
                return spawn(job, register)
            await (await self.lanes.run('work', 'submit', submit))
            await asyncio.sleep(0)
            return active, seen
        self.assertEqual(asyncio.run(main()), ({}, [{'j': True}]))
        with self.assertRaises(RuntimeError):
            spawn(lambda: self.fail('ループが無いのに作った'))


class RestReasonTest(unittest.TestCase):
    def test_lane_reasons_are_not_reported_as_bad_input(self):
        app = FastAPI()
        tool_lanes.install(app)
        errors = {'busy': LaneBusy('満杯'), 'late': NoResponse('戻らない'),
                  'input': ValueError('入力の誤り')}

        @app.get('/{kind}')
        def fail(kind: str):
            try:
                raise errors[kind]
            except Exception as e:
                raise tool_lanes.refusal(e)
        with TestClient(app) as client:
            got = {kind: client.get('/' + kind) for kind in errors}
        self.assertEqual({k: r.status_code for k, r in got.items()},
                         {'busy': 503, 'late': 504, 'input': 400})
        self.assertEqual(got['late'].json(),
                         {'detail': '戻らない', 'code': 'NO_RESPONSE'})


class Served:
    """実際のHTTPサーバとして起動する（同時要求を本番と同じ形で送る）。"""

    def __init__(self, case, app):
        self.server = uvicorn.Server(uvicorn.Config(
            app, host='127.0.0.1', port=0, log_level='error'))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        case.addCleanup(self.thread.join, 10)
        case.addCleanup(setattr, self.server, 'should_exit', True)
        for _ in range(400):
            if self.server.started:
                break
            time.sleep(0.05)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = 'http://127.0.0.1:%d' % self.port


class ToTestServer(httpx.AsyncHTTPTransport):
    """宛先のポートを、必ず試験用のサーバへ書き換える。"""

    def __init__(self, port):
        super().__init__()
        self.port = port

    async def handle_async_request(self, request):
        request.url = request.url.copy_with(port=self.port)
        return await super().handle_async_request(request)


class StuckToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name) / 'studio'
        base.mkdir()
        source = Path(__file__).parents[1]
        for name in ('app.py', 'config.json'):
            shutil.copy(source / name, base / name)
        (base / 'sample.py').write_text('VALUE = 1\n', encoding='utf-8')
        spec = importlib.util.spec_from_file_location(
            'lanes_' + str(time.time_ns()), base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(self.m)
        self.dev = self.m.CONFIG['development']
        self.dev.update(enabled=True, allow_source_read=True,
                        workspaces={'self': str(base)}, max_queued_jobs=4)
        self.jobs = self.m.dev_jobs
        self.studio = Served(self, self.m.app)
        self.http = httpx.Client(
            base_url=self.studio.url, timeout=20, trust_env=False,
            headers={'Authorization': 'Bearer ' + self.m.API_KEY})
        self.addCleanup(self.http.close)
        # 固まる処理は、試験の終わりに必ず放す。
        self.release = threading.Event()
        self.entered = threading.Semaphore(0)
        self.pool = ThreadPoolExecutor(24)
        self.addCleanup(self.pool.shutdown)
        self.addCleanup(self.release.set)

    def rpc(self, client, path, name, args=None):
        r = client.post(path, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': args or {}}})
        result = r.json()['result']
        return result['isError'], json.loads(result['content'][0]['text'])

    def mcp(self, name, args=None):
        return self.rpc(self.http, '/mcp', name, args)

    def hang(self, count):
        def stuck(*_args, **_kwargs):
            self.entered.release()
            self.release.wait(60)
            return {'hits': []}
        self.jobs.search_workspace = stuck
        for _ in range(count):
            self.pool.submit(self.mcp, 'search_workspace_text',
                             {'terms': ['x']})
        for _ in range(count):
            self.assertTrue(self.entered.acquire(timeout=10))

    def timed(self, call, *args, **kwargs):
        started = time.monotonic()
        result = call(*args, **kwargs)
        self.assertLess(time.monotonic() - started, 5, args)
        return result

    def gate_job(self):
        """実行を始めずに待つジョブを1件入れる（取消の対象）。"""
        started = threading.Event()

        async def wait_forever(id, root, request):
            started.set()
            await asyncio.sleep(60)
        self.jobs.run_timed = wait_forever
        error, job = self.mcp('submit_development_job', {
            'goal': 'x', 'files': ['sample.py'], 'local_review': False})
        self.assertFalse(error, job)
        self.assertTrue(started.wait(5))
        return job['id']

    def test_one_stuck_tool_does_not_stop_the_others(self):
        job = self.gate_job()
        self.hang(1)
        self.check_control(job)
        # 別の作業ツールも使える。
        error, body = self.timed(self.mcp, 'read_workspace_source',
                                 {'file': 'sample.py'})
        self.assertFalse(error, body)

    def test_control_survives_a_full_work_lane(self):
        job = self.gate_job()
        with patch.dict(tool_lanes.LANES.limits, work=3):
            self.hang(3)
            health = self.check_control(job)
            self.assertEqual(health['tool_lanes']['work']['running'], 3)

    def check_control(self, job):
        r = self.timed(self.http.get, '/api/v1/dev/health')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(self.timed(self.mcp, 'get_development_health')[0])
        self.assertFalse(self.timed(self.mcp, 'studio_status')[0])
        r = self.timed(self.http.get, '/api/v1/dev/jobs/' + job)
        self.assertEqual(r.json()['status'], 'queued')
        self.through_gateway()
        error, body = self.timed(self.mcp, 'cancel_development_job',
                                 {'id': job})
        self.assertFalse(error, body)
        self.assertEqual(body['status'], 'cancelled')
        for _ in range(100):
            if job not in self.jobs.active:
                break
            time.sleep(0.02)
        self.assertNotIn(job, self.jobs.active)
        return self.http.get('/api/v1/dev/health').json()

    def through_gateway(self):
        """外部からの経路と同じ、中継を通した状態確認。"""
        gateway = mcp_gateway.create_gateway(
            b'mcp-key', self.m.API_KEY, '127.0.0.1', b'web-key', 'web-main')
        relay = Served(self, gateway)
        # 中継の上流は 8765 固定。稼働中の Studio へ届かないよう差し替える。
        gateway.state.upstream = httpx.AsyncClient(
            transport=ToTestServer(self.studio.port), timeout=20)
        with httpx.Client(base_url=relay.url, timeout=20, trust_env=False,
                          headers={'Authorization': 'Bearer mcp-key'}
                          ) as client:
            error, body = self.timed(
                self.rpc, client, mcp_gateway.PREFIX + '/mcp',
                'get_development_health')
        self.assertFalse(error, body)

    def test_concurrent_submissions_keep_the_limit_and_the_key(self):
        async def wait_forever(id, root, request):
            await asyncio.sleep(60)
        self.jobs.run_timed = wait_forever
        request = {'goal': 'x', 'files': ['sample.py'],
                   'local_review': False}
        same = list(self.pool.map(lambda _: self.mcp(
            'submit_development_job',
            {**request, 'client_request_id': 'k1'}), range(8)))
        self.assertEqual({body.get('id') for _, body in same},
                         {same[0][1]['id']})
        others = list(self.pool.map(lambda n: self.mcp(
            'submit_development_job',
            {**request, 'client_request_id': 'other-%d' % n}), range(8)))
        accepted = [body for error, body in others if not error]
        self.assertEqual(len(accepted), 3)
        self.assertEqual(len(self.jobs.active), 4)
        for error, body in others:
            if error:
                self.assertIn('queue full', body['error'])

    def test_stuck_tool_is_answered_with_a_reason(self):
        with patch('studio.integration.mcp_limit', lambda name: 0.2):
            self.jobs.search_workspace = \
                lambda *_a, **_k: self.release.wait(60)
            error, body = self.timed(self.mcp, 'search_workspace_text',
                                     {'terms': ['x']})
        self.assertTrue(error)
        self.assertIn('戻りませんでした', body['error'])


if __name__ == '__main__':
    unittest.main()
