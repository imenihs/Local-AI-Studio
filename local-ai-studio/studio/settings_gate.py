# -*- coding: utf-8 -*-
"""設定を変えてよい要求かの判定（設計ID W-01、全体共通 §19）。

通すのは、admin ロールの個別ログインと、許可ネットワークからの直接接続
だけ。接続キーを持っていても、範囲の外や中継経由からは通さない。
同じ判定の写しを入口ごとに持つと付け忘れに気付けないため、ここに置く。
"""
from fastapi import HTTPException

from .remote_settings import SettingsError, require_allowed_client
from .user_auth import is_admin_session


def require_settings_access(request, config, what):
    """許可されない要求を403で止める。what は止めた操作の呼び名。"""
    # 主体はミドルウェアが認証済みのものだけを入れる。ヘッダーや Cookie を
    # ここで解釈し直さない（偽装できる面を増やさない）。
    principal = getattr(request.state, 'principal', None) or {}
    if is_admin_session(principal):
        return
    # 中継は送信元が localhost に見えるため、主体の種類で落とす。
    if principal.get('kind') in ('gateway_user', 'gateway_key'):
        raise HTTPException(
            403, what + 'は、許可ネットワークからの直接アクセス、'
                 'またはadminロールでログインした場合のみ許可されます')
    development = (config or {}).get('development')
    remote = development.get('remote') \
        if isinstance(development, dict) else None
    allowed = remote.get('config_allowed_networks') \
        if isinstance(remote, dict) else None
    try:
        require_allowed_client(
            request.client.host if request.client else None,
            request.headers, allowed)
    except SettingsError as exc:
        raise HTTPException(403, str(exc)) from None
