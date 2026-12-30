# -*- coding: utf-8 -*-
"""いま受け付けている依頼が、どの「作業」の分かを伝える（§113、設計ID AD-02）。

受付（works.py）が印を付け、ジョブや委任の記録を作る側は、作った番号だけを
知らせる。作業の外で始まったものでは何もしない。

背景で続く処理も印を引き継ぐが、1つの受付が結び付けるのは最初の1件だけ。
委任の中で動く調査コマンドや、開発計画が後から始めるジョブを、同じ受付の分と
数えないため。
"""
from contextlib import contextmanager
from contextvars import ContextVar

_step = ContextVar('localai_work_step', default=None)


@contextmanager
def use(step):
    token = _step.set(step)
    try:
        yield step
    finally:
        _step.reset(token)


def created(kind, item_id):
    """記録ができたことを知らせる。種類が違うものは、この受付の分ではない。"""
    step = _step.get()
    if step is not None and step.kind == kind:
        step.bind(item_id)


def time_limit(kind):
    """作業の残り時間で短くなった上限（秒）。短くなっていなければ None。"""
    step = _step.get()
    if step is None or step.kind != kind or step.item_id is not None:
        return None
    return step.limit if step.shortened else None
