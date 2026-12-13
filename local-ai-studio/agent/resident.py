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

TASK_NAME = 'LocalAIStudioClientAgent'          # Windows 固定タスク名
UNIT_NAME = 'local-ai-studio-client-agent.service'  # Linux 固定ユニット名
DEFAULT_LOG_RETENTION_DAYS = 14
DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_NAME_RE = re.compile(r'^agent-(\d{8})(?:-\d{6}(?:-\d+)?)?\.log$')


class ResidentError(RuntimeError):
    """常駐登録・操作の失敗。成功扱いにせず呼び出し側へ明示する。"""


class AlreadyRunningError(ResidentError):
    """二重起動検出。"""


# ---------------------------------------------------------------- ログ
class AgentLog:
    """日時付き・日次ローテーションの常駐ログ。

    起動のたびに前回ログを消さず、保持期間を過ぎた自前のログだけを
    掃除する。1ファイルが上限を超えたら時刻付き名へ退避して続ける。
    """

    def __init__(self, log_dir, retention_days=DEFAULT_LOG_RETENTION_DAYS,
                 max_bytes=DEFAULT_LOG_MAX_BYTES, echo_stream=None,
                 now_fn=None):
        if type(retention_days) is not int or not 1 <= retention_days <= 3650:
            raise ResidentError('log retention_days must be an int in 1..3650')
        self.dir = Path(log_dir).expanduser()
        self.retention_days = retention_days
        self.max_bytes = max_bytes
        self.echo_stream = echo_stream
        self._now = now_fn or time.time
        self._lock = threading.Lock()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cleanup_old()

    def _path_for(self, epoch):
        return self.dir / time.strftime('agent-%Y%m%d.log',
                                        time.localtime(epoch))

    def current_path(self):
        return self._path_for(self._now())

    def cleanup_old(self):
        """保持期間を過ぎた agent-YYYYMMDD*.log だけを消す。"""
        cutoff = self._now() - self.retention_days * 86400
        removed = []
        try:
            entries = list(self.dir.iterdir())
        except OSError:
            return removed
        for entry in entries:
            match = _LOG_NAME_RE.match(entry.name)
            if not match or entry.is_symlink() or not entry.is_file():
                continue
            try:
                stamp = time.mktime(time.strptime(match.group(1), '%Y%m%d'))
            except (ValueError, OverflowError):
                continue
            if stamp < cutoff:
                try:
                    entry.unlink()
                    removed.append(entry.name)
                except OSError:
                    pass
        return removed

    def _rotate_if_needed(self, path, epoch):
        try:
            if path.is_file() and path.stat().st_size >= self.max_bytes:
                base = time.strftime('agent-%Y%m%d-%H%M%S.log',
                                     time.localtime(epoch))
                dest = self.dir / base
                counter = 1
                while dest.exists():
                    dest = self.dir / (base[:-4] + '-%d.log' % counter)
                    counter += 1
                os.replace(path, dest)
        except OSError:
            pass  # ローテーション失敗で本体を止めない（追記は続ける）

    def write_line(self, message):
        epoch = self._now()
        stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(epoch))
        line = '[%s] %s\n' % (stamp, str(message).rstrip('\n'))
        with self._lock:
            path = self._path_for(epoch)
            self._rotate_if_needed(path, epoch)
            with open(path, 'a', encoding='utf-8') as handle:
                handle.write(line)
            if self.echo_stream is not None:
                try:
                    self.echo_stream.write(line)
                    self.echo_stream.flush()
                except Exception:
                    pass
        return line

    def writer(self):
        """print 先にできる行単位ライタ（日時を付けてログへ書く）。"""
        return _LogWriter(self)


class _LogWriter:
    def __init__(self, log):
        self._log = log
        self._buffer = ''
        self.encoding = 'utf-8'

    def write(self, text):
        self._buffer += str(text)
        while '\n' in self._buffer:
            line, self._buffer = self._buffer.split('\n', 1)
            self._log.write_line(line)
        return len(text)

    def flush(self):
        if self._buffer:
            self._log.write_line(self._buffer)
            self._buffer = ''

    def isatty(self):
        return False


# ------------------------------------------------------------ 二重起動防止
class _Win32MutexApi:
    """名前付き mutex（Windows 実機でのみ生成）。"""

    def __init__(self, kernel32=None):
        if kernel32 is None:
            import ctypes
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self._k = kernel32
        self._ctypes = __import__('ctypes')
        self._k.CreateMutexW.restype = self._ctypes.c_void_p

    def create_mutex(self, name):
        handle = self._k.CreateMutexW(None, False, name)
        already = self._ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
        if not handle:
            raise ResidentError('CreateMutexW failed (Win32 error %s)'
                                % self._ctypes.get_last_error())
        return handle, already

    def close(self, handle):
        if handle:
            self._k.CloseHandle(handle)


class SingleInstanceLock:
    """設定ファイル単位の二重起動防止（mutex / flock）。

    同じ設定で2つ目の常駐が起動したら AlreadyRunningError で止める。
    """

    def __init__(self, config_path, state_dir, platform_name=None,
                 mutex_api=None):
        self.config_path = str(Path(config_path).expanduser().resolve())
        self.state_dir = Path(state_dir).expanduser()
        self.platform = platform_name or os.name
        self._mutex_api = mutex_api
        self._mutex_handle = None
        self._lock_file = None
        digest = hashlib.sha256(
            self.config_path.encode('utf-8')).hexdigest()[:16]
        self.mutex_name = 'Local\\LocalAIStudioClientAgent-' + digest
        self.lock_path = self.state_dir / 'agent.lock'

    def acquire(self):
        if self.platform == 'nt':
            api = self._mutex_api or _Win32MutexApi()
            self._mutex_api = api
            handle, already = api.create_mutex(self.mutex_name)
            if already:
                api.close(handle)
                raise AlreadyRunningError(
                    'client agent is already running for this config '
                    '(mutex exists)')
            self._mutex_handle = handle
            return self
        import fcntl
        self.state_dir.mkdir(parents=True, exist_ok=True)
        handle = open(self.lock_path, 'a+', encoding='utf-8')
        try:
            fcntl.flock(handle.fileno(),
                        fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise AlreadyRunningError(
                'client agent is already running for this config '
                '(lock file held: %s)' % self.lock_path)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self._lock_file = handle
        return self

    def release(self):
        if self._mutex_handle and self._mutex_api is not None:
            try:
                self._mutex_api.close(self._mutex_handle)
            except Exception:
                pass
            self._mutex_handle = None
        if self._lock_file is not None:
            try:
                self._lock_file.close()  # flock は close で解放される
            except Exception:
                pass
            self._lock_file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False


# ---------------------------------------------------------------- PID
def pid_file_path(state_dir):
    return Path(state_dir).expanduser() / 'agent.pid.json'


def write_pid_file(state_dir, config_path):
    path = pid_file_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {'pid': os.getpid(), 'started_at': time.time(),
               'config_path': str(config_path)}
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.pid-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def read_pid_file(state_dir):
    try:
        data = json.loads(pid_file_path(state_dir).read_text(
            encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(
        data.get('pid'), int) else None


def remove_pid_file(state_dir):
    try:
        pid_file_path(state_dir).unlink()
    except OSError:
        pass


def pid_alive(pid, platform_name=None, kernel32=None):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if (platform_name or os.name) == 'nt':
        if kernel32 is None:
            import ctypes
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        process_query_limited = 0x1000
        import ctypes as _ctypes
        kernel32.OpenProcess.restype = _ctypes.c_void_p
        handle = kernel32.OpenProcess(process_query_limited, False, pid)
        if not handle:
            return False
        try:
            import ctypes
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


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
