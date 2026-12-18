"""クライアントエージェントの常駐化（Windows タスク / Linux systemd user）。

対象PC側専用。標準ライブラリのみ、管理者権限は要求しない。
- Windows: ログオン時起動の固定名タスクを schtasks の XML で登録する。
  失敗時再起動・二重起動抑止（IgnoreNew）・実行時間無制限・最小権限
  （LeastPrivilege）を XML で明示する。任意コマンドは受け付けず、
  起動するのは固定の `run --config <設定>` だけ。
- Linux: systemd user ユニット（固定名、Restart=on-failure）。
- どちらも既存登録が別内容なら黙って上書きせず明示エラーにする
  （--force 指定時のみ置換）。schtasks / systemctl の失敗は成功扱いに
  しない。
- 二重起動防止は常駐プロセス側でも行う（Windows 名前付き mutex /
  POSIX flock）。ログは日時付き・日次ファイル・保持期間で掃除する。

runner / mutex API は差し替え可能にして Linux 上で検証できる。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape as _xml_escape

try:
    from .resident_runtime import (  # noqa: F401 互換再輸出
        DEFAULT_LOG_MAX_BYTES, DEFAULT_LOG_RETENTION_DAYS, TASK_NAME,
        UNIT_NAME, AgentLog, AlreadyRunningError, ResidentError,
        SingleInstanceLock, _LOG_NAME_RE, _LogWriter, _Win32MutexApi,
        pid_alive, pid_file_path, read_pid_file, remove_pid_file,
        write_pid_file)
except ImportError:
    from resident_runtime import (  # noqa: F401
        DEFAULT_LOG_MAX_BYTES, DEFAULT_LOG_RETENTION_DAYS, TASK_NAME,
        UNIT_NAME, AgentLog, AlreadyRunningError, ResidentError,
        SingleInstanceLock, _LOG_NAME_RE, _LogWriter, _Win32MutexApi,
        pid_alive, pid_file_path, read_pid_file, remove_pid_file,
        write_pid_file)

# ------------------------------------------------------- 起動コマンド構築
def _validate_path_text(label, value):
    text = str(value)
    if not text or any(c in text for c in ('"', '\n', '\r', '\0')):
        raise ResidentError('%s contains characters that cannot be used '
                            'in a resident registration: %r' % (label, text))
    return text


def _quote_arg(text):
    # Windows コマンドラインの引用（空白を含む場合のみ引用符で囲む）。
    return '"%s"' % text if any(c in text for c in ' \t') else text


def resident_argv(python_exe, entry_path, config_path):
    """常駐が起動する固定 argv。任意コマンドは受け付けない。"""
    return [_validate_path_text('python', python_exe),
            _validate_path_text('entry', entry_path),
            'run', '--config',
            _validate_path_text('config', config_path)]


def choose_python_exe(executable=None, platform_name=None):
    """Windows ではコンソール窓を出さない pythonw.exe を優先する。"""
    exe = Path(executable or sys.executable)
    if (platform_name or os.name) == 'nt' \
            and exe.name.lower() == 'python.exe':
        pythonw = exe.with_name('pythonw.exe')
        if pythonw.is_file():
            return str(pythonw)
    return str(exe)


def build_windows_task_xml(python_exe, entry_path, config_path,
                           working_dir):
    """タスクスケジューラ XML（ログオン起動・失敗時再起動・最小権限）。"""
    argv = resident_argv(python_exe, entry_path, config_path)
    command = _xml_escape(argv[0])
    arguments = _xml_escape(' '.join(_quote_arg(a) for a in argv[1:]))
    workdir = _xml_escape(_validate_path_text('working_dir', working_dir))
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" '
        'xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <RegistrationInfo><Description>Local AI Studio client agent '
        '(outbound HTTPS polling, fixed operations only)</Description>'
        '</RegistrationInfo>\n'
        '  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger>'
        '</Triggers>\n'
        '  <Principals><Principal id="Author">'
        '<LogonType>InteractiveToken</LogonType>'
        '<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n'
        '  <Settings>\n'
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n'
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n'
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n'
        '    <StartWhenAvailable>true</StartWhenAvailable>\n'
        '    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n'
        '    <RestartOnFailure><Interval>PT1M</Interval><Count>3</Count>'
        '</RestartOnFailure>\n'
        '    <Enabled>true</Enabled>\n'
        '  </Settings>\n'
        '  <Actions Context="Author"><Exec>'
        '<Command>%s</Command><Arguments>%s</Arguments>'
        '<WorkingDirectory>%s</WorkingDirectory>'
        '</Exec></Actions>\n'
        '</Task>\n' % (command, arguments, workdir))


def parse_windows_task_command(xml_text):
    """既存タスク XML から (Command, Arguments) を取り出す。失敗時 None。"""
    try:
        root = ElementTree.fromstring(xml_text)
    except Exception:
        return None
    ns = {'t': 'http://schemas.microsoft.com/windows/2004/02/mit/task'}
    command = root.find('.//t:Exec/t:Command', ns)
    arguments = root.find('.//t:Exec/t:Arguments', ns)
    if command is None:
        # 名前空間なしで返る場合にも備える。
        command = root.find('.//Exec/Command')
        arguments = root.find('.//Exec/Arguments')
    if command is None or not (command.text or '').strip():
        return None
    return ((command.text or '').strip(),
            (arguments.text or '').strip() if arguments is not None else '')


def _systemd_quote(text):
    # systemd の % 指定子と引用符を無害化する。
    return '"' + text.replace('%', '%%').replace('\\', '\\\\') \
        .replace('"', '\\"') + '"'


def build_systemd_unit(python_exe, entry_path, config_path, working_dir):
    argv = resident_argv(python_exe, entry_path, config_path)
    exec_start = ' '.join(_systemd_quote(a) for a in argv)
    workdir = _validate_path_text('working_dir', working_dir)
    if '%' in workdir:
        workdir = workdir.replace('%', '%%')
    return (
        '[Unit]\n'
        'Description=Local AI Studio client agent '
        '(outbound HTTPS polling, fixed operations only)\n'
        'After=network-online.target\n\n'
        '[Service]\n'
        'Type=simple\n'
        'ExecStart=%s\n'
        'WorkingDirectory=%s\n'
        'Restart=on-failure\n'
        'RestartSec=60\n'
        'StartLimitIntervalSec=600\n'
        'StartLimitBurst=3\n\n'
        '[Install]\n'
        'WantedBy=default.target\n' % (exec_start, workdir))


# ------------------------------------------------------------ 常駐マネージャ
def _default_runner(argv):
    proc = subprocess.run(argv, shell=False, capture_output=True,
                          timeout=60)
    return proc.returncode, _decode(proc.stdout), _decode(proc.stderr)


def _decode(data):
    if isinstance(data, str):
        return data
    for encoding in ('utf-8', 'utf-16'):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode('utf-8', errors='replace')


class ResidentManager:
    """install / uninstall / start / stop / status の固定入口。

    runner(argv) -> (returncode, stdout, stderr) を差し替え可能。
    失敗は ResidentError で明示し、成功扱いにしない。
    """

    def __init__(self, python_exe, entry_path, config_path, state_dir,
                 platform_name=None, runner=None, home=None):
        self.platform = platform_name or os.name
        self.python_exe = str(python_exe)
        self.entry_path = str(entry_path)
        self.config_path = str(config_path)
        self.state_dir = Path(state_dir).expanduser()
        self.working_dir = str(Path(self.config_path).expanduser().parent)
        self.runner = runner or _default_runner
        self.home = Path(home).expanduser() if home else Path.home()
        # 構築時点で不正パスを弾く（登録コマンドへ混入させない）。
        resident_argv(self.python_exe, self.entry_path, self.config_path)

    # -- 共通 ---------------------------------------------------------
    def _run(self, argv, what):
        try:
            returncode, stdout, stderr = self.runner(list(argv))
        except Exception as exc:
            raise ResidentError('%s could not be executed: %s' % (what, exc))
        return returncode, stdout or '', stderr or ''

    def _run_checked(self, argv, what):
        returncode, stdout, stderr = self._run(argv, what)
        if returncode != 0:
            detail = (stderr or stdout).strip()[-500:]
            raise ResidentError('%s failed (exit %s)%s'
                                % (what, returncode,
                                   ': ' + detail if detail else ''))
        return stdout

    def _expected_windows_command(self):
        argv = resident_argv(self.python_exe, self.entry_path,
                             self.config_path)
        return argv[0], ' '.join(_quote_arg(a) for a in argv[1:])

    def unit_path(self):
        return (self.home / '.config' / 'systemd' / 'user' / UNIT_NAME)

    # -- install --------------------------------------------------------
    def install(self, force=False):
        if self.platform == 'nt':
            return self._install_windows(force)
        if self.platform == 'posix':
            return self._install_linux(force)
        raise ResidentError('resident install is not supported on '
                            'platform %r' % self.platform)

    def _install_windows(self, force):
        existing = None
        rc, stdout, _ = self._run(
            ['schtasks.exe', '/Query', '/TN', TASK_NAME, '/XML'],
            'schtasks /Query')
        if rc == 0:
            existing = parse_windows_task_command(stdout)
            if existing is not None \
                    and existing != self._expected_windows_command() \
                    and not force:
                raise ResidentError(
                    'task %s already exists with a different command; '
                    'uninstall it first or use --force' % TASK_NAME)
        xml = build_windows_task_xml(self.python_exe, self.entry_path,
                                     self.config_path, self.working_dir)
        fd, tmp = tempfile.mkstemp(prefix='local-ai-agent-task-',
                                   suffix='.xml')
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(xml.encode('utf-16'))
            self._run_checked(
                ['schtasks.exe', '/Create', '/TN', TASK_NAME,
                 '/XML', tmp, '/F'], 'schtasks /Create')
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return {'platform': 'windows', 'task_name': TASK_NAME,
                'installed': True, 'replaced_existing': rc == 0,
                'trigger': 'logon', 'run_level': 'least_privilege',
                'restart_on_failure': {'interval': 'PT1M', 'count': 3}}

    def _install_linux(self, force):
        unit = self.unit_path()
        content = build_systemd_unit(self.python_exe, self.entry_path,
                                     self.config_path, self.working_dir)
        created = not unit.exists()
        if unit.exists():
            current = unit.read_text(encoding='utf-8', errors='replace')
            if current != content and not force:
                raise ResidentError(
                    'unit %s already exists with different content; '
                    'uninstall it first or use --force' % unit)
        unit.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(unit.parent), prefix='.unit-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(content)
            os.replace(tmp, unit)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:
            self._run_checked(['systemctl', '--user', 'daemon-reload'],
                              'systemctl daemon-reload')
            self._run_checked(['systemctl', '--user', 'enable', UNIT_NAME],
                              'systemctl enable')
        except ResidentError:
            if created:
                # 部分失敗を残さない: 自分が作ったユニットだけ戻す。
                try:
                    unit.unlink()
                except OSError:
                    pass
                try:
                    self._run(['systemctl', '--user', 'daemon-reload'],
                              'systemctl daemon-reload')
                except ResidentError:
                    pass
            raise
        return {'platform': 'linux', 'unit': UNIT_NAME,
                'unit_path': str(unit), 'installed': True,
                'replaced_existing': not created,
                'restart': 'on-failure'}

    # -- uninstall ------------------------------------------------------
    def uninstall(self):
        if self.platform == 'nt':
            rc, _, _ = self._run(
                ['schtasks.exe', '/Query', '/TN', TASK_NAME], 'schtasks /Query')
            if rc != 0:
                raise ResidentError('task %s is not installed' % TASK_NAME)
            self._run_checked(
                ['schtasks.exe', '/Delete', '/TN', TASK_NAME, '/F'],
                'schtasks /Delete')
            return {'platform': 'windows', 'task_name': TASK_NAME,
                    'installed': False}
        if self.platform == 'posix':
            unit = self.unit_path()
            if not unit.exists():
                raise ResidentError('unit %s is not installed' % UNIT_NAME)
            self._run_checked(
                ['systemctl', '--user', 'disable', '--now', UNIT_NAME],
                'systemctl disable')
            unit.unlink()
            self._run_checked(['systemctl', '--user', 'daemon-reload'],
                              'systemctl daemon-reload')
            return {'platform': 'linux', 'unit': UNIT_NAME,
                    'installed': False}
        raise ResidentError('resident uninstall is not supported on '
                            'platform %r' % self.platform)

    # -- start / stop ---------------------------------------------------
    def start(self):
        if self.platform == 'nt':
            self._run_checked(['schtasks.exe', '/Run', '/TN', TASK_NAME],
                              'schtasks /Run')
            return {'platform': 'windows', 'task_name': TASK_NAME,
                    'start_requested': True}
        if self.platform == 'posix':
            self._run_checked(['systemctl', '--user', 'start', UNIT_NAME],
                              'systemctl start')
            return {'platform': 'linux', 'unit': UNIT_NAME,
                    'start_requested': True}
        raise ResidentError('resident start is not supported on '
                            'platform %r' % self.platform)

    def stop(self):
        if self.platform == 'nt':
            self._run_checked(['schtasks.exe', '/End', '/TN', TASK_NAME],
                              'schtasks /End')
            return {'platform': 'windows', 'task_name': TASK_NAME,
                    'stop_requested': True}
        if self.platform == 'posix':
            self._run_checked(['systemctl', '--user', 'stop', UNIT_NAME],
                              'systemctl stop')
            return {'platform': 'linux', 'unit': UNIT_NAME,
                    'stop_requested': True}
        raise ResidentError('resident stop is not supported on '
                            'platform %r' % self.platform)

    # -- status ---------------------------------------------------------
    def status(self):
        pid_info = read_pid_file(self.state_dir)
        pid = pid_info.get('pid') if pid_info else None
        running = pid_alive(pid, self.platform) if pid else False
        result = {'platform': 'windows' if self.platform == 'nt' else 'linux',
                  'config_path': self.config_path,
                  'pid': pid if running else None,
                  'process_running': running,
                  'started_at': pid_info.get('started_at')
                  if pid_info and running else None}
        if self.platform == 'nt':
            rc, _, stderr = self._run(
                ['schtasks.exe', '/Query', '/TN', TASK_NAME], 'schtasks /Query')
            result.update({'task_name': TASK_NAME, 'installed': rc == 0})
            if rc != 0 and stderr.strip():
                result['query_detail'] = stderr.strip()[-300:]
            return result
        if self.platform == 'posix':
            result.update({'unit': UNIT_NAME,
                           'installed': self.unit_path().exists()})
            rc, stdout, _ = self._run(
                ['systemctl', '--user', 'is-active', UNIT_NAME],
                'systemctl is-active')
            state = stdout.strip()
            result['service_state'] = state or (
                'active' if rc == 0 else 'inactive' if rc == 3 else 'unknown')
            if rc == 0:
                result['process_running'] = True
            return result
        raise ResidentError('resident status is not supported on '
                            'platform %r' % self.platform)
