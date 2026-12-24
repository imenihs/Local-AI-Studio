# -*- coding: utf-8 -*-
"""ジョブが始めた処理が全部終わったかを数える（マルチユーザー設計 §94）。

ジョブのタスクが終わっても、スレッドで動く処理やテストのプロセスは残る
ことがある。取り消しや時間切れでは、待つのをやめるだけで止まらないため。
対象の利用予約は、ここで全部の終わりを確かめてから解放する。
"""
import asyncio
import contextvars
import os
import threading
import time
from contextlib import contextmanager

_current = contextvars.ContextVar('localai_job_work', default=None)
# 止めた後、OSの照会が0になるまで待つ秒数。
STOP_WAIT_SECONDS = 5.0


class JobWork:
    """1つのジョブの、動いているスレッドとプロセスの数え上げ。"""

    def __init__(self, job_id, finished, uncontained):
        self.job_id = job_id
        self._finished = finished
        self._uncontained = uncontained
        self._lock = threading.Lock()
        self._threads = 0
        self._processes = {}
        self._claimed = self._closed = self._done = False
        self._proven = True

    def claimed(self):
        """このタスクがジョブを始めた。始めていない予約には触らない。"""
        self._claimed = True

    def enter(self):
        """スレッドの始まり。終わりを報告した後なら、始めさせない。"""
        with self._lock:
            if self._done:
                return False
            self._threads += 1
            return True

    def check_running(self):
        """長い処理の途中で呼ぶ。ジョブが終わっていたら、続きをやめさせる。"""
        with self._lock:
            if self._closed:
                raise RuntimeError('ジョブが終わったため、途中でやめました')

    def leave(self):
        with self._lock:
            self._threads -= 1
        self._report()

    def started(self, proc, guard):
        """プロセスを始めた。Studio が落ちても残り得るものは先に記録する。"""
        if guard.mode != 'job_object':
            self._uncontained(self.job_id)
        with self._lock:
            self._processes[id(proc)] = (proc, guard)
            stop = self._closed
        if stop:
            guard.stop(proc)

    def ended(self, proc, evidence):
        with self._lock:
            self._processes.pop(id(proc), None)
            if not (evidence.get('complete') and
                    evidence.get('result_collected')):
                self._proven = False

    def close(self):
        """タスクの終わり。取り消しで残ったテストのプロセスは、ここで止める。"""
        with self._lock:
            self._closed = True
            left = list(self._processes.values())
        for proc, guard in left:
            # 止めるのに数秒かかり得るので、画面の応答を止めない。
            threading.Thread(target=guard.stop, args=(proc,),
                             daemon=True).start()
        self._report()

    def _report(self):
        with self._lock:
            if self._done or not self._closed or self._threads:
                return
            self._done = True
        if self._claimed and self._proven:
            self._finished(self.job_id)


@contextmanager
def job_work(job_id, finished, uncontained):
    work = JobWork(job_id, finished, uncontained)
    token = _current.set(work)
    try:
        yield work
    finally:
        _current.reset(token)
        work.close()


def current_work():
    return _current.get()


async def in_thread(func, *args, **kwargs):
    """asyncio.to_thread と同じ。待つのをやめても、終わるまで数え続ける。"""
    work = _current.get()
    if work is None:
        return await asyncio.to_thread(func, *args, **kwargs)

    def run():
        if not work.enter():
            raise RuntimeError('ジョブが終わったため、始めていません')
        try:
            return func(*args, **kwargs)
        finally:
            work.leave()
    return await asyncio.to_thread(run)


@contextmanager
def tracked_process(proc, guard):
    """プロセスを子孫まで止めてから、終わった証拠をジョブへ記録する。"""
    work = _current.get()
    try:
        if work is not None:
            work.started(proc, guard)
        yield
    finally:
        if proc.returncode is None or guard.tree_alive(proc):
            guard.stop(proc)
            deadline = time.monotonic() + STOP_WAIT_SECONDS
            while guard.tree_alive(proc) and time.monotonic() < deadline:
                time.sleep(0.02)
        guard.close()
        if work is not None:
            work.ended(proc, guard.evidence(proc))


# --- 前回の Studio が終わったかの確認 -----------------------------------
def _windows_created(pid):
    """プロセスの開始時刻。無ければ None、調べられなければ OSError。"""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (
        ctypes.POINTER(wintypes.FILETIME),) * 4
    # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
    handle = k.OpenProcess(0x1000 | 0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:  # その番号のプロセスは無い
            return None
        raise OSError('プロセスを調べられません')
    try:
        if k.WaitForSingleObject(handle, 0) == 0:
            return None  # 終わっている
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise OSError('プロセスを調べられません')
        return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
    finally:
        k.CloseHandle(handle)


def _created(pid):
    if os.name == 'nt':
        return _windows_created(pid)
    if not os.path.isdir('/proc/self'):
        raise OSError('プロセスを調べられません')
    try:
        with open('/proc/%d/stat' % pid, encoding='utf-8',
                  errors='replace') as f:
            fields = f.read().rpartition(')')[2].split()
    except FileNotFoundError:
        return None
    return None if fields[0] == 'Z' else fields[19]


def process_tag():
    """この Studio を、番号の使い回しと取り違えずに指す文字列。"""
    try:
        return '%d:%s' % (os.getpid(), _created(os.getpid()))
    except (OSError, IndexError):
        return ''


def process_gone(tag):
    """その Studio が確かに終わっているか。調べられなければ False。"""
    pid, _, created = str(tag or '').partition(':')
    if not pid.isdigit() or not created or created == 'None':
        return False
    try:
        return _created(int(pid)) != created
    except (OSError, IndexError):
        return False


def booted_at():
    """PCを起動した時刻。調べられなければ None。"""
    try:
        if os.name == 'nt':
            import ctypes
            tick = ctypes.WinDLL('kernel32').GetTickCount64
            tick.restype = ctypes.c_ulonglong
            return time.time() - tick() / 1000
        with open('/proc/uptime', encoding='ascii') as f:
            return time.time() - float(f.read().split()[0])
    except (OSError, ValueError, AttributeError):
        return None
