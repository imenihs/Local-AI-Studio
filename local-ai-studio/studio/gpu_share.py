# -*- coding: utf-8 -*-
"""GPU を Ollama と他のアプリがどう分け合っているかの計測（設計ID I・§78）。

この GPU は画面表示・動画・3Dアプリと共有されるため、同じ要求でも生成
速度が大きく変わる。遅い推論の原因が Studio の設定か他アプリかを、後から
記録で区別できるようにする。読取専用で、何も止めず、割当も変えない。

- Windows の性能カウンタ（PDH）を開始時と終了時に1回ずつ採る。使用率は
  2点間の平均になるので、途中で何度も採る必要がない。
- 他アプリの名前は記録しない。委任の記録は外部のAIにも返るため、利用者が
  何を使っていたかを出さず、使われた機能の種類（3D・動画など）だけを残す。
- Windows 以外と計測に失敗した場合は None（未計測）。0 とは表示しない。
"""
import ctypes
import os
import re
import threading
from ctypes import wintypes

_OLLAMA = {'ollama.exe', 'llama-server.exe', 'ollama_llama_server.exe'}
_ENGINE = re.compile(r'pid_(\d+)_luid_(\w+?_\w+?)_phys_(\d+)_eng_(\d+)'
                     r'_engtype_(.*)$')
_MEMORY = re.compile(r'pid_(\d+)_luid_')
_FMT_DOUBLE, _FMT_LARGE, _FMT_NOCAP = 0x200, 0x400, 0x8000


class _Union(ctypes.Union):
    _fields_ = [('double', ctypes.c_double), ('large', ctypes.c_longlong)]


class _Value(ctypes.Structure):
    _fields_ = [('status', wintypes.DWORD), ('value', _Union)]


class _Item(ctypes.Structure):
    _fields_ = [('name', wintypes.LPWSTR), ('value', _Value)]


def _process_name(pid):
    """プロセスの実行ファイル名。既に終わっている・見えない場合は None。"""
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    handle = k.OpenProcess(0x1000, False, int(pid))  # 限定情報の照会だけ
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        text = ctypes.create_unicode_buffer(size.value)
        if not k.QueryFullProcessImageNameW(
                wintypes.HANDLE(handle), 0, text, ctypes.byref(size)):
            return None
        return os.path.basename(text.value).lower()
    finally:
        k.CloseHandle(wintypes.HANDLE(handle))


class _Query:
    """PDH の1カウンタを採取する小さな包み。"""

    def __init__(self, path):
        self._pdh = ctypes.WinDLL('pdh')
        self._query, self._counter = wintypes.HANDLE(), wintypes.HANDLE()
        self._check(self._pdh.PdhOpenQueryW(
            None, 0, ctypes.byref(self._query)))
        try:
            self._check(self._pdh.PdhAddEnglishCounterW(
                self._query, path, 0, ctypes.byref(self._counter)))
            self.collect()
        except OSError:
            self.close()
            raise

    @staticmethod
    def _check(code):
        if code & 0xffffffff:
            raise OSError('PDH 0x%08x' % (code & 0xffffffff))

    def collect(self):
        self._check(self._pdh.PdhCollectQueryData(self._query))

    def items(self, fmt, field):
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        call = self._pdh.PdhGetFormattedCounterArrayW
        call(self._counter, fmt, ctypes.byref(size), ctypes.byref(count),
             None)
        buffer = ctypes.create_string_buffer(size.value or 1)
        self._check(call(self._counter, fmt, ctypes.byref(size),
                         ctypes.byref(count), buffer))
        rows = ctypes.cast(buffer, ctypes.POINTER(_Item))
        # status 0/1 だけが有効値。途中で消えたプロセス等は数えない。
        return [(rows[i].name, getattr(rows[i].value.value, field))
                for i in range(count.value) if rows[i].value.status in (0, 1)]

    def close(self):
        if self._query:
            self._pdh.PdhCloseQuery(self._query)
            self._query = None


def summarize_engines(items, is_ollama):
    """（計測名, 使用率）の列を、Ollama とそれ以外に分けてまとめる。

    同じ機能（3D・Compute 等）が複数のエンジンに分かれるため、エンジン
    ごとにプロセスを合計し、機能ごとには最も使われたエンジンの値を採る。
    Ollama が使っている GPU があれば、その GPU だけを対象にする。
    """
    engines, ollama_gpus = {}, set()
    for name, percent in items:
        m = _ENGINE.match(name)
        if not m:
            continue
        gpu, mine = (m[2], m[3]), is_ollama(m[1])
        if mine:
            ollama_gpus.add(gpu)
        key = (gpu, m[4], m[5], mine)
        engines[key] = engines.get(key, 0.0) + percent
    best = {True: {}, False: {}}
    for (gpu, _engine, kind, mine), percent in engines.items():
        if ollama_gpus and gpu not in ollama_gpus:
            continue
        best[mine][kind] = max(best[mine].get(kind, 0.0), percent)

    def shown(values):
        return {k: round(v, 1) for k, v in sorted(
            values.items(), key=lambda x: -x[1]) if v >= 1.0}
    # 読込中に始まった推論プロセスは開始時の値が無く、使用率を出せない。
    return {'ollama_percent': shown(best[True]) if ollama_gpus else None,
            'others_percent': shown(best[False])}


def _ollama_checker():
    names = {}

    def check(pid):
        if pid not in names:
            names[pid] = _process_name(pid) in _OLLAMA
        return names[pid]
    return check


class GpuShare:
    """1回の推論の間の GPU の分け合いを測る。開始は推論を待たせない。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._query, self._closed = None, False
        if os.name == 'nt':
            # カウンタの準備は最初だけ1秒近くかかるため、別スレッドで行う。
            threading.Thread(target=self._open, daemon=True).start()

    def _open(self):
        try:
            query = _Query(r'\GPU Engine(*)\Utilization Percentage')
        except OSError:
            return
        with self._lock:
            if self._closed:
                query.close()
            else:
                self._query = query

    def finish(self):
        """開始からの平均使用率を返す。準備前に終わった場合は None。"""
        with self._lock:
            self._closed = True
            query, self._query = self._query, None
        if query is None:
            return None
        try:
            query.collect()
            return summarize_engines(
                query.items(_FMT_DOUBLE | _FMT_NOCAP, 'double'),
                _ollama_checker())
        except OSError:
            return None
        finally:
            query.close()

    def __del__(self):
        # 記録されずに捨てられた試行でも、カウンタを開いたままにしない。
        if self._query is not None:
            self._query.close()


def ollama_vram_mib():
    """Ollama のプロセスが使っている専用 VRAM（MiB）。未計測は None。"""
    if os.name != 'nt':
        return None
    try:
        query = _Query(r'\GPU Process Memory(*)\Dedicated Usage')
    except OSError:
        return None
    try:
        check, total = _ollama_checker(), 0
        for name, used in query.items(_FMT_LARGE, 'large'):
            m = _MEMORY.match(name)
            if m and check(m[1]):
                total += used
        return round(total / 1048576)
    except OSError:
        return None
    finally:
        query.close()
