# チャット本文に明示された公開URLだけを取得し、本文テキストをプロンプト用資料にする。
# SSRF対策が中心：公開アドレスのみ・標準ポートのみ・リダイレクト先も毎回再検証する。
"""Read public pages explicitly linked in a chat message."""
import asyncio
import codecs
import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

MAX_URLS = 3
MAX_BYTES = 1_000_000
MAX_CHARS = 10_000
URL_PATTERN = re.compile(r"""https?://[^\s<>"'｜「」『』【】、。！？（）\x60]+""", re.I)


# 日本語の括弧・句読点にURLが食い込まないよう終端を整え、重複は取得前に除く。
def message_urls(text):
    urls = []
    for match in URL_PATTERN.finditer(text):
        url = match.group().rstrip('.,;!')
        for left, right in [('(', ')'), ('[', ']')]:
            while url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1]
        if url not in urls:
            urls.append(url)
    return urls


# HTMLから可視テキストだけを抜く簡易パーサ。script/style/svg/template配下は捨てる。
# ブロック要素で改行を入れることで、段落構造が潰れて意味が混ざるのを避ける。
class PageText(HTMLParser):
    skipped = {'script', 'style', 'svg', 'template'}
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
            self.parts.append('\n')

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
    for hop in range(5):
        if len(raw_url) > 4096:
            raise ValueError('URLが長すぎます')
        url = httpx.URL(raw_url)
        if url.scheme not in ('http', 'https') or not url.host or url.userinfo or '%' in url.host:
            raise ValueError('公開HTTP/HTTPSのURLを指定してください')
        port = 443 if url.scheme == 'https' else 80
        if url.port not in (None, port):
            raise ValueError('標準ポートのページのみ取得できます')
        host = url.raw_host.decode('ascii')
        records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [entry[4][0] for entry in records]
        if not addresses or not all(public_address(value) for value in addresses):
            raise ValueError('公開インターネット以外の接続先です')
        # Pin the connection to the validated address, preserving the website's TLS identity.
        address = next((v for v in addresses if ':' not in v), addresses[0])
        # gzip/deflate are decoded by httpx; MAX_BYTES counts the decoded body, bounding decompression.
        headers = {'Host': url.netloc.decode('ascii'), 'Accept-Encoding': 'gzip, deflate',
                   'User-Agent': 'Local-AI-Studio/0.7', 'Accept': 'text/html, text/plain, text/markdown'}
        async with httpx.AsyncClient(trust_env=False, timeout=6) as client:
            async with client.stream('GET', url.copy_with(host=address), headers=headers,
                                     extensions={'sni_hostname': host}) as response:
                # リダイレクトは自動追従せず、次ホップでスキーム・ポート・アドレス検証を最初からやり直す。
                if response.is_redirect and response.headers.get('location'):
                    raw_url = urljoin(str(url), response.headers['location'])
                    continue
                if not response.is_success:
                    raise ValueError(f'HTTP {response.status_code}')
                # HTMLとプレーンテキスト系だけを受け付け、バイナリや想定外の圧縮形式は本文化しない。
                # 解凍後のバイト数で上限を数えるため、圧縮爆弾でもメモリ使用は上限内に収まる。
                mime = response.headers.get('content-type', '').split(';')[0].strip().lower()
                if mime not in ('text/html', 'application/xhtml+xml', 'text/plain', 'text/markdown'):
                    raise ValueError('HTML・テキスト以外の形式です')
                if response.headers.get('content-encoding', 'identity').lower() not in ('identity', 'gzip', 'deflate'):
                    raise ValueError('未対応の圧縮形式です')
                data = bytearray()
                async for block in response.aiter_bytes(chunk_size=16384):
                    data.extend(block)
                    if len(data) > MAX_BYTES:
                        raise ValueError('ページが取得上限（1 MB）を超えました')
                charset = response.charset_encoding
                if not charset and mime in ('text/html','application/xhtml+xml'):
                    meta = re.search(rb'<meta\b[^>]*charset\s*=\s*["\x27 ]*([\w.-]+)', data[:4096], re.I)
                    charset = meta[1].decode('ascii') if meta else None
                encoding = charset or 'utf-8-sig'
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
                return str(url), text[:MAX_CHARS] + ('…（抜粋）' if len(text)>MAX_CHARS else '')
    raise ValueError('転送回数が上限を超えました')


# 取得失敗は例外で会話全体を落とさず、理由付きの失敗結果として返す。
async def source_for(url):
    try:
        final_url, text = await asyncio.wait_for(read_page(url), timeout=12)
        return {'url':final_url, 'text':text}
    except (TimeoutError, httpx.TimeoutException):
        reason = 'タイムアウト'
    except (ValueError, httpx.InvalidURL) as exc:
        reason = str(exc)
    except (OSError, httpx.HTTPError):
        reason = '接続または証明書の確認に失敗しました'
    return {'url':url, 'error':reason}


async def sources_for(text):
    """Fetch up to MAX_URLS URLs written in the message, concurrently. Extra URLs are reported, not fetched."""
    urls = message_urls(text)
    fetched = list(await asyncio.gather(*(source_for(u) for u in urls[:MAX_URLS]))) if urls else []
    return fetched + [{'url': u, 'error': f'1回の質問で取得するのは{MAX_URLS}件までのため未取得'} for u in urls[MAX_URLS:]]


# 失敗したページも出典として明示し、モデルが未取得内容を推測で補わないようにする。
def sources_section(sources):
    """Prompt text for fetched pages. Failed pages are listed so the model does not guess them."""
    parts = []
    for i, s in enumerate(sources, 1):
        if 'text' in s:
            parts.append(f'[W{i}] {s["url"]}\n{s["text"]}')
        else:
            parts.append(f'[W{i}] {s["url"]}\n（取得失敗: {s["error"]}。このページの内容は不明として扱う）')
    return '\n\n'.join(parts)
