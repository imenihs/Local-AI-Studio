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


def public_address(value):
    ip = ipaddress.ip_address(value)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        return False
    if ip.version == 6:
        return ip in ipaddress.ip_network('2000::/3') and not (ip.sixtofour or ip.teredo)
    return True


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
                if response.is_redirect and response.headers.get('location'):
                    raw_url = urljoin(str(url), response.headers['location'])
                    continue
                if not response.is_success:
                    raise ValueError(f'HTTP {response.status_code}')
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


def sources_section(sources):
    """Prompt text for fetched pages. Failed pages are listed so the model does not guess them."""
    parts = []
    for i, s in enumerate(sources, 1):
        if 'text' in s:
            parts.append(f'[W{i}] {s["url"]}\n{s["text"]}')
        else:
            parts.append(f'[W{i}] {s["url"]}\n（取得失敗: {s["error"]}。このページの内容は不明として扱う）')
    return '\n\n'.join(parts)
