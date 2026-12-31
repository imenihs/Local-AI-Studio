"""秘密マスクとログ整形。

役割: ログ・監査・結果へ秘密らしき文字列を残さない最終防衛線と、
ログの長さ制限、内容ハッシュ計算。呼び出し側がマスクし忘れても
結果生成時点で効くよう、models / audit から必ず通す前提の部品。
"""
import hashlib

from agent.shared_text import mask_secrets as _mask

from .protocol import MAX_LOG_CHARS


def mask_secrets(text, extra_values=()):
    """Mask secret-looking strings. Extra exact values (known keys) first.

    Commit SHAs and SHA-256 hashes are intentionally left intact: they are
    the binding identifiers this protocol relies on, not secrets.
    """
    if not text:
        return text or ''
    out = str(text)
    for value in extra_values or ():
        if value and len(str(value)) >= 8:
            out = out.replace(str(value), '<redacted>')
    return _mask(out)


def truncate_log(text, limit=MAX_LOG_CHARS):
    """Return (masked, capped log text, truncated flag). Keeps the tail."""
    masked = mask_secrets(text or '')
    if len(masked) <= limit:
        return masked, False
    return masked[-limit:], True


def sha256_text(text):
    return hashlib.sha256(str(text).encode('utf-8')).hexdigest()
