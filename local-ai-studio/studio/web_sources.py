# チャット本文に明示された公開URLだけを取得し、本文テキストをプロンプト用資料にする。
# SSRF対策が中心：公開アドレスのみ・標準ポートのみ・リダイレクト先も毎回再検証する。
"""Read public pages explicitly linked in a chat message."""
import asyncio
import base64
import codecs
import contextvars
import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from .documents import MAX_UPLOAD, extract

MAX_URLS = 3
# 通販サイトの商品ページは、HTMLだけで1.3〜2.1MBある。
MAX_BYTES = 3_000_000
MAX_URL_CHARS = 4096
MAX_REDIRECTS = 5
FETCH_TIMEOUT_SECONDS = 12
# PDF と Office の文書は、添付と同じ部品で文字を取り出す。大きさの上限も同じ
# （20MB）。毎秒3Mbitの回線でも、上限の大きさまで受け取れる時間を待つ。
DOCUMENT_TIMEOUT_SECONDS = 60
DOCUMENTS = {
    'application/pdf': '.pdf',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation': '.pptx'}
# 取得の締め切り。文書と分かった時点で延ばす。
_deadline = contextvars.ContextVar('web_fetch_deadline', default=None)


def page_reading_allowed(config, principal_ids=None):
    """公開ページを読んでよいか。画面の「操作の許可」でも止められる。"""
    from .capability_registry import authorize_operation
    config = config or {}
    return bool(config.get('web_fetch', {}).get('enabled', True)) \
        and authorize_operation(config, 'external.web_read',
                                principal_ids=principal_ids)['allowed']


# サーバ由来のヘッダ値をエラー文言へ入れる前に、制御文字と長さを切り捨てる。
def _header_value(value):
    cleaned = re.sub(r'[^\x20-\x7e]', '?', value or '').strip()[:64]
    return cleaned or '（なし）'
URL_PATTERN = re.compile(r"""https?://[^\s<>"'｜「」『』【】、。！？（）\x60]+""", re.I)


# 日本語の括弧・句読点にURLが食い込まないよう終端を整え、重複は取得前に除く。
def find_urls(text):
    """[(始まりの位置, URL)] を、出てくる順で返す。"""
    found = []
    for match in URL_PATTERN.finditer(text):
        url = match.group().rstrip('.,;!')
        for left, right in [('(', ')'), ('[', ']')]:
            while url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1]
        found.append((match.start(), url))
    return found


def message_urls(text):
    return list(dict.fromkeys(url for _, url in find_urls(text)))


# HTMLから可視テキストだけを抜く簡易パーサ。script/style/svg/template配下は捨てる。
# ブロック要素で改行を入れることで、段落構造が潰れて意味が混ざるのを避ける。
class PageText(HTMLParser):
    skipped = {'script', 'style', 'svg', 'template'}
    headings = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
    blocks = {'br', 'p', 'div', 'section', 'article', 'li', 'tr', 'header', 'footer',
              'button', 'title', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'pre'}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.skipped:
            self.hidden += 1
        elif not self.hidden and tag in self.blocks:
            # 見出しは、どこに何が書いてあるかの手がかりになるので、印を残す。
            self.parts.append('\n' + ('#' * int(tag[1]) + ' ' if tag in self.headings else ''))
        elif not self.hidden and tag in ('td', 'th'):
            # 隣のセルの数字とつながらないようにする。
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag in self.skipped:
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in self.blocks:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


# グローバルなユニキャストだけを許可する。プライベート・ループバック・リンクローカル等は全て拒否。
# IPv6は通常のグローバル範囲に限り、6to4/Teredo経由の内部到達も塞ぐ。
def public_address(value):
    ip = ipaddress.ip_address(value)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        return False
    if ip.version == 6:
        return ip in ipaddress.ip_network('2000::/3') and not (ip.sixtofour or ip.teredo)
    return True


# DNS解決結果の全アドレスが公開であることを確認してから、そのアドレスへ直接接続する。
# 検証後にホスト名で再解決するとDNSリバインディングで内部へ逸れるため、接続先を固定し
# HostヘッダとSNIだけ本来のホスト名を保ってTLS証明書検証を成立させる。
async def read_page(raw_url):
    # 非文字列・空白だけの入力で例外を漏らさず、取得失敗として扱える形にする。
    # 前後の空白は取り除くが、途中の空白・制御文字は曖昧なURLとして拒否する。
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError('公開HTTP/HTTPSのURLを指定してください')
    raw_url = raw_url.strip()
    for hop in range(MAX_REDIRECTS):
        if any(ord(c) <= 32 or ord(c) == 127 for c in raw_url):
            raise ValueError('URLに空白・制御文字を含められません')
        if len(raw_url) > MAX_URL_CHARS:
            raise ValueError(f'URLが長すぎます（上限{MAX_URL_CHARS}文字）')
        try:
            url = httpx.URL(raw_url)
            url_port = url.port
            host = url.raw_host.decode('ascii')
        except (httpx.InvalidURL, UnicodeError):
            raise ValueError('URLの形式が不正です') from None
        if url.scheme not in ('http', 'https') or not url.host or url.userinfo or '%' in url.host:
            raise ValueError('公開HTTP/HTTPSのURLを指定してください')
        port = 443 if url.scheme == 'https' else 80
        if url_port not in (None, port):
            raise ValueError('標準ポートのページのみ取得できます')
        records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [entry[4][0] for entry in records]
        if not addresses or not all(public_address(value) for value in addresses):
            raise ValueError('公開インターネット以外の接続先です')
        # Pin the connection to the validated address, preserving the website's TLS identity.
        address = next((v for v in addresses if ':' not in v), addresses[0])
        # gzip/deflate are decoded by httpx; MAX_BYTES counts the decoded body, bounding decompression.
        headers = {'Host': url.netloc.decode('ascii'), 'Accept-Encoding': 'gzip, deflate',
                   'User-Agent': 'Local-AI-Studio/0.7', 'Accept': 'text/html, text/plain, text/markdown, ' + ', '.join(DOCUMENTS)}
        async with httpx.AsyncClient(trust_env=False, timeout=6) as client:
            async with client.stream('GET', url.copy_with(host=address), headers=headers,
                                     extensions={'sni_hostname': host}) as response:
                # リダイレクトは自動追従せず、次ホップでスキーム・ポート・アドレス検証を最初からやり直す。
                if response.is_redirect:
                    location = response.headers.get('location', '').strip()
                    if not location:
                        raise ValueError(f'転送先（Location）が無いため取得できません（HTTP {response.status_code}）')
                    raw_url = urljoin(str(url), location)
                    continue
                if not response.is_success:
                    raise ValueError(f'HTTP {response.status_code}（ページを取得できませんでした）')
                # HTMLとプレーンテキスト系だけを受け付け、バイナリや想定外の圧縮形式は本文化しない。
                # 解凍後のバイト数で上限を数えるため、圧縮爆弾でもメモリ使用は上限内に収まる。
                mime = response.headers.get('content-type', '').split(';')[0].strip().lower()
                kind = DOCUMENTS.get(mime) or next(
                    (ext for ext in DOCUMENTS.values() if url.path.lower().endswith(ext)
                     and mime in ('application/octet-stream', '')), None)
                limit = MAX_UPLOAD if kind else MAX_BYTES
                too_big = f'ページが取得上限（{limit // 1_000_000} MB）を超えました'
                if kind and _deadline.get():
                    _deadline.get().reschedule(asyncio.get_running_loop().time() + DOCUMENT_TIMEOUT_SECONDS)
                if not kind and mime not in ('text/html', 'application/xhtml+xml', 'text/plain', 'text/markdown'):
                    raise ValueError(f'HTML・テキスト以外の形式です（Content-Type: {_header_value(mime)}）')
                content_encoding = response.headers.get('content-encoding', 'identity').strip().lower()
                if content_encoding not in ('identity', 'gzip', 'deflate'):
                    raise ValueError(f'未対応の圧縮形式です（Content-Encoding: {_header_value(content_encoding)}）')
                # identity のときだけ Content-Length がそのまま本文長なので、
                # 上限超過は本文を読まずに遮断する（圧縮時は解凍後バイト数で判定）。
                if content_encoding == 'identity':
                    try:
                        declared = int(response.headers.get('content-length', ''))
                    except ValueError:
                        declared = 0
                    if declared > limit:
                        raise ValueError(too_big)
                data = bytearray()
                async for block in response.aiter_bytes(chunk_size=16384):
                    data.extend(block)
                    if len(data) > limit:
                        raise ValueError(too_big)
                if kind:
                    found, text, _ = await asyncio.to_thread(extract, 'page' + kind, bytes(data))
                    if not text:
                        raise ValueError('このPDFは画像だけで、文字の情報がありません。ダウンロードして「添付」し、「ページ画像化」を使ってください')
                    return str(url), text
                charset = response.charset_encoding
                if not charset and mime in ('text/html','application/xhtml+xml'):
                    meta = re.search(rb'<meta\b[^>]*charset\s*=\s*["\x27 ]*([\w.-]+)', data[:4096], re.I)
                    charset = meta[1].decode('ascii') if meta else None
                encoding = charset or 'utf-8-sig'
                if encoding.lower().replace('-', '_') in ('shift_jis', 'sjis', 'x_sjis'):
                    # ブラウザーと同じく、①や㎜などの機種依存文字も読む。
                    encoding = 'cp932'
                try:
                    codecs.lookup(encoding)
                    body = data.decode(encoding, errors='replace')
                except (LookupError, ValueError):
                    body = data.decode('utf-8-sig', errors='replace')
                if mime in ('text/html','application/xhtml+xml'):
                    parser = PageText()
                    parser.feed(body)
                    parser.close()
                    body = ''.join(parser.parts)
                text = '\n'.join(line for raw in body.splitlines() if (line := ' '.join(raw.split())))
                if not text:
                    raise ValueError('取得したページに読み取れる本文がありません')
                return str(url), text
    raise ValueError(f'転送回数が上限（{MAX_REDIRECTS}回）を超えました')


RAW_MAX_BYTES = 2_000_000
RAW_TIMEOUT_SECONDS = 30
# 生取得で呼び出し側に上書きさせないヘッダ。接続先固定（Host）と
# 本文長の整合（Content-Length）はこちら側で管理する。
_RAW_BLOCKED_HEADERS = {'host', 'content-length', 'connection'}


# 公開URLを生のまま取得する。read_page と同じSSRF対策（公開アドレスのみ・
# 標準ポート・リダイレクト再検証・DNSピン留め）を保ちつつ、メソッド・
# ヘッダ・本文を指定でき、応答本文をbase64で返す。JSアプリのAPIや
# PDFのようなバイナリ取得用。非2xxも例外にせず本文ごと返す。
async def fetch_raw(raw_url, method='GET', headers=None, body=None):
    if method not in ('GET', 'POST'):
        raise ValueError('method は GET か POST のみです')
    if headers is None:
        headers = {}
    if not isinstance(headers, dict) or len(headers) > 32:
        raise ValueError('headers は32件以内のオブジェクトで指定してください')
    clean_headers = {}
    for key, value in headers.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError('headers のキーと値は文字列で指定してください')
        if key.strip().lower() in _RAW_BLOCKED_HEADERS:
            raise ValueError(f'ヘッダ {key} は指定できません')
        if any(ord(c) <= 31 or ord(c) == 127 for c in key + value):
            raise ValueError('headers に制御文字を含められません')
        clean_headers[key.strip()] = value
    if body is not None and not isinstance(body, (bytes, bytearray)):
        raise ValueError('body はバイト列で指定してください')
    if body is not None and len(body) > 1_000_000:
        raise ValueError('body が上限（1 MB）を超えました')
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError('公開HTTP/HTTPSのURLを指定してください')
    raw_url = raw_url.strip()
    set_cookie = []
    for hop in range(MAX_REDIRECTS):
        if any(ord(c) <= 32 or ord(c) == 127 for c in raw_url):
            raise ValueError('URLに空白・制御文字を含められません')
        if len(raw_url) > MAX_URL_CHARS:
            raise ValueError(f'URLが長すぎます（上限{MAX_URL_CHARS}文字）')
        try:
            url = httpx.URL(raw_url)
            url_port = url.port
            host = url.raw_host.decode('ascii')
        except (httpx.InvalidURL, UnicodeError):
            raise ValueError('URLの形式が不正です') from None
        if url.scheme not in ('http', 'https') or not url.host or url.userinfo or '%' in url.host:
            raise ValueError('公開HTTP/HTTPSのURLを指定してください')
        port = 443 if url.scheme == 'https' else 80
        if url_port not in (None, port):
            raise ValueError('標準ポートのページのみ取得できます')
        records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [entry[4][0] for entry in records]
        if not addresses or not all(public_address(value) for value in addresses):
            raise ValueError('公開インターネット以外の接続先です')
        address = next((v for v in addresses if ':' not in v), addresses[0])
        send_headers = {'Host': url.netloc.decode('ascii'), 'Accept-Encoding': 'gzip, deflate',
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                                      'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36',
                        'Accept': '*/*'}
        send_headers.update(clean_headers)
        send_headers['Host'] = url.netloc.decode('ascii')
        async with httpx.AsyncClient(trust_env=False, timeout=RAW_TIMEOUT_SECONDS) as client:
            async with client.stream(method, url.copy_with(host=address), headers=send_headers,
                                     content=bytes(body) if body is not None else None,
                                     extensions={'sni_hostname': host}) as response:
                set_cookie.extend(response.headers.get_list('set-cookie'))
                if response.is_redirect and response.headers.get('location'):
                    # 303と、POSTへの301/302はブラウザ同様GETへ切り替える。
                    if response.status_code == 303 or (response.status_code in (301, 302) and method == 'POST'):
                        method, body = 'GET', None
                        clean_headers = {k: v for k, v in clean_headers.items()
                                         if k.lower() not in ('content-type', 'content-length')}
                    raw_url = urljoin(str(url), response.headers['location'])
                    continue
                data = bytearray()
                async for block in response.aiter_bytes(chunk_size=16384):
                    data.extend(block)
                    if len(data) > RAW_MAX_BYTES:
                        raise ValueError('応答が取得上限（2 MB）を超えました')
                return {'status': response.status_code, 'final_url': str(url),
                        'content_type': response.headers.get('content-type', ''),
                        'headers': {k: v for k, v in response.headers.items()
                                    if k.lower() != 'set-cookie'},
                        'set_cookie': set_cookie, 'bytes': len(data),
                        'body_base64': base64.b64encode(bytes(data)).decode('ascii')}
    raise ValueError(f'転送回数が上限（{MAX_REDIRECTS}回）を超えました')


# 取得失敗は例外で会話全体を落とさず、理由付きの失敗結果として返す。
async def source_for(url):
    try:
        async with asyncio.timeout(FETCH_TIMEOUT_SECONDS) as deadline:
            _deadline.set(deadline)
            final_url, text = await read_page(url)
        # 転送された先の URL が変わっても、本人が書いた方で呼べるようにする。
        return {'url':final_url, 'text':text, **({'asked':url.strip()} if url.strip()!=final_url else {})}
    except (TimeoutError, httpx.TimeoutException):
        reason = f'タイムアウト（{FETCH_TIMEOUT_SECONDS}秒以内に取得できませんでした。PDFなどの文書は{DOCUMENT_TIMEOUT_SECONDS}秒）'
    except socket.gaierror:
        # DNS失敗を接続・証明書の問題と誤表示しない。
        reason = '名前解決に失敗しました（ホスト名を確認してください）'
    except (httpx.InvalidURL, UnicodeError):
        reason = 'URLの形式が不正です'
    except ValueError as exc:
        reason = str(exc) or 'URLの形式が不正です'
    except (OSError, httpx.HTTPError):
        reason = '接続または証明書の確認に失敗しました'
    return {'url':url.strip() if isinstance(url, str) else url, 'error':reason}


async def sources_for(text):
    """Fetch up to MAX_URLS URLs written in the message, concurrently. Extra URLs are reported, not fetched."""
    urls = message_urls(text)
    # 1件の予期しない例外で他の取得結果まで失わないよう、URLごとに失敗へ倒す。
    results = await asyncio.gather(*(source_for(u) for u in urls[:MAX_URLS]),
                                     return_exceptions=True) if urls else []
    fetched = [r if isinstance(r, dict) else {'url': u, 'error': '取得処理で予期しないエラーが発生しました'}
               for u, r in zip(urls, results)]
    return fetched + [{'url': u, 'error': f'1回の質問で取得するのは{MAX_URLS}件までのため未取得'} for u in urls[MAX_URLS:]]

