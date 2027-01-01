# -*- coding: utf-8 -*-
"""回答の途中で足された言葉を、次の回答へ引き継ぐ（チャットエージェント設計 §132）。

前の回答は途中までを会話に残して終え、次の回答が、渡していた会話の続きから答える。
道具を動かしている間は区切らない。途中で切ると、操作が終わったか分からなくなる。
"""
import asyncio
import json
from contextlib import closing

WAITING = '今の操作が終わるのを待っています'
LOST = '前の質問の準備に失敗したため、送れませんでした'


class Steer:
    """1つの回答を、いつ区切ってよいか。準備が済むまでは区切らない。"""

    def __init__(self):
        self.requested = False
        self.held = True
        self.task = None
        self.carry = None   # 次の回答へ渡す会話
        self.saved = None   # 会話に残した質問と回答の番号

    def request(self):
        self.requested = True
        if not self.held and self.task is not None:
            self.task.cancel()

    def hold(self):
        self.held = True

    def release(self):
        """区切ってよい所。頼まれていれば、ここで終える。"""
        self.held = False
        if self.requested:
            raise asyncio.CancelledError


def carry_over(messages, written='', drop=None):
    """次の回答へ渡す会話。まだ動かしていない呼び出しは外す。"""
    kept = [m for m in messages if m is not drop]
    asked = [i for i, m in enumerate(kept) if m.get('tool_calls')]
    if asked:
        at, done = asked[-1], 0
        while at + done + 1 < len(kept) \
                and kept[at + done + 1].get('role') == 'tool':
            done += 1
        call = kept[at]
        if done:
            kept[at] = {**call, 'tool_calls': call['tool_calls'][:done]}
        elif (call.get('content') or '').strip():
            kept[at] = {'role': 'assistant', 'content': call['content']}
        else:
            del kept[at]
    if written.strip():
        kept.append({'role': 'assistant', 'content': written})
    return kept


def _before(S, run):
    """前の回答がどう残ったかを、画面へ伝える行。"""
    saved = run.steer.saved
    if not saved:
        return S.event('before')
    with closing(S.db()) as c:
        text = {r['id']: r['content'] for r in c.execute(
            'SELECT id,content FROM messages WHERE id IN (?,?)',
            (saved['user_id'], saved['assistant_id']))}
    return S.event('before', question=text.get(saved['user_id'], ''),
                   text=text.get(saved['assistant_id'], ''), **saved)


def _reason(run):
    for line in reversed(run.events):
        event = json.loads(line)
        if event['type'] == 'error':
            return LOST + ': ' + event['text']
    return LOST


async def answer(S, p, scope, steer, before=None):
    """チャットの回答。before があれば、それが区切れてから続きを答える。"""
    carried = None
    if before is not None:
        try:
            await asyncio.wait({before.task}, timeout=1)
            if not before.task.done():
                yield S.event('stage', model='studio', text=WAITING)
                await asyncio.wait({before.task})
        except asyncio.CancelledError:
            # 待っている間の停止は、前の回答も止める。
            before.task.cancel()
            await asyncio.wait({before.task}, timeout=10)
            yield _before(S, before)
            raise
        yield _before(S, before)
        if not before.steer.saved:
            # 前の質問が会話に無いまま、足した言葉だけに答えさせない。
            yield S.event('error', text=_reason(before))
            return
        carried, before.steer.carry = before.steer.carry, None
    async for line in S.run_engine(p, web_progress=True, scope=scope,
                                   steer=steer, carried=carried):
        yield line
