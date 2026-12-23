# -*- coding: utf-8 -*-
"""ログイン失敗の回数制限（設計ID R: user_auth.pyから機能分割）。"""
import math
import time


class LoginLimiter:
    """ログイン失敗の回数制限（ユーザ名+送信元単位、全体上限付き）。

    failure_limit.py と同じ考え方だが、ユーザ名単位で数えることで
    他人のアカウントへの総当たりで本人が締め出される範囲を狭める。
    """

    def __init__(self, per_key=5, total=50, window=600, clock=time.time):
        self.per_key, self.total, self.window, self.clock = per_key, total, window, clock
        self.recent = []  # (時刻, キー) の失敗記録

    def _prune(self):
        cutoff = self.clock() - self.window
        self.recent = [item for item in self.recent if item[0] > cutoff]

    def locked(self, key):
        self._prune()
        return (len(self.recent) >= self.total
                or sum(1 for _, k in self.recent if k == key) >= self.per_key)

    def record(self, key):
        self._prune()
        self.recent.append((self.clock(), key))

    def retry_after(self, key):
        """制限が解けるまでの秒数（制限中でなければ0）。表示・Retry-After用。"""
        self._prune()
        now = self.clock()
        waits = []
        mine = sorted(t for t, k in self.recent if k == key)
        if len(mine) >= self.per_key:
            waits.append(mine[len(mine) - self.per_key] + self.window - now)
        if len(self.recent) >= self.total:
            everyone = sorted(t for t, _ in self.recent)
            waits.append(everyone[len(everyone) - self.total]
                         + self.window - now)
        return max(1, math.ceil(max(waits))) if waits else 0
