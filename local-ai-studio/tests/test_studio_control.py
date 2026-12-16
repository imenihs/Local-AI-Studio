# -*- coding: utf-8 -*-
"""studio_status / studio_restart と起動完了表示のテスト。

再起動は spawn/exit を差し替えて検証し、実プロセスは落とさない。
Windows実機での通し（応答後に本体だけ入れ替わること、バルーン通知）は
docs/VERIFICATION.md 側で管理する。
"""
import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
        spawn=lambda scope='app': spawned.append(scope) or 1234,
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

    def test_status_masks_recent_errors_and_lists_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [{'id': 'j1', 'status': 'failed', 'stage': 'verification',
                     'error': 'boom token=abc123secret', 'updated': 1700000000}]
            control, _, _ = make_control(tmp, jobs=FakeJobs(rows=rows))
            log_dir = Path(tmp) / 'runtime' / 'logs'
            log_dir.mkdir(parents=True)
            (log_dir / 'studio-2026-12-16.log').write_text(
                'hello', encoding='utf-8')
            status = control.status()
            self.assertNotIn('abc123secret',
                             status['recent_errors'][0]['error'])
            self.assertIsNone(status['recent_errors_unavailable'])
            self.assertEqual(status['logs']['dir'], 'runtime/logs')
            entry = status['logs']['files'][0]
            self.assertEqual(entry['name'], 'studio-2026-12-16.log')
            self.assertEqual(entry['size_bytes'], 5)
            self.assertNotIn(str(tmp), json.dumps(status['logs']))

    def test_status_recent_errors_unavailable_is_visible(self):
        class BrokenJobs(FakeJobs):
            def list(self, limit=30):
                raise RuntimeError('db gone password=hunter2secret')
        with tempfile.TemporaryDirectory() as tmp:
            control, _, _ = make_control(tmp, jobs=BrokenJobs())
            status = control.status()
            self.assertEqual(status['recent_errors'], [])
            self.assertIn('db gone', status['recent_errors_unavailable'])
            self.assertNotIn('hunter2secret',
                             status['recent_errors_unavailable'])

    def test_audit_masks_reason_and_rotates(self):
        from studio import studio_control
        with tempfile.TemporaryDirectory() as tmp:
            control, _, _ = make_control(tmp)
            log_dir = Path(tmp) / 'runtime' / 'logs'
            log_dir.mkdir(parents=True)
            path = log_dir / 'mcp-restart.log'
            path.write_text('x' * 100, encoding='utf-8')
            with mock.patch.object(studio_control, 'AUDIT_MAX_BYTES', 10):
                control._audit({'event': 'restart_requested',
                                'reason': 'token=abc123secret のため'})
            self.assertEqual(
                (log_dir / 'mcp-restart.log.1').read_text(encoding='utf-8'),
                'x' * 100)
            record = json.loads(path.read_text(encoding='utf-8').strip())
            self.assertNotIn('abc123secret', record['reason'])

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
            self.assertEqual(spawned, ['app'])
            self.assertEqual(exited, [0])
            log = (Path(tmp) / 'runtime' / 'logs' / 'mcp-restart.log')
            record = json.loads(log.read_text(encoding='utf-8').strip())
            self.assertEqual(record['reason'], '設定反映のため')

    def test_restart_schedules_after_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, exited = make_control(tmp)
            result = asyncio.run(self._request(control))
            self.assertIn('studio_status', result['verify'])
            self.assertEqual(spawned, ['app'])
            self.assertEqual(exited, [0])
            # 二重予約は拒否する。
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control))

    def test_invalid_scope_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, exited = make_control(tmp)
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control, scope='ollama'))
            self.assertEqual(spawned, [])
            self.assertEqual(exited, [])

    def test_gateway_scope_keeps_app_and_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 実行中ジョブがあっても gateway のみなら中断しない。
            control, spawned, exited = make_control(
                tmp, jobs=FakeJobs(active={'a': object()}))
            result = asyncio.run(self._request(control, scope='gateway'))
            self.assertEqual(result['scope'], 'gateway')
            self.assertTrue(result['connection_will_drop'])
            self.assertEqual(result['interrupted_jobs'], [])
            self.assertIn('再接続', result['verify'])
            self.assertEqual(spawned, ['gateway'])
            # 本体は終了しない。
            self.assertEqual(exited, [])
            # 予約フラグが戻り、次回も受け付ける。
            result = asyncio.run(self._request(control, scope='gateway'))
            self.assertTrue(result['restart_scheduled'])
            self.assertEqual(spawned, ['gateway', 'gateway'])
            log = (Path(tmp) / 'runtime' / 'logs' / 'mcp-restart.log')
            records = [json.loads(line) for line in
                       log.read_text(encoding='utf-8').splitlines()]
            self.assertEqual([r['scope'] for r in records],
                             ['gateway', 'gateway'])

    def test_gateway_scope_still_gated_by_local_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, _ = make_control(tmp, enabled=False)
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control, scope='gateway'))
            self.assertEqual(spawned, [])

    def test_all_scope_exits_app_and_drops_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, exited = make_control(tmp)
            result = asyncio.run(self._request(control, scope='all'))
            self.assertEqual(result['scope'], 'all')
            self.assertTrue(result['connection_will_drop'])
            self.assertEqual(spawned, ['all'])
            self.assertEqual(exited, [0])

    def test_all_scope_refused_while_active_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            control, spawned, _ = make_control(
                tmp, jobs=FakeJobs(active={'a': object()}))
            with self.assertRaises(ValueError):
                asyncio.run(self._request(control, scope='all'))
            self.assertEqual(spawned, [])


def load_restart_helper():
    spec = importlib.util.spec_from_file_location(
        'restart_studio', ROOT / 'tools' / 'restart_studio.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RestartHelperScopeTest(unittest.TestCase):
    def run_helper(self, scope, app_ok=True, gateway_ok=True):
        helper = load_restart_helper()
        with tempfile.TemporaryDirectory() as tmp:
            studio = Path(tmp) / 'local-ai-studio'
            studio.mkdir()
            (studio / 'app.py').write_text('# app\n', encoding='utf-8')
            with mock.patch.object(helper, 'restart_app',
                                   return_value=app_ok) as app, \
                    mock.patch.object(
                        helper, 'restart_gateway',
                        return_value=(gateway_ok, 'detail')) as gateway:
                code = helper.main(['--studio', str(studio),
                                    '--old-pid', '1234',
                                    '--scope', scope,
                                    '--gateway-port', '18766',
                                    '--delay', '0'])
            log = (Path(tmp) / 'runtime' / 'logs' / 'mcp-restart.log')
            records = ([json.loads(line) for line in
                        log.read_text(encoding='utf-8').splitlines()]
                       if log.is_file() else [])
            return code, app, gateway, records

    def test_gateway_scope_only_restarts_gateway(self):
        code, app, gateway, records = self.run_helper('gateway')
        self.assertEqual(code, 0)
        app.assert_not_called()
        gateway.assert_called_once()
        self.assertEqual(records[-1]['event'], 'gateway_restart_completed')
        self.assertEqual(records[-1]['scope'], 'gateway')

    def test_all_scope_restarts_both_even_if_app_fails(self):
        code, app, gateway, records = self.run_helper('all', app_ok=False)
        self.assertEqual(code, 1)
        app.assert_called_once()
        gateway.assert_called_once()
        self.assertEqual(records[-1]['event'], 'gateway_restart_completed')

    def test_gateway_failure_is_reported(self):
        code, _app, _gateway, records = self.run_helper(
            'gateway', gateway_ok=False)
        self.assertEqual(code, 1)
        self.assertEqual(records[-1]['event'], 'gateway_restart_failed')


class StartupMessageTest(unittest.TestCase):
    def test_start_scripts_report_completion(self):
        local_start = (ROOT / 'start.bat').read_text(encoding='utf-8')
        self.assertIn('[OK] Local AI Studio started', local_start)
        gateway = (ROOT / 'tools' / 'start-mcp-gateway.ps1').read_text(
            encoding='utf-8')
        self.assertIn('[OK] Web and MCP gateway is listening', gateway)
        self.assertIn('Check the log', gateway)

    @unittest.skipUnless(
        (PROJECT / 'start.bat').is_file(),
        'プロジェクトルートのstart.batが無い候補環境では検証対象外')
    def test_root_start_script_reports_completion(self):
        root_start = (PROJECT / 'start.bat').read_text(encoding='utf-8')
        self.assertIn('[OK] Local AI Studio started', root_start)
        self.assertIn('show_startup_result.ps1', root_start)

    def test_hidden_launch_records_and_notifies(self):
        notify = (ROOT / 'tools' / 'show_startup_result.ps1').read_text(
            encoding='utf-8')
        self.assertIn('startup.log', notify)
        self.assertIn('ShowBalloonTip', notify)

    @unittest.skipUnless(
        (PROJECT / 'reboot.bat').is_file(),
        'プロジェクトルートのreboot.batが無い候補環境では検証対象外')
    def test_reboot_shows_completion_in_console(self):
        reboot = (PROJECT / 'reboot.bat').read_text(encoding='utf-8')
        self.assertIn('start.bat" --foreground', reboot)


if __name__ == '__main__':
    unittest.main()
