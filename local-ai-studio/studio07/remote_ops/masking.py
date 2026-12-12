"""秘密マスクとログ整形。

役割: ログ・監査・結果へ秘密らしき文字列を残さない最終防衛線と、
ログの長さ制限、内容ハッシュ計算。呼び出し側がマスクし忘れても
結果生成時点で効くよう、models / audit から必ず通す前提の部品。
"""
import hashlib
import re

from .protocol import MAX_LOG_CHARS

# --- 秘密マスク ------------------------------------------------------------
# ログ・監査・結果に鍵値らしき文字列を残さないための最終防衛線。
_SECRET_PATTERNS = [
    # PEM private key blocks
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----',
                re.S), '<redacted-private-key>'),
    # Authorization headers / bearer tokens
    (re.compile(r'(?i)\b(authorization\s*[:=]\s*)(?:bearer|basic|token)\s+\S+'),
     r'\1<redacted>'),
    (re.compile(r'(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}'), 'Bearer <redacted>'),
    # key=value / key: value for secret-looking keys
    (re.compile(r'(?i)\b(api[-_]?key|access[-_]?token|auth[-_]?token|token|secret|'
                r'password|passwd|credential|private[-_]?key)\b(\s*[:=]\s*)'
                r'("[^"]*"|\'[^\']*\'|\S+)'),
     r'\1\2<redacted>'),
    # Well-known token shapes
    (re.compile(r'\bsk-[A-Za-z0-9_-]{16,}\b'), '<redacted>'),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), '<redacted>'),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), '<redacted>'),
    (re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'), '<redacted>'),
]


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
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def truncate_log(text, limit=MAX_LOG_CHARS):
    """Return (masked, capped log text, truncated flag). Keeps the tail."""
    masked = mask_secrets(text or '')
    if len(masked) <= limit:
        return masked, False
    return masked[-limit:], True


def sha256_text(text):
    return hashlib.sha256(str(text).encode('utf-8')).hexdigest()
