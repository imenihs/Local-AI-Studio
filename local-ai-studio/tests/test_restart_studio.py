"""tools/restart_studio.py の子プロセス出力復号が落ちないことのテスト。

Windowsのcp932ロケールでは、netstat/tasklist/PowerShellの出力に
復号できないバイトが混ざると text=True の既定（errors未指定）で
UnicodeDecodeErrorとなり、再起動処理自体が落ちる。4箇所すべてに
errors='replace' が渡り、encodingはロケール既定のまま（日本語Windows
出力のcp932を壊さない）であることを実挙動で固定する。
"""
import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest import mock

_PATH = Path(__file__).resolve().parent.parent / 'tools' / 'restart_studio.py'
_spec = importlib.util.spec_from_file_location('restart_studio', _PATH)
restart_studio = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(restart_studio)


def _fake_run(calls, stdout=''):
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')
    return run


class RestartStudioDecodeTest(unittest.TestCase):
    def _assert_replace(self, calls):
        self.assertEqual(len(calls), 1)
        kwargs = calls[0][1]
        self.assertTrue(kwargs.get('text'))
        self.assertEqual(kwargs.get('errors'), 'replace')
        self.assertNotIn('encoding', kwargs)

    def test_port_listening_any_uses_replace(self):
        calls = []
        with mock.patch.object(restart_studio, '_port_listening', return_value=False), \
                mock.patch.object(restart_studio.subprocess, 'run',
                                  _fake_run(calls, stdout='TCP 0.0.0.0:18766 LISTENING\ufffd')):
            self.assertTrue(restart_studio._port_listening_any(18766))
        self._assert_replace(calls)

    def test_pid_alive_uses_replace(self):
        calls = []
        with mock.patch.object(restart_studio.os, 'name', 'nt'), \
                mock.patch.object(restart_studio.subprocess, 'run',
                                  _fake_run(calls, stdout='python.exe 4242 \ufffd')):
            self.assertTrue(restart_studio._pid_alive(4242))
        self._assert_replace(calls)

    def test_start_studio_uses_replace(self):
        calls = []
        with mock.patch.object(restart_studio.os, 'name', 'nt'), \
                mock.patch.object(restart_studio.subprocess, 'run',
                                  _fake_run(calls, stdout='started \ufffd')):
            code, detail = restart_studio.start_studio(Path('studio'))
        self.assertEqual(code, 0)
        self.assertIn('started', detail)
        self._assert_replace(calls)

    def test_gateway_script_uses_replace(self):
        calls = []
        with mock.patch.object(restart_studio.subprocess, 'run',
                               _fake_run(calls, stdout='gateway \ufffd')):
            code, detail = restart_studio._run_gateway_script(Path('studio'))
        self.assertEqual(code, 0)
        self.assertIn('gateway', detail)
        self._assert_replace(calls)


if __name__ == '__main__':
    unittest.main()
