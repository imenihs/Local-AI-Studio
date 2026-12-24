# -*- coding: utf-8 -*-
"""独立ガードの写しが、今の本体と同じかを知らせる（実行能力設計 §4.1、A-02）。

写しは、Studio が起動できなくなったときに反映を元に戻すための道具で、
本体の外（localai-supervisor）に置く。本体の不具合まで写すと別に置く
意味が無くなるので、自動では更新しない。人がボタンを押したときだけ写す。
"""
import hashlib
import os
import uuid
from pathlib import Path

from fastapi import HTTPException, Request

NAME = 'release_guard.py'
PREVIOUS = 'release_guard.previous.py'


def _paths(base):
    base = Path(base).resolve()
    return base / NAME, base.parent / 'localai-supervisor' / NAME


def _digest(raw):
    # 改行の違いだけでは「違う」としない。Git の設定で変わるため。
    return hashlib.sha256(raw.replace(b'\r\n', b'\n')).hexdigest()


def guard_state(base):
    """state は same / different / missing / unreadable。中身は返さない。"""
    source, copy = _paths(base)
    try:
        digest = _digest(source.read_bytes())
        if not copy.exists():
            return {'state': 'missing', 'digest': digest}
        same = _digest(copy.read_bytes()) == digest
    except OSError:
        return {'state': 'unreadable', 'digest': None}
    return {'state': 'same' if same else 'different', 'digest': digest}


def update_copy(base, digest):
    """画面で見た時点の本体を写す。前の写しは1つ残す。"""
    source, copy = _paths(base)
    raw = source.read_bytes()
    if _digest(raw) != digest:
        raise ValueError('本体の release_guard.py が、表示した後に変わりました。'
                         'ページを読み込み直してください')
    # 壊れた本体を写すと、起動できないときの道具まで失う。
    try:
        compile(raw, NAME, 'exec')
    except (SyntaxError, ValueError):
        raise ValueError('本体の release_guard.py に構文の誤りがあるため、'
                         '写していません') from None
    copy.parent.mkdir(exist_ok=True)
    for name, data in ([(PREVIOUS, copy.read_bytes())]
                       if copy.exists() else []) + [(NAME, raw)]:
        temp = copy.with_name('.%s.%s.tmp' % (name, uuid.uuid4().hex))
        try:
            temp.write_bytes(data)
            os.replace(temp, copy.with_name(name))
        finally:
            temp.unlink(missing_ok=True)
    return guard_state(base)


def install_guard_copy(app, base, gate, audit):
    """gate は設定変更と同じ相手だけを通す。audit は設定の監査へ残す。"""
    @app.get('/api/v1/dev/release-guard')
    def release_guard_state(request: Request):
        gate(request)
        return guard_state(base)

    @app.post('/api/v1/dev/release-guard/copy')
    def release_guard_copy(p: dict, request: Request):
        gate(request)
        if p.get('confirm') is not True:
            raise HTTPException(400, '確認（confirm=true）が必要です')
        try:
            result = update_copy(base, p.get('digest'))
        except ValueError as e:
            raise HTTPException(409, str(e))
        except OSError as e:
            raise HTTPException(500, '写しのファイルへ書けませんでした: '
                                + type(e).__name__)
        audit(request)
        return result
