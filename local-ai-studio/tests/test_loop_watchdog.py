"""イベントループ停止の監視（studio/loop_watchdog.py）の試験。

MCP無応答の原因調査用に、ループが止まったら全スレッドのスタックと実行中の
ツール名を記録し、復帰したら停止秒数を記録することを確かめる。
"""
import asyncio
import importlib.util
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from studio.loop_watchdog import LoopWatchdog


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _read_logs(log_dir):
    return ''.join(p.read_text(encoding='utf-8')
                   for p in sorted(Path(log_dir).glob('loop-stall-*.log')))


class LoopWatchdogCheckTest(unittest.TestCase):
    """時計を差し替えて、停止の開始・再記録・上限・復帰の判定を確かめる。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = FakeClock()
        self.dog = LoopWatchdog(self.tmp.name, threshold=5, repeat=60,
                                max_dumps=2, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_stall_writes_nothing(self):
        self.clock.now += 4.9
        self.assertFalse(self.dog.check())
        self.assertEqual(_read_logs(self.tmp.name), '')

    def test_stall_dump_lists_in_flight_call_and_threads(self):
        token = self.dog.begin('mcp', 'get_development_job')
        self.clock.now += 6
        self.assertTrue(self.dog.check())
        log = _read_logs(self.tmp.name)
        self.assertIn('[stall] event loop has not run for 6.0s', log)
        self.assertIn('mcp get_development_job running 6.0s', log)
        self.assertIn('--- thread', log)
        # このテスト自身のスタック（呼出し元の関数名）が記録される
        self.assertIn('test_stall_dump_lists_in_flight_call_and_threads', log)
        self.dog.end(token)

    def test_repeat_interval_cap_and_recovery(self):
        self.clock.now += 6
        self.dog.check()
        self.clock.now += 30          # 再記録間隔未満
        self.dog.check()
        self.assertEqual(_read_logs(self.tmp.name).count('[stall]'), 1)
        self.clock.now += 31          # 間隔を超えた
        self.dog.check()
        self.clock.now += 120         # 上限 2 回に達している
        self.dog.check()
        self.assertEqual(_read_logs(self.tmp.name).count('[stall]'), 2)
        self.dog._beat = self.clock.now  # ループが動き出した
        self.assertFalse(self.dog.check())
        log = _read_logs(self.tmp.name)
        self.assertIn('[recovered] event loop resumed after 187.0s (dumps=2)', log)

    def test_slow_call_is_logged_fast_call_is_not(self):
        fast = self.dog.begin('mcp', 'ping_like')
        self.clock.now += 1
        self.dog.end(fast)
        slow = self.dog.begin('mcp', 'search_workspace_text')
        self.clock.now += 7.5
        self.dog.end(slow, 'error')
        log = _read_logs(self.tmp.name)
        self.assertNotIn('ping_like', log)
        self.assertIn('[slow] mcp search_workspace_text 7.5s outcome=error', log)
        self.assertEqual(self.dog.in_flight(), [])

    def test_without_log_dir_nothing_is_written(self):
        dog = LoopWatchdog(None, threshold=5, clock=self.clock)
        self.clock.now += 10
        self.assertTrue(dog.check())  # 判定はするが書き先が無い


class LoopWatchdogRealLoopTest(unittest.TestCase):
    """実際にループを止めて、止めた行がループのスレッドのスタックに出ることを確かめる。"""

    def test_blocking_call_on_loop_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            dog = LoopWatchdog(tmp, threshold=0.4, heartbeat=0.05, repeat=60)

            def blocking_section_for_test():
                time.sleep(1.0)  # ループ上の同期処理（無応答の再現）

            async def main():
                dog.start()
                await asyncio.sleep(0.2)
                token = dog.begin('mcp', 'blocking_tool')
                blocking_section_for_test()
                dog.end(token)
                await asyncio.sleep(0.3)  # 復帰を監視役に見せる
                await dog.stop()

            asyncio.run(main())
            log = _read_logs(tmp)
            self.assertIn('[stall]', log)
            self.assertIn('mcp blocking_tool running', log)
            loop_part = log.split('(event loop)', 1)[1].split('--- thread', 1)[0]
            self.assertIn('blocking_section_for_test', loop_part)
            self.assertIn('[recovered]', log)
            self.assertIn('[slow] mcp blocking_tool', log)


class McpToolCallTrackingTest(unittest.TestCase):
    """MCP の tools/call が実行中として登録され、終了で外れることを確かめる。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name) / 'local-ai-studio'
        base.mkdir()
        src = Path(__file__).parents[1]
        for f in ('app.py', 'config.json'):
            shutil.copy2(src / f, base / f)
        spec = importlib.util.spec_from_file_location(
            'watchdog_test_' + str(time.time_ns()), base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        spec.loader.exec_module(self.m)
        self.c = TestClient(self.m.app)
        self.c.__enter__()
        self.c.headers.update({'Authorization': 'Bearer ' + self.m.API_KEY})

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_tool_call_registered_during_execution(self):
        dog = self.m.S.loop_watchdog
        seen = []
        original = dog.begin

        def spy(kind, name):
            token = original(kind, name)
            seen.append([n for _, n, _ in dog.in_flight()])
            return token

        dog.begin = spy
        try:
            r = self.c.post('/mcp', json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {'name': 'get_development_health', 'arguments': {}}})
        finally:
            del dog.begin
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen, [['get_development_health']])
        self.assertEqual(dog.in_flight(), [])
        # 記録先は BASE の親の runtime/logs（本番と同じ配置）
        self.assertEqual(dog.log_dir.resolve(),
                         (Path(self.tmp.name) / 'runtime' / 'logs').resolve())

    def test_unknown_tool_error_also_unregisters(self):
        dog = self.m.S.loop_watchdog
        r = self.c.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': 'no_such_tool', 'arguments': {}}})
        self.assertTrue(r.json()['result']['isError'])
        self.assertEqual(dog.in_flight(), [])


if __name__ == '__main__':
    unittest.main()
