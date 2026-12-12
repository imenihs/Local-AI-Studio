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

TTL = 300
DIGITS = 8
MAX_LIVE = 10
CODE = re.compile(r'\d{%d}' % DIGITS, re.ASCII)


def normalize(text):
    """Fold full-width digits and drop spaces/hyphens: "１２３４ ５６７８" -> "12345678"."""
    return re.sub(r'[\s-]', '', unicodedata.normalize('NFKC', text))


class CodeBook:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.live = {}  # code -> unix time it expires

    def _prune(self, now):
        for code in [c for c, until in self.live.items() if until <= now]:
            del self.live[code]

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

    def redeem(self, code):
        """True once for a live code; the code is then gone."""
        self._prune(self.clock())
        return CODE.fullmatch(code or '') is not None and self.live.pop(code, None) is not None
