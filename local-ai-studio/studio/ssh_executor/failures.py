"""ssh stderr の失敗分類。

役割: ホスト鍵不一致・認証失敗・到達不能などを、結果に残せる
エラー種別と理由へ写像する。分類できない失敗を成功扱いにしない
前提で、呼び出し側（invocation.parse_outcome）が既定種別を決める。
"""
from ..remote_ops import ErrorKind

# ssh stderr の分類表（小文字部分一致）。ホスト鍵不一致・認証失敗は auth、
# 接続拒否・名前解決・到達不能は unreachable とし、理由を結果に残す。
_SSH_FAILURE_PATTERNS = (
    (('remote host identification has changed',),
     ErrorKind.AUTH, 'host key mismatch (remote host identification changed)'),
    (('host key verification failed', 'no matching host key',
      'host key for ', 'offending key in'),
     ErrorKind.AUTH, 'host key verification failed'),
    (('permission denied', 'no supported authentication',
      'too many authentication failures', 'sign_and_send_pubkey',
      'bad permissions', 'unprotected private key file',
      'load key', 'invalid format'),
     ErrorKind.AUTH, 'authentication failed'),
    (('could not resolve hostname', 'name or service not known',
      'temporary failure in name resolution', 'nodename nor servname'),
     ErrorKind.UNREACHABLE, 'hostname resolution failed'),
    (('connection refused',), ErrorKind.UNREACHABLE, 'connection refused'),
    (('network is unreachable', 'no route to host'),
     ErrorKind.UNREACHABLE, 'host unreachable'),
    (('connection timed out', 'operation timed out', 'timed out'),
     ErrorKind.UNREACHABLE, 'connection timed out'),
    (('connection reset', 'connection closed', 'kex_exchange_identification',
      'banner exchange', 'broken pipe'),
     ErrorKind.UNREACHABLE, 'connection lost'),
)


def classify_ssh_failure(stderr):
    """Return (ErrorKind, reason) for known ssh stderr, else (None, None)."""
    lowered = (stderr or '').lower()
    for needles, kind, reason in _SSH_FAILURE_PATTERNS:
        if any(needle in lowered for needle in needles):
            return kind, reason
    return None, None
