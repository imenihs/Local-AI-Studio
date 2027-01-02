# -*- coding: utf-8 -*-
"""ツール実行記録を、モデルの発言と分けて扱う（§117、D-02・AD-01）。

回答の末尾の【ツール実行記録】は、サーバーが書く事実である。過去の会話を
渡すとき、これがモデル自身の発言に入っていると、モデルは同じ形の記録を、
でたらめな番号で自分で書くようになった（実モデルで確認）。そこで、

- 渡すときは発言から外し、サーバーからの情報としてまとめて渡す。
- 承認カードを出した操作は、ツールを呼んだ形で履歴に戻す。
- モデルが自分で書いた記録は、画面にも保存にも出さない。

保存してある会話は変えない。
"""
import json
import re

from . import chat_card_claim as card_claim
from .chat_agent_definitions import TOOL_DEFINITIONS

MARK = '【ツール実行記録】'
# Web検索の記録の行。本人が見るもので、モデルへは渡さない。検索のたびに指示文が
# 変わり、変わっていない会話まで読み直すことになる（§125）。
SEARCHED, SEEN = '- 検索した言葉: ', '- 見たページ: '
_APPROVAL = re.compile(r'承認要求ID: ([0-9a-f]{32})')
MAX_RECORD_CHARS = 3000
# カードが出なかった回答の代わりに渡す文。元の文は誤りなので渡さない。
NOT_DONE = 'この操作は、まだ実行していません。'


class RecordGuard:
    """1往復の文から、モデルが書いた記録より後ろを落とす。"""

    def __init__(self):
        self._held = ''
        self.forged = False

    def feed(self, chunk):
        if self.forged:
            return ''
        text = self._held + chunk
        at = text.find(MARK)
        if at >= 0:
            self.forged, self._held = True, ''
            return text[:at].rstrip()
        # 目印の途中で切れていたら、続きが届くまで出さない。
        keep = next((n for n in range(min(len(MARK) - 1, len(text)), 0, -1)
                     if MARK.startswith(text[-n:])), 0)
        self._held = text[len(text) - keep:]
        return text[:len(text) - keep]

    def rest(self):
        """最後まで目印にならなかった、止めておいた文字。"""
        held, self._held = self._held, ''
        return held


def _split(content):
    prose, mark, record = content.rpartition(MARK)
    return (prose, record) if mark else (content, '')


def _spoken(prose):
    """回答の文から、サーバーの注記と、誤りだった部分を外す。"""
    if card_claim.MISSING in prose:
        return NOT_DONE
    if card_claim.BY_RANGE in prose:
        prose = card_claim.without_claims(
            prose.replace(card_claim.BY_RANGE, ''))
    return prose.rsplit(card_claim.REDONE, 1)[-1].strip()


def _past_call(record):
    """承認の記録から、そのときの呼び出しを組み立てる。足りなければ None。"""
    name, summary = record.get('tool'), record.get('summary')
    if name not in TOOL_DEFINITIONS or not isinstance(summary, dict):
        return None
    schema = TOOL_DEFINITIONS[name][1]
    args = {key: summary[key] for key in schema['properties']
            if summary.get(key) is not None}
    if any(key not in args for key in schema['required']):
        return None
    return [{'role': 'assistant', 'content': '', 'tool_calls': [
                {'function': {'name': name, 'arguments': args}}]},
            {'role': 'tool', 'tool_name': name, 'content': json.dumps(
                {'approval_request_id': record['id'],
                 'approval_status': record['status'],
                 'approval_label': record.get('status_label')},
                ensure_ascii=False)}]


def for_model(messages, find_approval):
    """履歴を、モデルへ渡す形に直す。(メッセージ, 記録のまとめ) を返す。

    find_approval は、承認要求の番号から、本人の記録か None を返す関数。
    """
    shown, records = [], []
    for message in messages:
        content = message.get('content')
        if message.get('role') != 'assistant' or not isinstance(content, str):
            shown.append(message)
            continue
        prose, record = _split(content)
        for request_id in dict.fromkeys(_APPROVAL.findall(record)):
            found = find_approval(request_id)
            shown.extend((_past_call(found) if found else None) or [])
        spoken = _spoken(prose)
        if spoken:
            shown.append({**message, 'content': spoken})
        if record.strip():
            records.append(record.strip())
    # 同じ行は1回だけ書く。「検索: ok」が質問のたびに増えると、指示文が変わり、
    # 変わっていない会話まで、モデルが毎回読み直す（§125）。
    lines = list(dict.fromkeys(
        line for record in records for line in record.splitlines()
        if line and not line.startswith((SEARCHED, SEEN))))
    while len(lines) > 1 and sum(map(len, lines)) > MAX_RECORD_CHARS:
        lines.pop(0)  # 入り切らない分は、古い方から省く
    note = ('\n【これまでのツールの記録】サーバーが残した事実。初めて出た順で、'
            '同じ行は1回だけ書く。回答にこの形の記録を書かないこと'
            '（サーバーが付ける）。\n' + '\n'.join(lines)) if lines else ''
    return shown, note
