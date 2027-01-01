"""秘密ファイルの判定・秘密を伏せる処理・言葉の検索。Studio と対象PC側で、この1つを使う。

- この PC: 読み取り・候補・試験用の写し・git・SSH・tools/run_logged.py が import する。
- SSH: studio/remote_agent/script.py が、このファイルの中身をつないで送る。
- 常駐エージェント: studio/agent_bundle.py が zipapp に入れる。

別々に持つと、片方だけが伏せる鍵の形や、片方だけが写す鍵のファイルができる。対象PCで動くので、標準
ライブラリだけを使い、ほかの自作モジュールを import しない。
"""
import re
from pathlib import PurePosixPath

# 秘密ファイルの判定（実行能力設計 §126）。依存物や実行時データなど、秘密では
# ないが扱わないものは、使う側がこの判定に足す。
_SECRET_DIRS = {'.git', '.ssh', '.aws', '.gnupg', 'secret', 'secrets',
                'credential', 'credentials'}
_SECRET_FILES = {'api-key.txt', 'config.local.json', 'start.local.bat',
                 '.netrc', '.npmrc', '.pypirc', '.pgpass', '.htpasswd',
                 '.git-credentials'}
_SECRET_SUFFIXES = ('.pem', '.key', '.pfx', '.p12', '.ppk', '.jks',
                    '.keystore', '.db', '.sqlite', '.sqlite3', '.sqlite3-wal',
                    '.sqlite3-shm', '.sqlite3-journal', '.local.json')
_KEY_FILE = re.compile(r'^id_(rsa|dsa|ecdsa|ed25519)(\.|$)')
# 名前に秘密らしい語があっても、プログラムのソースなら普通のファイルが多い。
_SOURCE_SUFFIXES = {'.py', '.js', '.jsx', '.ts', '.tsx', '.vue', '.svelte',
                    '.html', '.css', '.scss', '.c', '.h', '.cpp', '.hpp',
                    '.cs', '.java', '.kt', '.swift', '.go', '.rs', '.rb',
                    '.erb', '.php', '.twig', '.razor', '.pl', '.lua', '.sql'}
_NAME_WORD = re.compile(r'secret|credential|passw(?:or)?d|api[-_]?key|'
                        r'private[-_]?key|(?<![a-z])tokens?(?![a-z])')
# secrets.py や wifi_credentials.h は、本物の値を書いておく置き場に使われる。
_HOLDER = re.compile(r'(?:^|[._-])(?:secret|credential)s?$')
# 秘密らしい名前へ、引用符で囲んだ値を直接入れている行。
_INLINE_VALUE = re.compile(
    r'(?:passw(?:or)?d|passphrase|_pass\b|pwd|secret|token|credential|'
    r'api[-_]?key|private[-_]?key)\w*["\']?\s*(?:\[\w*\])?\s*'
    r'(?:=>|:=|[:=]|\s)\s*(["\'])([A-Za-z0-9+/=_.!@#$%^&*~-]{8,})\1', re.I)
_PLACEHOLDER = re.compile(
    r'passw|secret|token|test|example|sample|dummy|change|your|xxxx', re.I)


def is_secret_path(path):
    """中身を見ずに、名前だけで秘密と決めるファイルか。"""
    p = PurePosixPath(str(path).replace('\\', '/'))
    name = p.name.lower()
    if (any(part.lower() in _SECRET_DIRS for part in p.parts)
            or name in _SECRET_FILES or name.endswith(_SECRET_SUFFIXES)
            or name.startswith(('.env', 'config.local.json'))
            or _KEY_FILE.match(name)):
        return True
    if not _NAME_WORD.search(name):
        return False
    return (p.suffix.lower() not in _SOURCE_SUFFIXES
            or bool(_HOLDER.search(name.split('.')[0])))


def may_hold_secret(path):
    """名前だけでは決められず、読ませる前に中身も見るファイルか。"""
    return bool(_NAME_WORD.search(PurePosixPath(str(path)).name.lower()))


def inline_secret_line(path, text):
    """値が直接書かれた最初の行の番号。無いか、見なくてよい名前なら 0。"""
    if not may_hold_secret(path):
        return 0
    for number, line in enumerate(str(text).splitlines(), 1):
        if 'PRIVATE KEY-----' in line or any(
                p.search(line) for p in _KEY_SHAPES):
            return number
        for _, value in _INLINE_VALUE.findall(line):
            if (re.search(r'\d', value) and re.search(r'[A-Za-z]', value)
                    and not _PLACEHOLDER.search(value)):
                return number
    return 0


INLINE_SECRET = ('この名前のファイルは、%d行目に鍵やパスワードらしい値が'
                 '直接書かれているため読めません')

_KEY_SHAPES = [
    re.compile(r'\bsk-[A-Za-z0-9_-]{16,}\b'),
    re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'),
    re.compile(r'\bAKIA[0-9A-Z]{16}\b'),
    re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'),
]

_SECRET_WORDS = (r'(?:api[-_]?key|access[-_]?token|auth[-_]?token|token|secret|'
                 r'password|passwd|credential|private[-_]?key)')
_SECRET_PATTERNS = [
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?'
                r'-----END [A-Z ]*PRIVATE KEY-----', re.S),
     '<redacted-private-key>'),
    (re.compile(r'(?i)\b(authorization\s*[:=]\s*)'
                r'(?:bearer|basic|token)\s+\S+'), r'\1<redacted>'),
    (re.compile(r'(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}'),
     'Bearer <redacted>'),
    # --api-key 値 / --auth-token=値。--token-limit のような別の名前は残す。
    (re.compile(r'(?i)(--(?:\w+-)*' + _SECRET_WORDS + r'(?:=|\s+))'
                r'(?!-)("[^"]*"|\'[^\']*\'|\S+)'), r'\1<redacted>'),
    # 名前=値 / 名前: 値。URL の ?token=値&next=… は、次の項目の手前まで。
    (re.compile(r'(?i)\b(' + _SECRET_WORDS + r')\b(\s*[:=]\s*)'
                r'("[^"]*"|\'[^\']*\'|(?:(?!&[\w.-]+=)\S)+)'),
     r'\1\2<redacted>'),
    # 形で分かる鍵。
    *((shape, '<redacted>') for shape in _KEY_SHAPES),
]


def mask_secrets(text):
    """秘密らしき文字列を伏せる。完全な検出ではなく、最後の守り。

    コミットSHA と SHA-256 は、対象を確かめるのに使うので残す。
    """
    out = str(text or '')
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def search_lines(files, terms, offset, limit, mask):
    """(見せる分, 全部の件数)。files は (名前, 行の並び) を順に返すもの。

    名前の順に返すと、よくある言葉では先頭のファイルだけで一杯になり、
    目当ての行が出てこない。次の順に並べる。
    1. その行にある言葉の重さの合計。少ししか出ない言葉ほど重い
    2. 1つのファイルからは1行ずつ（どのファイルにあるかが先に分かる）
    3. そのファイルにある言葉の重さの合計
    """
    hits, lines_with = [], dict.fromkeys(terms, 0)
    for name, lines in files:
        for number, line in enumerate(lines, 1):
            here = [t for t in lines_with if t in line]
            if here:
                hits.append((name, number, here, line))
                for t in here:
                    lines_with[t] += 1
    in_file = {}
    for name, _, here, _ in hits:
        in_file.setdefault(name, set()).update(here)

    def weight(found):
        return round(sum(1 / lines_with[t] for t in found), 9)

    ranked, order = [], {}
    for name, number, here, line in hits:
        value = weight(here)
        nth = order[name, value] = order.get((name, value), -1) + 1
        ranked.append((-value, nth, -weight(in_file[name]), name, number,
                       here, line))
    ranked.sort(key=lambda r: r[:5])
    shown = []
    for *_, name, number, here, line in ranked[offset:offset + limit]:
        # 行の途中で切ってから伏せると、鍵の前半が欠けて見分けられない。
        # 行全体を伏せてから、長い行は言葉のある所を切り出す。
        line = mask(line)
        at = [line.find(t) for t in here if t in line]
        start = max(0, min(at) - 60) if at else 0
        shown.append({"path": name, "line": number,
                      "excerpt": line[start:start + 200].strip()})
    return shown, len(ranked)
