# -*- coding: utf-8 -*-
"""画像をモデルへ渡す直前の大きさ合わせ（AC-01、全体共通 §20）。

Qwen の画像対応モデルは、画像を 32×32 画素ごとに1トークンで読む。
トークンが少ないと、大きくはっきりした数字も読み間違える。開発元が文字の
読取に薦めるのは 1024〜2048 トークンで、ここでは実測で決めた数まで拡大する。
保存してある画像は変えない。送る写しだけを拡大する。
"""
import base64
import io
import math
from functools import lru_cache

from PIL import Image

PIXELS_PER_TOKEN = 32 * 32
# 1024 では読み間違いが残り、2048 は正答が同じで約1.6倍の時間がかかった。
QWEN_MIN_TOKENS = 1536
# 細長い画像を、際限なく長くしない。
MAX_SIDE = 4096
# 寸法が読めない画像と、ほかのモデルの見積り。
DEFAULT_TOKENS = 2048


def min_tokens(tag):
    """このモデルに渡す画像の、最低のトークン数。拡大が要らなければ 0。"""
    return QWEN_MIN_TOKENS if 'qwen' in str(tag or '').lower() else 0


def _open(encoded):
    return Image.open(io.BytesIO(base64.b64decode(encoded)))


def sent_size(width, height, least):
    """渡すときの幅と高さ。最低のトークン数に足りないときだけ拡大する。"""
    scale = math.sqrt(least * PIXELS_PER_TOKEN / (width * height))
    scale = min(scale, MAX_SIDE / max(width, height))
    if scale <= 1:
        return width, height
    return math.ceil(width * scale), math.ceil(height * scale)


@lru_cache(maxsize=4)  # 1回の質問で、計画と回答が同じ画像を使う
def enlarge(encoded, least):
    """拡大した写しを返す。読めない画像は、そのまま渡して判断を任せる。"""
    try:
        with _open(encoded) as image:
            size = sent_size(image.width, image.height, least)
            if size == image.size:
                return encoded
            out = io.BytesIO()
            image.convert('RGB').resize(size, Image.LANCZOS).save(
                out, format='JPEG', quality=90)
    except (OSError, ValueError, Image.DecompressionBombError):
        return encoded
    return base64.b64encode(out.getvalue()).decode()


def for_model(messages, tag):
    """メッセージの画像を、モデルに合う大きさにした写しを返す。"""
    least = min_tokens(tag)
    if not least or not any(m.get('images') for m in messages):
        return messages
    return [{**m, 'images': [enlarge(i, least) for i in m['images']]}
            if m.get('images') else m for m in messages]


@lru_cache(maxsize=8)
def image_tokens(encoded, least):
    """画像1枚の見積り。大きな画像を 2048 と数えると、文脈が足りなくなる。"""
    try:
        with _open(encoded) as image:
            width, height = sent_size(image.width, image.height, least)
    except (OSError, ValueError, Image.DecompressionBombError):
        return DEFAULT_TOKENS
    return max(DEFAULT_TOKENS, math.ceil(width / 32) * math.ceil(height / 32))


def images_cost(messages, tag):
    least = min_tokens(tag)
    images = [i for m in messages for i in m.get('images') or []]
    return sum(image_tokens(i, least) if least else DEFAULT_TOKENS
               for i in images)
