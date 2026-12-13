# -*- coding: utf-8 -*-
"""studio_status / studio_restart と起動完了表示のテスト。

再起動は spawn/exit を差し替えて検証し、実プロセスは落とさない。
Windows実機での通し（応答後に本体だけ入れ替わること、バルーン通知）は
docs/VERIFICATION.md 側で管理する。
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from studio.studio_control import StudioControl

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT.parent


class FakeJobs:
    def __init__(self, active=None, rows=None):
        self.active = active or {}
        self._rows = rows or []

    def list(self, limit=30):
        return self._rows[:limit]


class FakeWorkflows:
    def __init__(self, active=None):
        self.active = active or {}


def make_control(tmp, enabled=True, jobs=None, workflows=None):
    base = Path(tmp) / 'local-ai-studio'
    base.mkdir(parents=True)
    config = {'development': {'allow_mcp_restart': enabled}}
    spawned, exited = [], []
    control = StudioControl(
        base, config, jobs or FakeJobs(), workflows or FakeWorkflows(),
        spawn=lambda: spawned.append(True) or 1234,
        exit_process=lambda code: exited.append(code),
        delay_seconds=0)
    return control, spawned, exited


class StudioStatusTest(unittest.TestCase):
    def test_status_reports_usage_and_restart_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [{'id': 'j1', 'status': 'failed', 'stage': 'verification',
                     'error': 'boom', 'updated': 1700000000}]
            control, _, _ = make_control(tmp, jobs=FakeJobs(rows=rows))
            status = control.status()
            self.assertTrue(status['running'])
            self.assertTrue(status['restart_allowed'])
            self.assertEqual(status['active_jobs'], 0)
            self.assertEqual(status['recent_errors'][0]['error'], 'boom')
            self.assertIn('ゲートウェイ', status['restart_scope'])

    def test_status_blocked_reasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, _, _ = make_control(
                tmp, enabled=False,
                jobs=FakeJobs(active={'a': object()}))
            status = control.status()
            self.assertFalse(status['restart_allowed'])
            self.assertFalse(status['mcp_restart_enabled'])
            self.assertEqual(len(status['restart_blocked_reasons']), 2)


class StudioRestartTest(unittest.TestCase):
    def test_restart_refused_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, exited = make_control(tmp, enabled=False)
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control))
            self.assertEqual(spawned, [])
            self.assertEqual(exited, [])

    async def _request(self, control, **kw):
        result = control.request_restart(**kw)
        await asyncio.sleep(0.05)
        return result

    def test_restart_refused_while_active_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, _ = make_control(
                tmp, jobs=FakeJobs(active={'a': object()}))
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control))
            self.assertEqual(spawned, [])

    def test_force_requires_reason_and_records_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, exited = make_control(
                tmp, jobs=FakeJobs(active={'a': object()}))
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control, force=True))
            result = asyncio.run(self._request(
                control, force=True, reason='設定反映のため'))
            self.assertTrue(result['restart_scheduled'])
            self.assertEqual(result['interrupted_jobs'], ['a'])
            self.assertEqual(spawned, [True])
            self.assertEqual(exited, [0])
            log = (Path(tmp) / 'runtime' / 'logs' / 'mcp-restart.log')
            record = json.loads(log.read_text(encoding='utf-8').strip())
            self.assertEqual(record['reason'], '設定反映のため')

    def test_restart_schedules_after_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, exited = make_control(tmp)
            result = asyncio.run(self._request(control))
            self.assertIn('studio_status', result['verify'])
            self.assertEqual(spawned, [True])
            self.assertEqual(exited, [0])
            # 二重予約は拒否する。
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control))


class StartupMessageTest(unittest.TestCase):
    def test_start_scripts_report_completion(self):
        root_start = (PROJECT / 'start.bat').read_text(encoding='utf-8')
        self.assertIn('[OK] Local AI Studio started', root_start)
        self.assertIn('show_startup_result.ps1', root_start)
        local_start = (ROOT / 'start.bat').read_text(encoding='utf-8')
        self.assertIn('[OK] Local AI Studio started', local_start)
        gateway = (ROOT / 'tools' / 'start-mcp-gateway.ps1').read_text(
            encoding='utf-8')
        self.assertIn('[OK] Web and MCP gateway is listening', gateway)
        self.assertIn('Check the log', gateway)

    def test_hidden_launch_records_and_notifies(self):
        notify = (ROOT / 'tools' / 'show_startup_result.ps1').read_text(
            encoding='utf-8')
        self.assertIn('startup.log', notify)
        self.assertIn('ShowBalloonTip', notify)

    def test_reboot_shows_completion_in_console(self):
        reboot = (PROJECT / 'reboot.bat').read_text(encoding='utf-8')
        self.assertIn('start.bat" --foreground', reboot)


if __name__ == '__main__':
    unittest.main()
