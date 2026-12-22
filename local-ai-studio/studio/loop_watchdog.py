"""イベントループの停止を検出し、停止中の全スレッドのスタックを記録する監視。

設計理由（2026-12-21 調査、設計ドラフト「MCP無応答の根本原因調査」手順1・2）:
- 12-19〜12-20 に4回、Studio 本体が HTTP に一切応答しなくなった。中継（ゲート
  ウェイ）は生きて 504 を返し続け、Studio から Ollama への毎分の状態確認も
  止まっていた。GPU 待ちではなく、本体のイベントループが止まっていたと
  推定されるが、どの処理で止まったかを示す記録が無かった。
- 当時は MCP の同期ツールがループのスレッド上で直接動き、1つが戻らないだけで
  health・状態確認・取消まで全部止まった（0.34.71 で実行枠 tool_lanes.py へ
  移した）。ループ自体が止まる場合に備え、監視は続ける。止まった瞬間の各
  スレッドのスタックがあれば、原因の行を推測なしに特定できる。

仕組み:
- ループ上の心拍タスクが一定間隔で時刻を更新する。
- 別スレッドの監視役が心拍の遅れを見て、しきい値を超えたら全スレッドの
  スタックと実行中の MCP ツール（名前と経過秒）をログへ書く。停止が続く
  間は間隔を空けて再記録し、回数に上限を置く。復帰したら停止秒数を書く。
- 監視役はループと独立したスレッドなので、ループが止まっていても書ける。

記録するのはソースの位置・関数名・コード行とツール名だけで、引数・本文・
鍵は書かない。ログは runtime/logs/loop-stall-YYYY-MM-DD.log に追記し、
保持日数を過ぎたものは起動時に消す。
"""
import asyncio
import itertools
import re
import sys
import threading
import time
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

# 状態確認（/api/status 等）は通常 1 秒未満で返る。5 秒止まれば利用者から
# 見て明らかに応答が遅く、正規の処理でもループ上で 5 秒動くこと自体が
# 他の全要求を止める不具合なので、記録対象とする。
STALL_THRESHOLD_SECONDS = 5.0
HEARTBEAT_SECONDS = 1.0
# 停止が続く間の再記録間隔と上限。数時間止まっても数十 KB に収める。
REPEAT_SECONDS = 60.0
MAX_DUMPS_PER_STALL = 10
# 停止しきい値以上かかったツール呼び出しは、停止に至らなくても記録する
# （await 中の長い委任も含む。予兆と所要時間の把握のため）。
RETENTION_DAYS = 14
MAX_DUMP_CHARS = 200_000
_NAME = 'loop-stall'
_DATE_RE = re.compile(r'-(\d{4}-\d{2}-\d{2})\.log$')


def _stamp(moment=None):
    return (moment or datetime.now().astimezone()).isoformat(timespec='seconds')


class LoopWatchdog:
    """イベントループの停止検出器。start() でループと監視スレッドを結び付ける。"""

    def __init__(self, log_dir=None, threshold=STALL_THRESHOLD_SECONDS,
                 heartbeat=HEARTBEAT_SECONDS, repeat=REPEAT_SECONDS,
                 max_dumps=MAX_DUMPS_PER_STALL, clock=time.monotonic):
        self.log_dir = Path(log_dir) if log_dir else None
        self.threshold = threshold
        self.heartbeat = heartbeat
        self.repeat = repeat
        self.max_dumps = max_dumps
        self.clock = clock
        self._beat = clock()
        self._loop_thread_id = None
        self._task = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._calls = {}  # token -> (kind, name, started)
        self._ids = itertools.count(1)
        # 停止中の状態（監視スレッドだけが触る）
        self._stalled_since = None
        self._dumps = 0
        self._last_dump = None

    # --- 実行中ツールの追跡 ---------------------------------------------------
    def begin(self, kind, name):
        """処理の開始を登録し、end() に渡す識別子を返す。"""
        token = next(self._ids)
        with self._lock:
            self._calls[token] = (kind, str(name), self.clock())
        return token

    def end(self, token, outcome='ok'):
        """処理の終了を登録する。しきい値以上かかったものはログに残す。"""
        with self._lock:
            entry = self._calls.pop(token, None)
        if entry is None:
            return
        kind, name, started = entry
        elapsed = self.clock() - started
        if elapsed >= self.threshold:
            self._write(f'[slow] {kind} {name} {elapsed:.1f}s outcome={outcome}')

    def note(self, text):
        """実行枠（tool_lanes）の応答なし等を同じログへ残す。"""
        self._write(text)

    def in_flight(self):
        now = self.clock()
        with self._lock:
            return [(kind, name, now - started)
                    for kind, name, started in self._calls.values()]

    # --- 起動・停止 ------------------------------------------------------------
    def start(self, loop=None):
        """現在のループに心拍タスクを置き、監視スレッドを起動する。"""
        loop = loop or asyncio.get_running_loop()
        # 同じプロセスで再起動された場合（テスト等）、前の監視役は止める。
        self._stop.set()
        if self._task:
            self._task.cancel()
        self._stop = threading.Event()
        self._loop_thread_id = threading.get_ident()
        self._beat = self.clock()
        self._stalled_since = None
        self._task = loop.create_task(self._heartbeat())
        self._thread = threading.Thread(target=self._watch, args=(self._stop,),
                                        name='loop-watchdog', daemon=True)
        self._thread.start()
        self._prune()

    async def stop(self):
        self._stop.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._thread:
            await asyncio.to_thread(self._thread.join, 5)
            self._thread = None

    async def _heartbeat(self):
        while True:
            self._beat = self.clock()
            await asyncio.sleep(self.heartbeat)

    def _watch(self, stop):
        while not stop.wait(self.heartbeat):
            self.check()

    # --- 判定（テストから直接呼べるよう分けている） -------------------------
    def check(self):
        """心拍の遅れを判定し、停止の開始・継続・復帰を記録する。"""
        now = self.clock()
        lag = now - self._beat
        if lag >= self.threshold:
            if self._stalled_since is None:
                self._stalled_since = self._beat
                self._dumps = 0
                self._last_dump = None
            due = self._last_dump is None or now - self._last_dump >= self.repeat
            if due and self._dumps < self.max_dumps:
                self._dumps += 1
                self._last_dump = now
                self._write(self._dump(lag))
            return True
        if self._stalled_since is not None:
            duration = now - self._stalled_since
            self._write(f'[recovered] event loop resumed after {duration:.1f}s '
                        f'(dumps={self._dumps})')
            self._stalled_since = None
        return False

    def _dump(self, lag):
        """停止中の全スレッドのスタックと実行中の処理を文字列にする。"""
        lines = [f'[stall] event loop has not run for {lag:.1f}s '
                 f'(dump {self._dumps}/{self.max_dumps})']
        calls = self.in_flight()
        if calls:
            lines.append('in-flight calls:')
            for kind, name, elapsed in sorted(calls, key=lambda c: -c[2]):
                lines.append(f'  {kind} {name} running {elapsed:.1f}s')
        else:
            lines.append('in-flight calls: none')
        names = {t.ident: t.name for t in threading.enumerate()}
        frames = sys._current_frames()
        # ループのスレッドを先頭に置く。止めている処理はここに出る。
        order = sorted(frames, key=lambda i: i != self._loop_thread_id)
        for ident in order:
            label = names.get(ident, '?')
            if ident == self._loop_thread_id:
                label += ' (event loop)'
            if self._thread is not None and ident == self._thread.ident:
                continue  # 監視スレッド自身は記録しない
            lines.append(f'--- thread {ident} {label}')
            lines.extend(l.rstrip('\n') for l in traceback.format_stack(frames[ident]))
        text = '\n'.join(lines)
        if len(text) > MAX_DUMP_CHARS:
            text = text[:MAX_DUMP_CHARS] + f'\n…<truncated {len(text) - MAX_DUMP_CHARS} chars>'
        return text

    # --- ログ ------------------------------------------------------------------
    def _path(self, day):
        return self.log_dir / f'{_NAME}-{day.isoformat()}.log'

    def _write(self, text):
        if self.log_dir is None:
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            moment = datetime.now().astimezone()
            with self._path(moment.date()).open('a', encoding='utf-8') as f:
                f.write(f'{_stamp(moment)} {text}\n')
        except OSError:
            pass  # 記録に失敗しても本体の処理は止めない

    def _prune(self, today=None):
        if self.log_dir is None or not self.log_dir.exists():
            return
        cutoff = (today or date.today()) - timedelta(days=RETENTION_DAYS - 1)
        for path in self.log_dir.glob(f'{_NAME}-*.log'):
            match = _DATE_RE.search(path.name)
            try:
                if match and date.fromisoformat(match.group(1)) < cutoff:
                    path.unlink()
            except (ValueError, OSError):
                pass


# アプリ全体で1つ。install() までは記録先が無く、begin/end は数えるだけ。
WATCHDOG = LoopWatchdog()


def install(app, log_dir):
    """FastAPI の起動・終了に監視を結び付ける。"""
    WATCHDOG.log_dir = Path(log_dir)

    @app.on_event('startup')
    async def _start_loop_watchdog():
        WATCHDOG.start()

    @app.on_event('shutdown')
    async def _stop_loop_watchdog():
        await WATCHDOG.stop()

    return WATCHDOG
