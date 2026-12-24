# -*- coding: utf-8 -*-
"""利用者の管理で使う例外。部品どうしの循環importを避けるために分ける。"""


class UserAuthError(ValueError):
    """ユーザ管理・認証入力に関する明示エラー（UI にそのまま表示する）。"""
