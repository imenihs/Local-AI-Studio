# -*- coding: utf-8 -*-
"""チャットの作業計画（自律作業設計 §2.1・§107、設計ID B-01）。

段階の多い作業で、モデルが自分の計画と分かったことを書き残し、途中で変える。
文脈が一杯になったら、古いツール結果を省く前に、読んで分かったことを計画へ
書かせる。書かせずに省くと、同じ物を読み直し続けた（実モデルで確認）。

- 計画はモデルの見込みで、実行の証拠ではない。「済み」もモデルの申告として
  扱い、ジョブやテストの状態には使わない。
- 対象のチャットは今のターンから決め、モデルの引数からは受け取らない。
- 変えるたびに版を残す。消すのは本人だけ。
"""
import asyncio
import json
import time
from contextlib import closing

from fastapi import HTTPException, Request

from .chat_tool_loop import OMITTED
from .delegation import parse_object
from .ownership import request_scope
from .remote_ops.masking import mask_secrets
from .textutil import estimate

NAME = 'update_work_plan'
STATES = {'todo': 'これから', 'doing': '作業中', 'done': '済み',
          'dropped': 'やめた'}
OPEN = ('todo', 'doing')
MAX_STEPS = 20
MAX_TITLE = 120
MAX_RESULT = 300
MAX_WRITTEN = 1100    # 書き留めの長さ（トークン）。会話の要約と同じ
KEEP = 20             # 1つのチャットに残す版の数
_START, _END = '\n<<作業計画>>\n', '\n<<作業計画ここまで>>'

_S = {'type': 'string'}
TOOL = {'type': 'function', 'function': {
    'name': NAME,
    'description': (
        '段階が3つ以上ある作業の計画を書く。始めるときと、段階が終わった'
        'とき・計画を変えるときに、全部の段階を書き直す。画面に出て、古い'
        'ツール結果が省かれても残る。分かったことは result に短く書く。'),
    'parameters': {
        'type': 'object', 'additionalProperties': False,
        'required': ['steps'], 'properties': {
            'steps': {'type': 'array', 'maxItems': MAX_STEPS, 'items': {
                'type': 'object', 'additionalProperties': False,
                'required': ['title', 'state'], 'properties': {
                    'title': _S,
                    'state': {**_S, 'enum': list(STATES)},
                    'result': {**_S, 'description':
                               '分かったこと・確かめた値・残った疑問。'
                               f'{MAX_RESULT}字まで'}}}},
            'reason': {**_S, 'description': '計画を変えたときの理由'}}}}}


class PlanError(ValueError):
    pass


def _clean(args):
    """モデルの引数を確かめて、残す形にする。"""
    steps = args.get('steps')
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise PlanError('steps は1〜%d件で書いてください' % MAX_STEPS)
    out = []
    for number, step in enumerate(steps, 1):
        title = step.get('title') if isinstance(step, dict) else None
        if not isinstance(title, str) or not title.strip():
            raise PlanError('%d番目の title が空です' % number)
        if step.get('state') not in STATES:
            raise PlanError('%d番目の state は %s のどれかにしてください' % (
                number, '・'.join(STATES)))
        result = step.get('result')
        out.append({'title': ' '.join(title.split())[:MAX_TITLE],
                    'state': step['state'],
                    'result': ' '.join(result.split())[:MAX_RESULT]
                    if isinstance(result, str) else ''})
    reason = args.get('reason')
    return out, ' '.join(reason.split())[:MAX_RESULT] \
        if isinstance(reason, str) else ''


class PlanStore:
    def __init__(self, db, clean=lambda text: text):
        self.db, self.clean = db, clean
        with closing(db()) as c:
            c.execute(
                'CREATE TABLE IF NOT EXISTS chat_plans('
                ' chat_id TEXT NOT NULL, revision INTEGER NOT NULL,'
                ' steps TEXT NOT NULL, reason TEXT, model TEXT,'
                ' created REAL NOT NULL, PRIMARY KEY(chat_id, revision))')
            c.commit()

    def get(self, chat_id):
        with closing(self.db()) as c:
            row = c.execute(
                'SELECT revision,steps,reason,model,created FROM chat_plans'
                ' WHERE chat_id=? ORDER BY revision DESC LIMIT 1',
                (chat_id,)).fetchone()
        if row is None:
            return None
        try:
            steps = json.loads(row[1])
        except ValueError:
            return None  # 読めない計画を、空の計画として渡さない
        return {'revision': row[0], 'steps': steps, 'reason': row[2],
                'model': row[3], 'updated': row[4],
                'open': any(s.get('state') in OPEN for s in steps)}

    def save(self, chat_id, args, model=None):
        steps, reason = _clean(args)
        for step in steps:
            step['title'] = self.clean(step['title'])
            step['result'] = self.clean(step['result'])
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM chats WHERE id=?',
                         (chat_id,)).fetchone() is None:
                raise PlanError('チャットが見つかりません')
            last = c.execute(
                'SELECT revision,steps FROM chat_plans WHERE chat_id=?'
                ' ORDER BY revision DESC LIMIT 1', (chat_id,)).fetchone()
            text = json.dumps(steps, ensure_ascii=False)
            if last is None or last[1] != text:
                revision = (last[0] if last else 0) + 1
                c.execute('INSERT INTO chat_plans VALUES (?,?,?,?,?,?)', (
                    chat_id, revision, text, self.clean(reason), model,
                    time.time()))
                c.execute('DELETE FROM chat_plans WHERE chat_id=?'
                          ' AND revision<=?', (chat_id, revision - KEEP))
            c.commit()
        return self.get(chat_id)

    def clear(self, chat_id):
        with closing(self.db()) as c:
            c.execute('DELETE FROM chat_plans WHERE chat_id=?', (chat_id,))
            c.commit()


def describe(plan, finished=False):
    """モデルへ渡し直す文。申告であることを先に書く。"""
    if not plan or not (plan['open'] or finished):
        return ''
    lines = ['作業計画（第%d版）。前に自分で書いた見込みで、実行の証拠では'
             'ない。済みの段階も、結論に使う値は必要なら確かめ直す。'
             % plan['revision']]
    for step in plan['steps']:
        lines.append('- [%s] %s%s' % (
            STATES[step['state']], step['title'],
            '：' + step['result'] if step['result'] else ''))
    return '\n'.join(lines)


def _without(content):
    start, end = content.find(_START), content.find(_END)
    return content[:start] + content[end + len(_END):] \
        if 0 <= start <= end else content


def _remove(messages):
    messages[:] = [m for m in messages if not (
        m.get('role') == 'user'
        and (m.get('content') or '').startswith(_START))]
    for message in messages:
        if message.get('role') == 'system':
            message['content'] = _without(message.get('content') or '')


def pin(messages, text):
    """前の回答から残っている計画を、最初の system に足す。"""
    _remove(messages)
    if not text:
        return
    text = _START + text + _END
    if messages and messages[0].get('role') == 'system':
        messages[0]['content'] = (messages[0].get('content') or '') + text
    else:
        messages.insert(0, {'role': 'system', 'content': text.strip()})


def place(messages, text):
    """作業の途中の計画を、最後の往復の前に置く。前の版は消す。

    最初の system を書き換えると、モデルが会話を先頭から読み直して遅くなる。
    """
    _remove(messages)
    if text:
        rounds = [i for i, m in enumerate(messages) if m.get('tool_calls')]
        messages.insert(rounds[-1] if rounds else len(messages),
                        {'role': 'user', 'content': _START + text + _END})


ASK = (
    '文脈がいっぱいになったため、これより前のツール結果の本文は、この後消える。'
    '依頼に答えるために要ることを、作業計画として書き残すこと。\n'
    '- 終わった段階は done にし、読んで分かった事実（名前・値・ファイルと行）を'
    ' result に全部書く。依頼が複数の物を対象にしているなら、1つを1段階にする。\n'
    '- まだの段階は todo で残す。対象の名前を省かない。\n'
    '- 読んでいないことは書かない。前の計画に書いた事実は引き継ぐ。')


def to_write_down(messages):
    """消す前に書き留めさせる会話。読み終えた結果が無ければ None。

    最後の往復は、モデルがまだ読んでいないので含めない。
    """
    rounds = [i for i, m in enumerate(messages) if m.get('tool_calls')]
    if not rounds or not any(
            m.get('role') == 'tool' and len(m.get('content') or '')
            > len(OMITTED) for m in messages[:rounds[-1]]):
        return None
    return messages[:rounds[-1]] + [{'role': 'user', 'content': ASK}]


def drop_written(messages):
    """書き留めた分の結果を、まとめて省く。"""
    last = max(i for i, m in enumerate(messages) if m.get('tool_calls'))
    for message in messages[:last]:
        if message.get('role') == 'tool' \
                and len(message.get('content') or '') > len(OMITTED):
            message['content'] = OMITTED


class PlanTurn:
    """1回の回答の間の受付。"""

    def __init__(self, store, chat_id, model):
        self.store, self.chat_id, self.model = store, chat_id, model

    def text(self):
        return describe(self.store.get(self.chat_id))

    async def write_down(self, complete, messages, tools, before):
        """読み終えた結果を計画へ書かせる。書けたら計画、だめなら None。

        before は直前の推論の予算。同じ道具と同じ文脈の大きさで頼む。変えると、
        モデルの読み込みか、会話の読み直しからになる。
        失敗しても作業は止めない。呼び出し側が、これまでどおり古い順に省く。
        """
        asked = to_write_down(messages)
        if asked is None:
            return None
        written = parse_object(await complete(
            self.model, asked, 'summary', tools=tools,
            format=TOOL['function']['parameters'], resolved_plan={
                **before, 'think': False, 'options': {
                    **before['options'], 'num_predict': max(256, min(
                        MAX_WRITTEN, before['options']['num_predict']
                        - estimate(ASK)))}}))
        _, plan = await asyncio.to_thread(
            self.execute, written if isinstance(written, dict) else {})
        if plan is not None:
            drop_written(messages)
            # 全部済みでも渡す。回答に使う事実が、ここにしか残っていない。
            place(messages, describe(plan, finished=True))
        return plan

    def execute(self, args):
        """(モデルへ返す結果, 画面へ出す計画)。直せる失敗は理由を返す。"""
        try:
            plan = self.store.save(self.chat_id, args, self.model)
        except PlanError as e:
            return {'error': str(e)}, None
        return {'revision': plan['revision'], 'remaining': sum(
            s['state'] in OPEN for s in plan['steps'])}, plan


def install(S):
    # 秘密の値を、計画へ写して残さない。
    S.plans = PlanStore(S.db, mask_secrets)

    def owned(request, id):
        with closing(S.db()) as c:
            S.get_chat(c, id, request_scope(request))

    @S.app.get('/api/chats/{id}/plan')
    def chat_plan(id: str, request: Request):
        owned(request, id)
        return {'plan': S.plans.get(id)}

    @S.app.delete('/api/chats/{id}/plan')
    def clear_plan(id: str, request: Request):
        owned(request, id)
        if S.plans.get(id) is None:
            raise HTTPException(404, '作業計画はありません')
        S.plans.clear(id)
        return {'ok': True}
