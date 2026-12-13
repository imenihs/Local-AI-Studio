"""Temporary lockout after repeated wrong credentials, counted per sender.

A single shared counter let anyone on the internet lock everybody out with ten bad
attempts. Failures are now counted per client address, with a larger cap across all
senders so a spread-out guessing attempt still stops.
"""
import ipaddress
import time
from collections import deque

# 役割: 認証失敗の回数制限。送信元ごとに数えて一時停止し、1人の総当たりで全員が
# 締め出される事態を避ける。全体上限も併せ、分散した試行も止める。
WINDOW = 600
PER_SENDER = 10
TOTAL = 100


# 送信元の識別。プロキシが追記するX-Forwarded-Forの末尾はクライアントが偽装できないため
# それを採用する。IPv6は回線単位の/64で数え、アドレスを変えての回避を防ぐ。
def client_key(request):
    """The sender's address as seen by the reverse proxy.

    The relay only accepts connections from the proxy, and Apache mod_proxy appends the
    address it received the request from to X-Forwarded-For, so the last entry is the one
    the client cannot forge. Without the header, the direct peer address is used.
    IPv6 addresses count per /64, since one line usually owns a whole /64.
    """
    forwarded = request.headers.get('x-forwarded-for', '')
    address = forwarded.rsplit(',', 1)[-1].strip() or (request.client.host if request.client else '')
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address[:64]
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f'{ip}/64', strict=False))
    return str(ip)


# スライディングウィンドウ方式の失敗カウンタ。古い失敗は自動で数から外れる。
class FailureLimit:
    def __init__(self, per_sender=PER_SENDER, total=TOTAL, window=WINDOW, clock=time.time):
        self.per_sender = per_sender
        self.total = total
        self.window = window
        self.clock = clock
        self.recent = deque()  # (time, sender) for every failure inside the window
        self.counts = {}

    def _prune(self):
        cutoff = self.clock() - self.window
        while self.recent and self.recent[0][0] <= cutoff:
            _, sender = self.recent.popleft()
            self.counts[sender] -= 1
            if not self.counts[sender]:
                del self.counts[sender]

    # 送信元単位か全体のどちらかが上限に達していれば一時停止中とみなす。
    def locked(self, sender):
        self._prune()
        return len(self.recent) >= self.total or self.counts.get(sender, 0) >= self.per_sender

    # 失敗を記録する。成功時に消す仕組みは持たず、時間経過で自然に解ける設計。
    def record(self, sender):
        self._prune()
        self.recent.append((self.clock(), sender))
        self.counts[sender] = self.counts.get(sender, 0) + 1
