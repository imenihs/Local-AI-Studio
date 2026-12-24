# -*- coding: utf-8 -*-
"""ジョブの時間の上限を、GPUの順番待ちを除いて数える（自律作業設計 §5.1・§99）。

順番待ちを作業の時間に数えると、ほかの推論が長いだけで、まだ何も生成して
いない工程が時間切れになる。待ちにも別の上限を置き、いつまでも残さない。
"""
import asyncio
import contextvars
import time

# 実行中のジョブの時計。モデルを呼ぶ所（Trace）が、待ちの始まりと終わりを知らせる。
current_clock = contextvars.ContextVar('localai_job_clock', default=None)
# 期限を見直す間隔。待ちが始まったことに、この秒数以内に気付く。
CHECK_SECONDS = 1.0


class GpuWaitTimeout(Exception):
    """GPUの順番待ちの合計が上限に達した。作業の時間切れとは分けて記録する。"""


class WorkClock:
    """経過時間を、作業と順番待ちに分ける。工程は直列なので、待ちは同時に1つ。"""

    def __init__(self, now=time.monotonic):
        self._now = now
        self._started = now()
        self._waited = 0.0
        self._since = None

    def wait_started(self):
        if self._since is None:
            self._since = self._now()

    def wait_finished(self):
        if self._since is not None:
            self._waited += self._now() - self._since
            self._since = None

    @property
    def waiting(self):
        return self._since is not None

    def waited(self):
        return self._waited + (
            self._now() - self._since if self.waiting else 0.0)

    def worked(self):
        return self._now() - self._started - self.waited()


async def within(work, clock, seconds, wait_seconds=None):
    """作業時間が seconds に達したら止める。待ち時間は数えない。

    asyncio.wait_for と同じく、時間切れは TimeoutError で知らせ、止めた処理が
    終わるまで待ってから戻る。wait_seconds は待ちの合計の上限。
    """
    began = clock.worked()
    task = asyncio.ensure_future(work)
    try:
        while True:
            left = seconds - (clock.worked() - began)
            if left <= 0:
                raise asyncio.TimeoutError
            if wait_seconds is not None:
                wait_left = wait_seconds - clock.waited()
                if clock.waiting and wait_left <= 0:
                    raise GpuWaitTimeout
                if clock.waiting:
                    left = min(left, wait_left)
            done, _ = await asyncio.wait({task},
                                         timeout=min(left, CHECK_SECONDS))
            if done:
                return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
            if not task.cancelled():
                task.exception()  # 止めた後の失敗は、時間切れの理由を変えない。
