"""Short-lived 8-digit login codes for signing a phone into the remote Web UI.

The relay (mcp_gateway.py) issues a fresh random code each time a signed-in browser asks
for one, keeps it only in memory, and accepts it once within TTL seconds. The home-PC
Studio page asks the relay for a code through the public URL, so every code lives in one
place. Restarting the relay discards all codes.
"""
import re
import secrets
import time
import unicodedata

# 役割: スマホ等を遠隔Web UIへログインさせる短命8桁コードの発行・照合。
# コードはメモリ内のみ・5分・使い切りで、中継再起動で全て消える(安全側)。
# 同時有効数の上限は、総当たりの当たり確率を抑えるためのもの。
TTL = 300
DIGITS = 8
MAX_LIVE = 10
CODE = re.compile(r'\d{%d}' % DIGITS, re.ASCII)


# 全角数字や空白・ハイフン混じりの入力を吸収する。スマホ入力の揺れで弾かないため。
def normalize(text):
    """Fold full-width digits and drop spaces/hyphens: "１２３４ ５６７８" -> "12345678"."""
    return re.sub(r'[\s-]', '', unicodedata.normalize('NFKC', text))


# 有効コードの台帳。発行は暗号学的乱数(secrets)を使い、予測可能な連番等にはしない。
class CodeBook:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.live = {}  # code -> unix time it expires

    def _prune(self, now):
        for code in [c for c, until in self.live.items() if until <= now]:
            del self.live[code]

    # 新規発行。古いコードは期限まで有効なまま残し、上限超過時は最も古いものから落とす。
    def issue(self):
        """Return (code, expires). Older codes stay valid until they expire; at most MAX_LIVE are kept."""
        now = self.clock()
        self._prune(now)
        while len(self.live) >= MAX_LIVE:
            del self.live[min(self.live, key=self.live.get)]
        code = str(secrets.randbelow(10 ** DIGITS)).zfill(DIGITS)
        while code in self.live:
            code = str(secrets.randbelow(10 ** DIGITS)).zfill(DIGITS)
        self.live[code] = int(now) + TTL
        return code, self.live[code]

    # 照合は成功・失敗にかかわらず期限切れを掃除し、成功したコードは即座に消費する(再利用不可)。
    def redeem(self, code):
        """True once for a live code; the code is then gone."""
        self._prune(self.clock())
        return CODE.fullmatch(code or '') is not None and self.live.pop(code, None) is not None
