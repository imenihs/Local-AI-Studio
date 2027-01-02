# -*- coding: utf-8 -*-
"""回答の金額が、見たページに書かれているかを照らす（§133、AD-01）。

Webで調べた回答では、値段の無い商品にも、モデルが「¥50,000〜」のように書く
ことがある。リンクが付いているので、本当の値段に見え、買う判断を誤らせる。
頼み方だけでは無くならないので、数字を突き合わせる。書き直しはさせない。
"""
import re

_NUMBER = r'(\d[\d,，]*(?:\.\d+)?)\s?'
# 「¥10〜25万円」の 10 は、10円でなく10万円。
_AMOUNT = re.compile(
    r'[¥￥]\s?' + _NUMBER + r'(万|(?=[〜～~-]\s?[\d,.]+\s?万))?'
    r'|' + _NUMBER + r'(万)?円')
# 「約¥12,000」（ページでは¥11,980）のような丸めは、書かれている値とみなす。
ROUNDED = .01


def _amounts(text):
    """{金額（円）: 書かれていた形}。"""
    found = {}
    for match in _AMOUNT.finditer(text):
        number = float(re.sub('[,，]', '', match[1] or match[3]))
        if match[2] is not None or match[4]:
            number *= 10000
        if number:
            found.setdefault(number, match[0].strip()
                             + ('万' if match[2] == '' else ''))
    return found


def unseen(answer, seen):
    """seen（読んだ文の並び）のどこにも無い金額を、回答に出た形で返す。"""
    known = set()
    for text in seen:
        known.update(_amounts(text))
    return [shown for number, shown in _amounts(answer).items()
            if not any(abs(number - k) <= number * ROUNDED for k in known)]


def note(answer, seen):
    """回答に付ける文。無ければ空。"""
    missing = unseen(answer, seen)
    return ('\n\n【確認】次の金額は、見たページに書かれていません: %s。'
            'AIが計算した値か、思い込みの値です。使う前に確かめてください。'
            % '、'.join(missing)
            if missing else '')
