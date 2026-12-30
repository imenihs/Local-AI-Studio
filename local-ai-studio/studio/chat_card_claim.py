# -*- coding: utf-8 -*-
"""「承認カードが出た」という文を、サーバーの記録と照らす（§117、D-02）。

モデルは、ツールを呼ばずに「呼びました。カードで決めてください」と書くことが
ある。同じチャットで続けて頼むと、前の自分の返事をまねるため、特に起きやすい。
カードが出たかどうかはサーバーが知っているので、違っていれば1回だけ知らせて
やり直させる。何を実行するかは、これまでどおりモデルが選ぶ。
"""
import re

_CLAIM = re.compile(
    r'承認カード[^。\n]{0,40}?((?:表示|出ま|出て|出し|選|決め|押)[^。、\n]{0,10})')
# 「カードは表示されず」「出ていません」は、出たという主張ではない。
_DENIED = re.compile(r'[れさせ]ず|せん|ない|なく|なし')

# やり直しのときに、モデルへ渡す事実。
RETRY = ('サーバーの記録では、この応答で承認カードは出ていない。書き込みの'
         'ツールを呼んでいないためである。前の回答の文をまねずに、いま'
         '頼まれている操作のツールを呼ぶこと。')
WARNING = '承認カードがまだ出ていないため、モデルに操作をやり直させています。'
# 回答に残す文。上に書かれた誤りを、読む人が信じないようにする。
REDONE = '（承認カードがまだ出ていなかったので、いま操作を頼み直しました。）'
MISSING = ('（承認カードは出ていません。操作も始まっていません。'
           'もう一度、してほしい操作だけを書いて送ってください。）')


# 「まとめて」の許可で、カード無しで始まったときに添える文。
BY_RANGE = '（この操作は「まとめて」の許可で、承認カードなしで始まりました。）'


def claims_card(text):
    return any(not _DENIED.search(found[1])
               for found in _CLAIM.finditer(text or ''))


def needless_claim(text, tool_records, waiting):
    """カード無しで始まった操作なのに、カードで決めるよう書いたとき真。"""
    asked = [r for r in tool_records if r.get('approval_request_id')]
    return bool(asked and claims_card(text) and not waiting()
                and all(r.get('approved_by_range') for r in asked))


def without_claims(text):
    """カードが出たと書いた文だけを外す。"""
    parts = re.split(r'(?<=[。\n])', text or '')
    return ''.join(p for p in parts if not claims_card(p)).strip()


def false_claim(text, tool_records, waiting, forged=False):
    """カードが出たと書いているのに、出ていないとき真。

    waiting は、前から決定を待っているカードがこのチャットにあるかを返す関数。
    forged は、ツールの記録をモデルが自分で書いたかどうか。
    """
    if forged and not tool_records:
        return True
    if not claims_card(text) or any(
            r.get('approval_request_id') for r in tool_records):
        return False
    return not waiting()
