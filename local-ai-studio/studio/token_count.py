# -*- coding: utf-8 -*-
"""会話の長さを、モデルが実際に数えた値で数える（チャットエージェント設計 §122、T-17）。

文字数からの見積もりは、実際のトークン数の1.3〜1.5倍になる（実測）。そのまま
使うと、まだ入るのに文脈が一杯だと判断し、読んだ結果を早く捨ててしまう。
推論が終わるたびに、モデルが返した入力のトークン数を覚え、同じ会話の続きでは
増えた分だけを見積もる。覚えの無い会話は、これまでどおり全部を見積もる。
"""
import hashlib
import json
import threading
from collections import OrderedDict

KEEP = 64          # 覚える会話の数。古い順に忘れる
# これより小さい値は、入力の一部だけを数えた値とみて使わない。見積もりは
# 1文字を1か0.38と数え、実測では見積もりの0.6倍を下回らなかった。
LEAST_SHARE = 0.25


def _digest(value, before=b''):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(
        before + text.encode('utf-8', 'surrogatepass')).digest()


def _prefixes(model, messages):
    """先頭から1件ずつ伸ばした会話の印。"""
    mark = _digest(model)
    for message in messages:
        mark = _digest(message, mark)
        yield mark


class TokenCounts:
    def __init__(self):
        self._known = OrderedDict()
        self._lock = threading.Lock()

    def find(self, model, messages, tools=None):
        """数えたことのある、いちばん長い先頭部分。

        （件数, トークン数, 数えたときと道具が同じか）。
        """
        found = (0, 0, True)
        same = _digest(tools or [])
        with self._lock:
            for number, mark in enumerate(
                    _prefixes(model, messages), 1):
                if mark in self._known:
                    counted, before = self._known[mark]
                    found = (number, counted, before == same)
        return found

    def remember(self, model, messages, tools, counted, estimated):
        """推論が返した入力のトークン数を覚える。おかしな値は捨てる。"""
        if type(counted) is not int or not messages \
                or counted < estimated * LEAST_SHARE \
                or counted < self.find(model, messages[:-1], tools)[1]:
            return
        *_, mark = _prefixes(model, messages)
        with self._lock:
            self._known[mark] = (counted, _digest(tools or []))
            self._known.move_to_end(mark)
            while len(self._known) > KEEP:
                self._known.popitem(last=False)

    def cost(self, model, messages, tools, estimate):
        """estimate(messages, tools) の内訳を、数えた値で置き換える。"""
        whole = estimate(messages, tools)
        number, counted, same_tools = self.find(model, messages, tools)
        if not number:
            return whole
        # 道具が違うときは、前の道具の分を引かずに、今の道具の分を足す。
        # 少なく見積もると、文脈をあふれさせる。
        if not same_tools:
            counted += whole['tools']
        # 数えた値には道具と画像も入っている。増えた分だけを見積もる。
        added = estimate(messages[number:], None) \
            if messages[number:] else {'messages': 0, 'images': 0}
        fixed = min(whole['tools'], counted)
        return {**whole, 'tools': fixed, 'images': added['images'],
                'messages': counted - fixed + added['messages']}
