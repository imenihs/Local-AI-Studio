"""クライアントエージェント常駐の実行時基盤（対象PC側、R-02機能分割）。

タスク／systemdへの登録・解除は resident.ResidentManager が持ち、
ここはログ、単一起動ロック、pidファイル管理だけを提供する。
標準ライブラリのみ、管理者権限は要求しない。配布時は zipapp へ同梱する。
"""
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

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
