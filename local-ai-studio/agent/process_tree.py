"""固定コマンドのプロセスツリー停止（Windows Job Object / POSIX グループ）。

対象PC側エージェント専用。標準ライブラリのみ。
- Windows: Job Object（JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE）へ割り当て、
  停止時は TerminateJobObject で孫プロセスまで止める。割り当て競合を
  避けるため CREATE_SUSPENDED で起動し、割り当て後にスレッドを再開する。
  Job Object の作成・割り当て・再開に失敗した場合は、黙って成功扱いに
  せず mode='terminate_only' と警告文を明示して terminate/kill へ倒す。
- POSIX: start_new_session のプロセスグループへ SIGTERM→猶予→SIGKILL。

Win32 API は差し替え可能（api 引数）にして、Linux 上でも偽 API で
割り当て・停止・失敗経路を検証できるようにしてある。
"""
import os
import signal
import subprocess
import threading
import time

# Windows の作成フラグ（subprocess に無い環境でも定数として持つ）。
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_SUSPENDED = 0x00000004
# JOBOBJECT_EXTENDED_LIMIT_INFORMATION の LimitFlags。
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200


def normalize_limits(limits):
    """資源上限を検証して正規化する（事故防止、家族限定解禁）。

    limits: job_memory_mb / active_processes / cpu_seconds。
    未指定は None（上限なし）。範囲外は明示エラーで代替しない。
    """
    if limits is None:
        return None
    if not isinstance(limits, dict):
        raise JobObjectError('execution limits must be an object')
    out = {}
    ranges = {'job_memory_mb': (128, 65536),
              'active_processes': (1, 512),
              'cpu_seconds': (1, 86400)}
    for key, (lo, hi) in ranges.items():
        value = limits.get(key)
        if value is None:
            continue
        if type(value) is not int or not lo <= value <= hi:
            raise JobObjectError(
                'execution limit %s must be %d-%d' % (key, lo, hi))
        out[key] = value
    if set(limits) - set(ranges):
        raise JobObjectError('unknown execution limit field')
    return out or None
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9


class JobObjectError(RuntimeError):
    """Job Object 操作の失敗。呼び出し側でフォールバックを明示する。"""


class Win32JobApi:
    """ctypes 経由の Win32 Job Object API（Windows 実機でのみ生成する）。"""

    def __init__(self, kernel32=None):
        if kernel32 is None:
            import ctypes
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self._k = kernel32
        self._ctypes = __import__('ctypes')
        # ハンドルを返す関数は restype を明示しないと 64bit 環境で
        # 32bit に切り捨てられる。
        for name in ('CreateJobObjectW', 'CreateToolhelp32Snapshot',
                     'OpenThread'):
            getattr(self._k, name).restype = self._ctypes.c_void_p
        self._k.ResumeThread.restype = self._ctypes.c_uint32

    def _check(self, ok, what):
        if not ok:
            raise JobObjectError(
                '%s failed (Win32 error %s)' % (what, self._ctypes.get_last_error()))

    def create_job(self, limits=None):
        """KILL_ON_JOB_CLOSE と資源上限付き Job Object を作る。"""
        limits = normalize_limits(limits)
        ctypes = self._ctypes
        handle = self._k.CreateJobObjectW(None, None)
        self._check(handle, 'CreateJobObjectW')

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ('PerProcessUserTimeLimit', ctypes.c_longlong),
                ('PerJobUserTimeLimit', ctypes.c_longlong),
                ('LimitFlags', ctypes.c_uint32),
                ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t),
                ('ActiveProcessLimit', ctypes.c_uint32),
                ('Affinity', ctypes.c_size_t),
                ('PriorityClass', ctypes.c_uint32),
                ('SchedulingClass', ctypes.c_uint32),
            ]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ('BasicLimitInformation', BasicLimit),
                ('IoInfo', IoCounters),
                ('ProcessMemoryLimit', ctypes.c_size_t),
                ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t),
                ('PeakJobMemoryUsed', ctypes.c_size_t),
            ]

        info = ExtendedLimit()
        # ハンドルを閉じたら配下を全て止める。breakaway は許可しない
        # （子が Job から抜けて生き残る経路を作らない）。
        flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if limits:
            if 'active_processes' in limits:
                flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                info.BasicLimitInformation.ActiveProcessLimit = limits['active_processes']
            if 'cpu_seconds' in limits:
                flags |= JOB_OBJECT_LIMIT_JOB_TIME
                # PerJobUserTimeLimit は 100ns 単位。
                info.BasicLimitInformation.PerJobUserTimeLimit = limits['cpu_seconds'] * 10_000_000
            if 'job_memory_mb' in limits:
                flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
                info.JobMemoryLimit = limits['job_memory_mb'] * 1024 * 1024
        info.BasicLimitInformation.LimitFlags = flags
        ok = self._k.SetInformationJobObject(
            handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            error = ctypes.get_last_error()
            self._k.CloseHandle(handle)
            raise JobObjectError(
                'SetInformationJobObject failed (Win32 error %s)' % error)
        return handle

    def assign(self, job_handle, process_handle):
        self._check(self._k.AssignProcessToJobObject(job_handle, process_handle),
                    'AssignProcessToJobObject')

    def terminate(self, job_handle, exit_code=1):
        self._check(self._k.TerminateJobObject(job_handle, exit_code),
                    'TerminateJobObject')

    def active_processes(self, job_handle):
        """Job Object内の生存プロセス数を照会する（全終了の証拠）。"""
        ctypes = self._ctypes

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                'ReadOperationCount', 'WriteOperationCount',
                'OtherOperationCount', 'ReadTransferCount',
                'WriteTransferCount', 'OtherTransferCount')]

        class BasicAccounting(ctypes.Structure):
            _fields_ = [
                ('TotalUserTime', ctypes.c_longlong),
                ('TotalKernelTime', ctypes.c_longlong),
                ('ThisPeriodTotalUserTime', ctypes.c_longlong),
                ('ThisPeriodTotalKernelTime', ctypes.c_longlong),
                ('TotalPageFaultCount', ctypes.c_uint32),
                ('TotalProcesses', ctypes.c_uint32),
                ('ActiveProcesses', ctypes.c_uint32),
                ('TotalTerminatedProcesses', ctypes.c_uint32),
            ]

        info = BasicAccounting()
        # JobObjectBasicAccountingInformation = 1
        ok = self._k.QueryInformationJobObject(
            job_handle, 1, ctypes.byref(info), ctypes.sizeof(info), None)
        self._check(ok, 'QueryInformationJobObject')
        return info.ActiveProcesses

    def close(self, handle):
        if handle:
            self._k.CloseHandle(handle)

    def resume_process_threads(self, pid):
        """CREATE_SUSPENDED で止めたプロセスの全スレッドを再開する。

        subprocess.Popen はメインスレッドのハンドルを保持しないため、
        Toolhelp スナップショットで対象 PID のスレッドを列挙して再開する。
        1つも再開できなければ失敗として明示する（固まったまま残さない）。
        """
        ctypes = self._ctypes
        th32cs_snapthread = 0x00000004
        thread_suspend_resume = 0x0002

        class ThreadEntry(ctypes.Structure):
            _fields_ = [
                ('dwSize', ctypes.c_uint32),
                ('cntUsage', ctypes.c_uint32),
                ('th32ThreadID', ctypes.c_uint32),
                ('th32OwnerProcessID', ctypes.c_uint32),
                ('tpBasePri', ctypes.c_long),
                ('tpDeltaPri', ctypes.c_long),
                ('dwFlags', ctypes.c_uint32),
            ]

        snapshot = self._k.CreateToolhelp32Snapshot(th32cs_snapthread, 0)
        self._check(snapshot and snapshot != -1, 'CreateToolhelp32Snapshot')
        resumed = 0
        try:
            entry = ThreadEntry()
            entry.dwSize = ctypes.sizeof(entry)
            ok = self._k.Thread32First(snapshot, ctypes.byref(entry))
            while ok:
                if entry.th32OwnerProcessID == pid:
                    thread = self._k.OpenThread(
                        thread_suspend_resume, False, entry.th32ThreadID)
                    if thread:
                        try:
                            # ResumeThread は失敗時 (DWORD)-1 を返す。
                            if self._k.ResumeThread(thread) != 0xFFFFFFFF:
                                resumed += 1
                        finally:
                            self._k.CloseHandle(thread)
                entry.dwSize = ctypes.sizeof(entry)
                ok = self._k.Thread32Next(snapshot, ctypes.byref(entry))
        finally:
            self._k.CloseHandle(snapshot)
        if resumed == 0:
            raise JobObjectError(
                'ResumeThread: no thread resumed for pid %s' % pid)
        return resumed


class ProcessTreeGuard:
    """起動した固定コマンドのツリー停止を担う。

    mode: 'job_object'（Windows・孫まで停止可）/ 'process_group'
    （POSIX）/ 'terminate_only'（フォールバック。孫は止められない
    可能性があり、warning に理由を明示する）。
    """

    def __init__(self, mode, job_api=None, job_handle=None, warning=None,
                 platform_name=None, limits=None):
        self.mode = mode
        self.warning = warning
        self.limits = normalize_limits(limits)
        self._job_api = job_api
        self._job_handle = job_handle
        self._platform = platform_name or os.name
        self._pgid = None
        self._stop_lock = threading.Lock()
        self._closed = False
        self._closed_active = None

    def info(self):
        return {'mode': self.mode, 'warning': self.warning,
                'limits': self.limits}

    def _group_alive(self):
        if not self._pgid or not hasattr(os, 'killpg'):
            return False
        try:
            os.killpg(self._pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True

    def tree_alive(self, proc):
        """本体終了後も配下が残っているか。"""
        if self.mode == 'job_object' and self._job_handle:
            try:
                return self._job_api.active_processes(self._job_handle) > 0
            except Exception:
                return True  # 照会不能は生存扱い（安全側）
        return self._group_alive()

    def evidence(self, proc):
        """予約解放に使える終了証拠を返す（第2段階(3)）。

        complete=Trueは、信頼監督への所属（Job Object / POSIX
        プロセスグループ）・子孫包含・全終了照会・結果回収が
        揃った場合のみ。terminate_onlyや照会失敗は不完全とする。
        PID・完了通知だけでは証拠にならない。
        """
        returncode = proc.poll()
        result = {
            'mode': self.mode,
            'returncode': returncode,
            'result_collected': returncode is not None,
            'active_processes': None,
            'complete': False,
        }
        if returncode is None:
            return result
        if self.mode == 'job_object' and (self._job_handle or self._closed_active is not None):
            if self._job_handle:
                try:
                    active = self._job_api.active_processes(self._job_handle)
                except Exception:
                    return result
            else:
                active = self._closed_active
            result['active_processes'] = active
            result['complete'] = active == 0
        elif self.mode == 'process_group':
            result['active_processes'] = 1 if self._group_alive() else 0
            result['complete'] = not self._group_alive()
        return result

    def stop(self, proc, grace_seconds=3.0):
        """ツリー全体を止める。二重呼び出しは直列化する。"""
        if not self._stop_lock.acquire(blocking=False):
            with self._stop_lock:
                return  # 別スレッドの停止完了を待つ（二重送信防止）
        try:
            if self.mode == 'job_object' and self._job_handle:
                try:
                    self._job_api.terminate(self._job_handle)
                except Exception as exc:
                    # Job 停止に失敗したら黙らず警告を残し terminate へ倒す。
                    self.warning = ('TerminateJobObject failed (%s); '
                                    'fell back to terminate/kill' % exc)
                    self._terminate_only(proc, grace_seconds)
                    return
                try:
                    proc.wait(timeout=max(0.5, grace_seconds))
                except Exception:
                    self._terminate_only(proc, grace_seconds)
                return
            if self.mode == 'process_group' and self._pgid \
                    and hasattr(os, 'killpg'):
                try:
                    os.killpg(self._pgid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
                deadline = time.monotonic() + max(0.0, grace_seconds)
                while time.monotonic() < deadline:
                    if proc.poll() is not None and not self._group_alive():
                        return
                    time.sleep(0.05)
                if proc.poll() is None or self._group_alive():
                    try:
                        os.killpg(self._pgid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                return
            self._terminate_only(proc, grace_seconds)
        finally:
            self._stop_lock.release()

    @staticmethod
    def _terminate_only(proc, grace_seconds):
        try:
            proc.terminate()
            proc.wait(timeout=max(0.5, grace_seconds))
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass

    def close(self):
        """後始末。Job ハンドルを閉じると KILL_ON_JOB_CLOSE で残りも止まる。"""
        if self._closed:
            return
        self._closed = True
        if self._job_handle and self._job_api is not None:
            try:
                # 後始末前に全終了照会の結果を証拠として保持する。
                self._closed_active = self._job_api.active_processes(
                    self._job_handle)
            except Exception:
                self._closed_active = None
            try:
                self._job_api.close(self._job_handle)
            except Exception:
                pass
            self._job_handle = None


def _process_handle(proc):
    # Windows の Popen は _handle にプロセスハンドルを持つ。
    handle = getattr(proc, '_handle', None)
    if handle is None:
        handle = getattr(proc, 'handle', None)
    # ハンドルオブジェクト（_winapi.Handle）なら int 化を試みる。
    try:
        return int(handle)
    except (TypeError, ValueError):
        return handle


def spawn_with_tree_guard(argv, popen_kwargs, platform_name=None,
                          job_api=None, popen_factory=None, limits=None):
    limits = normalize_limits(limits)
    """固定 argv を起動し (proc, ProcessTreeGuard) を返す。

    Windows では Job Object を先に作り、CREATE_SUSPENDED で起動して
    割り当ててから再開する（割り当て前に孫を作る競合を断つ）。
    どこかで失敗したら警告付き terminate_only へ倒し、プロセスは
    必ず再開するか止める（suspended のまま放置しない）。
    """
    platform_name = platform_name or os.name
    popen_factory = popen_factory or subprocess.Popen
    kwargs = dict(popen_kwargs)
    if platform_name == 'posix':
        kwargs['start_new_session'] = True
        if limits:
            # POSIX は rlimit でメモリ・CPU・プロセス数を制限する。
            def _apply_limits():
                import resource
                if 'job_memory_mb' in limits:
                    n = limits['job_memory_mb'] * 1024 * 1024
                    resource.setrlimit(resource.RLIMIT_AS, (n, n))
                if 'cpu_seconds' in limits:
                    n = limits['cpu_seconds']
                    resource.setrlimit(resource.RLIMIT_CPU, (n, n + 5))
                if 'active_processes' in limits and hasattr(resource, 'RLIMIT_NPROC'):
                    n = limits['active_processes']
                    resource.setrlimit(resource.RLIMIT_NPROC, (n, n))
            kwargs['preexec_fn'] = _apply_limits
        proc = popen_factory(argv, **kwargs)
        guard = ProcessTreeGuard('process_group', platform_name=platform_name,
                                 limits=limits)
        guard._pgid = proc.pid
        return proc, guard
    if platform_name != 'nt':
        proc = popen_factory(argv, **kwargs)
        return proc, ProcessTreeGuard(
            'terminate_only', platform_name=platform_name,
            warning='unsupported platform %r; process tree stop unavailable'
                    % platform_name)
    # --- Windows ---
    api = job_api
    job_handle = None
    warning = None
    if api is None:
        try:
            api = Win32JobApi()
        except Exception as exc:
            warning = 'Job Object API unavailable (%s)' % exc
    if api is not None:
        try:
            try:
                job_handle = api.create_job(limits)
            except TypeError:
                if limits:
                    raise
                job_handle = api.create_job()
        except Exception as exc:
            warning = 'Job Object creation failed (%s)' % exc
            job_handle = None
    flags = CREATE_NEW_PROCESS_GROUP
    if job_handle:
        flags |= CREATE_SUSPENDED  # 割り当て完了まで子を作らせない
    kwargs['creationflags'] = flags
    try:
        proc = popen_factory(argv, **kwargs)
    except BaseException:
        if job_handle:
            try:
                api.close(job_handle)
            except Exception:
                pass
        raise
    if not job_handle:
        return proc, ProcessTreeGuard(
            'terminate_only', platform_name=platform_name,
            warning=(warning or 'Job Object unavailable')
                    + '; grandchild processes may survive stop')
    try:
        api.assign(job_handle, _process_handle(proc))
    except Exception as exc:
        warning = ('AssignProcessToJobObject failed (%s); '
                   'grandchild processes may survive stop' % exc)
        try:
            api.close(job_handle)
        except Exception:
            pass
        # suspended のままにせず必ず再開してからフォールバックで続行する。
        try:
            api.resume_process_threads(proc.pid)
        except Exception as resume_exc:
            _kill_quietly(proc)
            raise JobObjectError(
                'process could not be resumed after Job Object '
                'assignment failure (%s); process was killed' % resume_exc)
        return proc, ProcessTreeGuard(
            'terminate_only', platform_name=platform_name, warning=warning)
    try:
        api.resume_process_threads(proc.pid)
    except Exception as exc:
        # 再開できないプロセスを残さない。Job ごと止めて明示エラーにする。
        try:
            api.terminate(job_handle)
        except Exception:
            _kill_quietly(proc)
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        try:
            api.close(job_handle)
        except Exception:
            pass
        raise JobObjectError(
            'process could not be resumed after Job Object assignment '
            '(%s); process was terminated' % exc)
    return proc, ProcessTreeGuard(
        'job_object', job_api=api, job_handle=job_handle,
        platform_name=platform_name, limits=limits)


def _kill_quietly(proc):
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass
