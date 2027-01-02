# -*- coding: utf-8 -*-
"""言葉でWebを検索し、見つけたページの題名とURLを返す（§133、AD-01）。

検索サービスは DuckDuckGo の検索ページを使う。正式なAPIではないので、断られる
ことがある。ブラウザーのふりをして通り抜けることはせず、断られたと伝える。
ページの中身は、本人が書いたURLと同じ部品（web_sources）で読む。
"""
import asyncio
import re
import time
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx

from agent.shared_text import mask_secrets

from .capability_registry import authorize_operation
from .permission_status import effective_permission
from .web_sources import page_reading_allowed

PERMISSION = 'allow_web_search'
OPERATION = 'external.web_search'
SERVICE = 'https://html.duckduckgo.com/html/'
TIMEOUT_SECONDS = 10
MAX_WORDS_CHARS = 200
# 1回の検索で読むページの数。1回分が約4,000トークンに収まり、続けて3〜4回
# 調べても、qwen の文脈に入る（§133）。
RESULTS = 6
# 続けて送る間隔。1分に30回まで。
INTERVAL_SECONDS = 2


class SearchRefused(ValueError):
    """検索サービスに断られた。同じ回答の中では、もう送らない。"""


_lock = asyncio.Lock()
_sent = 0.0


def allowed(config, principal_ids=None):
    """管理者が許可していて、操作の許可でも止めていないか。"""
    development = (config or {}).get('development') or {}
    remote = development.get('remote') or {}
    return effective_permission(
        development, PERMISSION, bool(remote.get(PERMISSION))) \
        and page_reading_allowed(config, principal_ids) \
        and authorize_operation(config, OPERATION,
                                principal_ids=principal_ids)['allowed']


def words_of(args):
    """検索サービスへ送る言葉。送れないものは ValueError。"""
    words = args.get('query')
    words = ' '.join(words.split()) if isinstance(words, str) else ''
    if not words:
        raise ValueError('query に、検索の言葉を入れてください')
    if len(words) > MAX_WORDS_CHARS:
        raise ValueError('検索の言葉は%d字までです。短くしてください'
                         % MAX_WORDS_CHARS)
    if mask_secrets(words) != words:
        raise ValueError('鍵やパスワードらしい文字が入っているため、外へ'
                         '送りません。その部分を除いてください')
    return words


def readable(url):
    """URLの中の日本語を、読める文字に戻す。指す先は変わらない。

    %E5%8D… のままだと、通販サイトのURL1つで数百トークンを使い、モデルが
    書き写すときにも間違える。区切りと紛れる記号は戻さない。
    """
    def back(match):
        try:
            text = unquote(match[0], errors='strict')
        except UnicodeDecodeError:
            return match[0]
        return ''.join(c if c.isalnum() or c == 'ー' else quote(c)
                       for c in text)
    return re.sub(r'(?:%[89A-Fa-f][0-9A-Fa-f])+', back, url)


class _Page(HTMLParser):
    """検索ページから、題名・URL・説明を取り出す。広告は除く。"""

    def __init__(self):
        super().__init__()
        self.hits, self._into = [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        names = (attrs.get('class') or '').split()
        if tag == 'a' and 'result__a' in names:
            url = attrs.get('href') or ''
            # 結果は、行き先を uddg に入れた転送用のURLのことがある。
            url = (parse_qs(urlsplit(url).query).get('uddg') or [url])[0]
            parts = urlsplit(url)
            ad = (parts.hostname or '').endswith('duckduckgo.com') \
                and parts.path == '/y.js'
            self._into = None
            if parts.scheme in ('http', 'https') and not ad:
                self.hits.append({'title': '', 'url': readable(url),
                                  'about': ''})
                self._into = 'title'
        elif 'result__snippet' in names:
            # 広告の説明を、前の結果に付けない。
            self._into = 'about' if self.hits \
                and not self.hits[-1]['about'] else None
        elif tag in ('div', 'h2'):
            self._into = None

    def handle_data(self, data):
        if self._into:
            self.hits[-1][self._into] += data


async def search(words, count=RESULTS):
    """[{'title', 'url', 'about'}] を、検索サービスの順で返す。0件もある。"""
    global _sent
    async with _lock:
        wait = _sent + INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _sent = time.monotonic()
        try:
            async with httpx.AsyncClient(
                    trust_env=False, timeout=TIMEOUT_SECONDS) as client:
                got = await client.post(
                    SERVICE, data={'q': words, 'kl': 'jp-jp'},
                    headers={'User-Agent': 'Local-AI-Studio'})
        except (OSError, httpx.HTTPError):
            raise ValueError('検索サービスにつながりませんでした') from None
    page = _Page()
    page.feed(got.text)
    page.close()
    hits, known = [], set()
    for hit in page.hits:
        if hit['url'] not in known:
            known.add(hit['url'])
            hits.append({k: ' '.join(v.split()) for k, v in hit.items()})
    if got.status_code == 200 and (hits or 'no-results' in got.text):
        return hits[:count]
    # 断るときは、202 や 403 か、人か確かめる画面（200のこともある）を返す。
    if got.status_code in (202, 403, 429) or 'anomaly' in got.text:
        raise SearchRefused('検索サービスに断られました')
    raise ValueError('検索サービスの答えを読めませんでした（HTTP %d）'
                     % got.status_code)
