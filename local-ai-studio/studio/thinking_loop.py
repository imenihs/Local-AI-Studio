# -*- coding: utf-8 -*-
"""考えが同じ文の繰り返しに入ったことを見つける（チャットエージェント設計 §124、T-12）。

モデルは、考えの途中で同じ数文の並びを、そのまま何十回も書き続けることがある。
放っておくと、生成の上限まで数分かけて使い切り、答えが出ない。

見るのは「まったく同じ並びが続いているか」だけ。考えの長さや中身では止めない
（委任と調査の設計 §36。長く考えること自体は、正しい答えに要る）。
"""
import re

# 失敗の理由。委任の記録では、この文で他の失敗と見分ける（delegation.py）。
REPEATING = '考えが同じ文の繰り返しになり、答えが出ませんでした。'
TIMES = 3      # 同じ並びが、最初の1回の後に続いた回数
CHARS = 400    # 繰り返した分の長さ。短い記号や表の罫線では止めない
SPAN = 40      # 1つの並びに入る文の数の上限
STEP = 200     # 何文字増えるごとに調べるか
KEEP = 24000   # 調べるために覚えておく長さ

_SENTENCE = re.compile(r'\n|(?<=。)')


def repeating(text):
    """末尾が、同じ並びの繰り返しになっているか。"""
    parts = [p for p in _SENTENCE.split(text) if p.strip()][:-1]
    for span in range(1, min(SPAN, len(parts) - 1) + 1):
        same = 0
        while same + span < len(parts) \
                and parts[-1 - same] == parts[-1 - same - span]:
            same += 1
        if same >= TIMES * span and sum(map(len, parts[-same:])) >= CHARS:
            return True
    return False


class LoopWatch:
    def __init__(self):
        self.text, self.checked = '', 0

    def feed(self, piece):
        """考えの続きを受け取り、繰り返しに入っていたら True を返す。"""
        self.text = (self.text + piece)[-KEEP:]
        self.checked += len(piece)
        if self.checked < STEP:
            return False
        self.checked = 0
        return repeating(self.text)
