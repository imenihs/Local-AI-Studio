# -*- coding: utf-8 -*-
"""通信の番号（自律作業設計 §7.4・§106、設計ID AD-02）。

中継や頼んだ側が待ちきれずに切れたとき、始まった作業を後から探せるように、
1つの要求に1つの番号を付け、その要求で作った記録に同じ番号を残す。

- 番号は追跡のためだけに使う。認証・許可・重複の判定には使わない。
- 番号は中継か Studio が決める。中継は外から来た番号を渡さない。
- 背景で続く処理は contextvars を引き継ぐので、始めた要求の番号になる。
"""
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

HEADER = 'X-Request-Id'
FIELD = 'http_request_id'   # 記録に残す名前。重複防止の client_request_id とは別のもの
_FORM = re.compile(r'[0-9a-f]{16}')
_current = ContextVar('http_request_id', default=None)


def new_id():
    return uuid.uuid4().hex[:16]


def accept(value):
    """中継が付けた番号なら使い、形が違えば新しく決める。"""
    return value if value and _FORM.fullmatch(value) else new_id()


def current():
    return _current.get()


@contextmanager
def use(value):
    token = _current.set(value)
    try:
        yield value
    finally:
        _current.reset(token)


def stamp(record):
    """これから残す記録に番号を付ける。要求の外で作った記録には付けない。"""
    if current():
        record[FIELD] = current()
    return record
