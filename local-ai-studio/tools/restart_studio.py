# -*- coding: utf-8 -*-
"""MCP studio_restart 用の再起動ヘルパー（固定操作のみ）。

本体プロセスから切り離されて起動し、scope に応じて次を行う:
- app: 旧本体の終了とポート8765の解放を待ち（猶予を過ぎたら旧PIDの
  プロセスツリーを止める）、start-studio 相当（Windows:
  tools/start-studio.ps1、それ以外: uvicorn 直接起動）で本体を
  起動し、http://127.0.0.1:8765/dev の疎通を確認する。
- gateway: MCPゲートウェイを tools/start-mcp-gateway.ps1 -Stop →
  起動で入れ替え、ポートの listen を確認する（Windows以外は
  mcp_gateway.py のプロセスを特定して同じ引数で起動し直す）。
  ゲートウェイを止めるとMCP接続が切れるため、開始前に猶予を置いて
  応答がクライアントへ届くのを待つ。
- all: 本体を先に入れ替え、次にゲートウェイを入れ替える。
  片方が失敗してももう片方は試み、結果を分けて記録する。

結果は runtime/logs/mcp-restart.log へ日時付きで記録する。
任意コマンドは受け付けない。引数は本体ディレクトリ・旧PID・
scope・ゲートウェイポートのみ。Ollamaには触らない。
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


def _port_listening(port=PORT):
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(('127.0.0.1', port)) == 0


def _port_listening_any(port):
    """任意アドレスでの listen 確認。

    ゲートウェイは LAN アドレスに bind するため 127.0.0.1 への
    接続では確認できない。netstat / ss の出力で LISTEN を探す。
    """
    if _port_listening(port):
        return True
    commands = (['netstat', '-ano'] if os.name == 'nt'
                else ['ss', '-ltn'])
    try:
        result = subprocess.run(commands, capture_output=True, text=True,
                                errors='replace', timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    needle = f':{port}'
    for line in result.stdout.splitlines():
        if needle in line and ('LISTEN' in line.upper()):
            # ':18766' の後ろが数字なら別ポート（例 :187660 は無いが
            # :1876 の誤検出を避けるため境界を確認する）。
            idx = line.find(needle)
            after = line[idx + len(needle):idx + len(needle) + 1]
            if not after.isdigit():
                return True
    return False


def _pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == 'nt':
        result = subprocess.run(
            ['tasklist', '/FI', f'PID eq {pid}', '/NH'],
            capture_output=True, text=True, errors='replace')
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
            cwd=str(studio), capture_output=True, text=True,
            errors='replace', timeout=120)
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


def _run_gateway_script(studio, stop=False):
    script = studio / 'tools' / 'start-mcp-gateway.ps1'
    command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
               '-File', str(script)]
    if stop:
        command.append('-Stop')
    result = subprocess.run(command, cwd=str(studio), capture_output=True,
                            text=True, errors='replace', timeout=180)
    return result.returncode, (result.stdout + result.stderr)[-1000:]


def _find_gateway_process(studio):
    """POSIX用: mcp_gateway.py を実行中のプロセスと引数を特定する。

    起動引数にはキーファイルのパスが含まれるため、同じ引数で
    起動し直す以外に使い道はない。対象はこの studio 配下の
    mcp_gateway.py を実行しているものだけに限定する。
    """
    script = str(studio / 'mcp_gateway.py')
    proc = Path('/proc')
    if not proc.is_dir():
        return None, None
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            argv = [part.decode('utf-8', 'replace')
                    for part in (entry / 'cmdline').read_bytes().split(b'\0')
                    if part]
        except OSError:
            continue
        if script in argv:
            return int(entry.name), argv
    return None, None


def restart_gateway(studio, port, wait_timeout=60):
    """ゲートウェイを止めて起動し直し、listen を確認する。

    戻り値は (成功, 詳細)。外部アクセス未設定でスクリプトが
    起動しない場合は、listen していない事実をもって失敗として
    記録する（起動したふりをしない）。
    """
    was_listening = _port_listening_any(port)
    if os.name == 'nt':
        code, detail = _run_gateway_script(studio, stop=True)
        if code != 0:
            return False, f'gateway stop failed ({code}): {detail[-500:]}'
        code, detail = _run_gateway_script(studio)
        if code != 0:
            return False, f'gateway start failed ({code}): {detail[-500:]}'
    else:
        pid, argv = _find_gateway_process(studio)
        if pid is None:
            if was_listening:
                return False, ('gateway process not found '
                               'although the port is listening')
            return False, 'gateway process not found (not running?)'
        _kill_tree(pid)
        deadline = time.time() + 15
        while time.time() < deadline and _port_listening_any(port):
            time.sleep(0.5)
        if _port_listening_any(port):
            return False, 'gateway port did not free'
        process = subprocess.Popen(
            argv, cwd=str(studio), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True)
        detail = f'gateway pid {process.pid}'
    deadline = time.time() + wait_timeout
    while time.time() < deadline:
        if _port_listening_any(port):
            return True, detail[-500:]
        time.sleep(0.5)
    return False, ('gateway did not listen on port '
                   f'{port}: {detail[-500:]}')


def restart_app(studio, old_pid):
    if not wait_port_free(studio, old_pid):
        _log(studio, 'restart_failed', scope='app',
             reason='port 8765 did not free')
        return False
    try:
        code, detail = start_studio(studio)
    except Exception as exc:
        _log(studio, 'restart_failed', scope='app',
             reason=str(exc)[:500])
        return False
    healthy = wait_healthy()
    _log(studio, 'restart_completed' if healthy else 'restart_unhealthy',
         scope='app', start_exit_code=code, detail=detail[-500:])
    return healthy


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--studio', required=True)
    parser.add_argument('--old-pid', type=int, required=True)
    parser.add_argument('--scope', choices=('app', 'gateway', 'all'),
                        default='app')
    parser.add_argument('--gateway-port', type=int, default=18766)
    parser.add_argument('--delay', type=float, default=2.0,
                        help='gateway を止める前の猶予秒数')
    args = parser.parse_args(argv)
    studio = Path(args.studio).resolve()
    if not (studio / 'app.py').is_file():
        _log(studio, 'restart_failed', scope=args.scope,
             reason='app.py not found')
        return 1
    ok = True
    if args.scope in ('app', 'all'):
        ok = restart_app(studio, args.old_pid) and ok
    if args.scope in ('gateway', 'all'):
        # 応答がゲートウェイを通ってクライアントへ届く前に
        # 接続を切らないための猶予。
        if args.delay > 0:
            time.sleep(args.delay)
        try:
            gateway_ok, detail = restart_gateway(studio, args.gateway_port)
        except Exception as exc:
            gateway_ok, detail = False, str(exc)[:500]
        _log(studio,
             'gateway_restart_completed' if gateway_ok
             else 'gateway_restart_failed',
             scope=args.scope, gateway_port=args.gateway_port,
             detail=detail)
        ok = gateway_ok and ok
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
