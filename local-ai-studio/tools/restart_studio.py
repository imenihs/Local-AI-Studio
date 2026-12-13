# -*- coding: utf-8 -*-
"""MCP studio_restart 用の再起動ヘルパー（固定操作のみ）。

本体プロセスから切り離されて起動し、次を行う:
1. 旧本体の終了とポート8765の解放を待つ（猶予を過ぎたら旧PIDの
   プロセスツリーを止める）。
2. start-studio 相当（Windows: tools/start-studio.ps1、
   それ以外: uvicorn 直接起動）で本体を起動する。
3. http://127.0.0.1:8765/dev の疎通を確認し、結果を
   runtime/logs/mcp-restart.log へ日時付きで記録する。

任意コマンドは受け付けない。引数は本体ディレクトリと旧PIDのみ。
ゲートウェイとOllamaには触らない。
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

PORT = 8765
URL = f'http://127.0.0.1:{PORT}/dev'


def _log(studio, event, **kw):
    log_dir = studio.parent / 'runtime' / 'logs'
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        record = {'ts': datetime.now().astimezone().isoformat(timespec='seconds'),
                  'event': event, **kw}
        with (log_dir / 'mcp-restart.log').open('a', encoding='utf-8') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


def _port_listening():
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(('127.0.0.1', PORT)) == 0


def _pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == 'nt':
        result = subprocess.run(
            ['tasklist', '/FI', f'PID eq {pid}', '/NH'],
            capture_output=True, text=True)
        return str(pid) in result.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _kill_tree(pid):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'],
                       capture_output=True)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def wait_port_free(studio, old_pid, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _port_listening():
            return True
        time.sleep(0.5)
    # 旧本体が残っている場合だけツリーごと止める。
    if _pid_alive(old_pid):
        _log(studio, 'old_process_still_alive', old_pid=old_pid)
        _kill_tree(old_pid)
        deadline = time.time() + 15
        while time.time() < deadline:
            if not _port_listening():
                return True
            time.sleep(0.5)
    return not _port_listening()


def start_studio(studio):
    if os.name == 'nt':
        script = studio / 'tools' / 'start-studio.ps1'
        result = subprocess.run(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-File', str(script)],
            cwd=str(studio), capture_output=True, text=True, timeout=120)
        return result.returncode, (result.stdout + result.stderr)[-1000:]
    python = studio / '.venv' / 'bin' / 'python'
    executable = str(python) if python.is_file() else sys.executable
    process = subprocess.Popen(
        [executable, '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1',
         '--port', str(PORT), '--workers', '1'],
        cwd=str(studio), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True)
    return 0, f'uvicorn pid {process.pid}'


def wait_healthy(timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(URL, timeout=2) as response:
                if response.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1)
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--studio', required=True)
    parser.add_argument('--old-pid', type=int, required=True)
    args = parser.parse_args(argv)
    studio = Path(args.studio).resolve()
    if not (studio / 'app.py').is_file():
        _log(studio, 'restart_failed', reason='app.py not found')
        return 1
    if not wait_port_free(studio, args.old_pid):
        _log(studio, 'restart_failed', reason='port 8765 did not free')
        return 1
    try:
        code, detail = start_studio(studio)
    except Exception as exc:
        _log(studio, 'restart_failed', reason=str(exc)[:500])
        return 1
    healthy = wait_healthy()
    _log(studio, 'restart_completed' if healthy else 'restart_unhealthy',
         start_exit_code=code, detail=detail[-500:])
    return 0 if healthy else 1


if __name__ == '__main__':
    sys.exit(main())
