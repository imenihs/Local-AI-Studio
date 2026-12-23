# -*- coding: utf-8 -*-
"""同期ツールをイベントループの外で動かす実行枠（§73、設計ID I・T・AD）。

同期処理をループのスレッドで直接動かすと、1つが戻らないだけで状態確認や
取消を含む全要求が止まる（12-19〜12-20 に4回発生）。ここでは1回の呼び出し
ごとに専用スレッドを使い、戻らない処理の影響をその1件に留める。

- 枠は control（状態確認・取消・復旧）と work（それ以外）に分ける。work が
  戻らない処理で埋まっても、control は空いている。
- 枠が埋まっていても、流れていれば空くまで待つ。応答なしの処理だけで
  埋まっていたら、待っても空かないので、何が動いているかを付けて断る。
- 待ち時間の上限を過ぎたら「応答なし」として呼び出し側へ返す。スレッドは
  外から止められないので、処理は続いている可能性がある。終了や失敗とは
  扱わず、自動で再実行もしない。
- スレッドは daemon にする。戻らない処理があっても、本体の停止・再起動を
  妨げない。
"""
import asyncio
import contextvars
import functools
import itertools
import threading
import time
from contextlib import contextmanager

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from .loop_watchdog import WATCHDOG

# 枠は戻らない処理でスレッドが増え続けるのを防ぐためだけにある。work は
# Python 標準の ThreadPoolExecutor の上限（32）に合わせ、control は状態確認
# だけなのでその半分にする。
LANE_LIMITS = {'control': 16, 'work': 32}
# DB・ファイルだけの処理。正規に待つのはDBのロック待ち（1回10秒、
# storage.open_db）で、1回の呼び出しで続けて待つのは判定・本体・記録の
# 3回まで。これを超えたら正常な待ちでは説明できない。
LOCAL_SECONDS = 30
# git・SSH・GitHub など外部コマンドを動かす処理は、処理ごとの時間制限が別に
# ある。ここでは中継の上限（900秒、mcp_gateway）が先に切れて理由が失われる
# のを防ぐため、その手前で返す。
EXTERNAL_SECONDS = 870

_home_loop = contextvars.ContextVar('tool_lane_home_loop', default=None)


class LaneBusy(RuntimeError):
    """枠が埋まっていて開始しなかった。処理は実行していない。"""


class NoResponse(RuntimeError):
    """時間内に戻らなかった。処理は続いている可能性がある。"""


class ToolLanes:
    def __init__(self, limits=None, watchdog=WATCHDOG, clock=time.monotonic):
        self.limits = dict(limits or LANE_LIMITS)
        self.watchdog = watchdog
        self.clock = clock
        self._lock = threading.Lock()
        self._running = {}
        self._ids = itertools.count(1)

    def _enter(self, lane, name, last):
        """枠を1つ取る。埋まっていて待つ意味があるときは None。"""
        with self._lock:
            now = self.clock()
            mine = [row for row in self._running.values()
                    if row['lane'] == lane]
            if len(mine) < self.limits[lane]:
                token = next(self._ids)
                self._running[token] = {'lane': lane, 'name': name,
                                        'started': now, 'overdue': False}
                return token
            if not last and not all(row['overdue'] for row in mine):
                return None
            oldest = sorted(mine, key=lambda row: row['started'])[:3]
            raise LaneBusy(
                '実行枠（%s、%d件）が埋まっているため開始していません。'
                '実行中: %s' % (lane, self.limits[lane], '、'.join(
                    '%s %.0f秒' % (row['name'], now - row['started'])
                    for row in oldest)))

    async def _acquire(self, lane, name, limit):
        until = None if limit is None else self.clock() + limit
        while True:
            token = self._enter(
                lane, name, until is not None and self.clock() >= until)
            if token is not None:
                return token
            await asyncio.sleep(0.05)

    def _leave(self, token):
        with self._lock:
            row = self._running.pop(token)
        if row['overdue']:
            # 応答なしと返した処理が後から終わったことも残す。
            self.watchdog.note('[late] %s finished after %.1fs' % (
                row['name'], self.clock() - row['started']))

    def snapshot(self):
        """枠ごとの使用状況。戻らない処理を health から見えるようにする。"""
        with self._lock:
            now = self.clock()
            rows = [(row['lane'], row['name'], now - row['started'],
                     row['overdue']) for row in self._running.values()]
        out = {}
        for lane, limit in self.limits.items():
            mine = [row for row in rows if row[0] == lane]
            out[lane] = {
                'running': len(mine), 'limit': limit,
                'no_response': [
                    {'name': name, 'seconds': round(seconds)}
                    for _, name, seconds, overdue in mine if overdue]}
        return out

    async def run(self, lane, name, func, *args, limit=LOCAL_SECONDS,
                  **kwargs):
        """func を専用スレッドで動かして結果を返す。ループ上で呼ぶ。

        limit=None は、呼び出し側が待ち続けてよい背景処理に使う。
        """
        loop = asyncio.get_running_loop()
        context = contextvars.copy_context()
        context.run(_home_loop.set, loop)
        token = await self._acquire(lane, name, limit)
        done = loop.create_future()

        def settle(result, error):
            if done.done():
                return  # 呼び出し側が先に離れた
            if error is None:
                done.set_result(result)
            else:
                done.set_exception(error)

        def work():
            result = error = None
            try:
                result = context.run(func, *args, **kwargs)
            except StopIteration as e:
                error = RuntimeError('StopIteration: ' + str(e))
            except BaseException as e:
                error = e
            self._leave(token)
            try:
                loop.call_soon_threadsafe(settle, result, error)
            except RuntimeError:
                pass  # 本体が停止した後に終わった

        try:
            threading.Thread(target=work, daemon=True,
                             name='lane-%s-%s' % (lane, name)).start()
        except BaseException:
            self._leave(token)
            raise
        finished, _ = await asyncio.wait({done}, timeout=limit)
        if finished:
            return done.result()
        done.cancel()
        with self._lock:
            row = self._running.get(token)
            if row is not None:
                row['overdue'] = True
        self.watchdog.note('[no-response] %s %s did not return in %ds' % (
            lane, name, limit))
        raise NoResponse(
            '%s が%d秒以内に戻りませんでした。処理は続いている可能性が'
            'あります。変更を伴う操作は、対象の状態を確認してから'
            'やり直してください（自動では再実行していません）'
            % (name, limit))


LANES = ToolLanes()


def off_loop(lane, name, limit=LOCAL_SECONDS):
    """同期のREST処理を実行枠で動かす。引数の形（FastAPIの解析対象）は保つ。"""
    def wrap(func):
        @functools.wraps(func)
        async def handler(*args, **kwargs):
            # limit や name という引数を持つ処理もあるため、先に束ねる。
            return await LANES.run(
                lane, name, functools.partial(func, *args, **kwargs),
                limit=limit)
        return handler
    return wrap


def install(app):
    """実行枠の理由を、500ではなく理由の分かるHTTP応答にする。"""
    @app.exception_handler(LaneBusy)
    async def lane_busy(_request, error):
        return JSONResponse({'detail': str(error), 'code': 'LANE_BUSY'}, 503)

    @app.exception_handler(NoResponse)
    async def no_response(_request, error):
        return JSONResponse({'detail': str(error), 'code': 'NO_RESPONSE'},
                            504)


def refusal(error):
    """REST の処理が捕まえた例外を、返す例外に直す。

    枠の理由は入力の誤り（400）ではないので、install の応答へそのまま渡す。
    """
    if isinstance(error, (LaneBusy, NoResponse)):
        return error
    return HTTPException(400, str(error)[:1000])


@contextmanager
def admission(lock, what):
    """件数上限の確認と登録を、他の受付と重ねない。

    実行枠へ移す前は、ループ上で1件ずつ処理されることが上限を守っていた。
    前の受付が戻らないときは、DBのロック待ちと同じ10秒で断る。
    """
    if not lock.acquire(timeout=10):
        raise LaneBusy('先に受け付けた%sの登録が終わらないため、開始して'
                       'いません' % what)
    try:
        yield
    finally:
        lock.release()


# --- 実行枠のスレッドから、元のループへ頼む処理 -------------------------------
def _loops():
    """(今のスレッドで動いているループ, 呼び出し元のループ)。"""
    try:
        return asyncio.get_running_loop(), None
    except RuntimeError:
        return None, _home_loop.get()


def can_spawn():
    here, home = _loops()
    return here is not None or (home is not None and home.is_running())


def spawn(factory, register=None):
    """コルーチンのタスクを作る。スレッドからは元のループに作ってもらう。

    factory はコルーチンを返す関数。作れないときにコルーチンを作り捨てない
    ため、コルーチン自体は受け取らない。register は作成と同時にループ上で
    呼ぶ（実行中一覧への登録が、タスクの終了より後にならないように）。
    """
    def create():
        task = asyncio.get_running_loop().create_task(factory())
        if register is not None:
            register(task)
        return task
    here, home = _loops()
    if here is not None:
        return create()
    if home is None or not home.is_running():
        raise RuntimeError('no running event loop')
    ready, box = threading.Event(), {}

    def on_loop():
        try:
            box['task'] = create()
        except BaseException as e:
            box['error'] = e
        ready.set()
    home.call_soon_threadsafe(on_loop, context=contextvars.copy_context())
    ready.wait()
    if 'error' in box:
        raise box['error']
    return box['task']


def wait_on_loop(factory):
    """実行枠のスレッドから、元のループでコルーチンを動かし、終わるまで待つ。

    ループの上で呼ぶと、自分を待って止まるので断る。
    """
    here, home = _loops()
    if here is not None or home is None or not home.is_running():
        raise RuntimeError('wait_on_loop needs a lane thread')
    return asyncio.run_coroutine_threadsafe(factory(), home).result()


def cancel_task(task):
    """タスクの取消を通知する。asyncio のタスクは他スレッドから触れない。"""
    here, _ = _loops()
    if here is task.get_loop():
        task.cancel()
    else:
        try:
            task.get_loop().call_soon_threadsafe(task.cancel)
        except RuntimeError:
            pass  # ループが閉じていれば、タスクも動いていない
