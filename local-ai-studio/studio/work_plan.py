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
import re
import time
from contextlib import closing

from fastapi import HTTPException, Request

from . import chat_versions
from .chat_tool_loop import OMITTED, removable
from .delegation import parse_object
from .materials import question_of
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


def _clean(args, written=False):
    """モデルの引数を確かめて、残す形にする。

    分かったことは、長くても切らない。切ると、読んだ結果を消した後に、要る事実だけが
    残っていないことになる。長すぎれば理由を返す。written は書き留めさせた計画で、
    長さは生成の上限で決まっている。
    """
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
                    'result': ' '.join(result.split())
                    if isinstance(result, str) else ''})
    if not written and estimate(
            ''.join(s['result'] for s in out)) > MAX_WRITTEN:
        raise PlanError('分かったこと（result）が長すぎます。1段階を%d字までに'
                        'してください' % MAX_RESULT)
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
                ' created REAL NOT NULL, base INTEGER,'
                ' PRIMARY KEY(chat_id, revision))')
            # base は、書いた時の会話の最後の発言。質問を直したとき、どちらの
            # やり取りの計画かを分ける（§119）。前の版の計画は空のまま。
            if 'base' not in {r[1] for r in c.execute(
                    'PRAGMA table_info(chat_plans)')}:
                c.execute('ALTER TABLE chat_plans ADD COLUMN base INTEGER')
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

    def save(self, chat_id, args, model=None, written=False, edited=None):
        """edited は直している質問の番号。答えができるまで、別の名札で持つ。"""
        name = chat_id if edited is None else chat_versions.editing(chat_id)
        steps, reason = _clean(args, written)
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
                ' ORDER BY revision DESC LIMIT 1', (name,)).fetchone()
            text = json.dumps(steps, ensure_ascii=False)
            if last is None or last[1] != text:
                revision = (last[0] if last else 0) + 1
                c.execute(
                    'INSERT INTO chat_plans(chat_id,revision,steps,reason,'
                    'model,created,base) VALUES (?,?,?,?,?,?,?)', (
                        name, revision, text, self.clean(reason), model,
                        time.time(),
                        chat_versions.before(c, chat_id, edited)))
                c.execute('DELETE FROM chat_plans WHERE chat_id=?'
                          ' AND revision<=?', (name, revision - KEEP))
            c.commit()
        return self.get(name)

    def clear(self, chat_id):
        with closing(self.db()) as c:
            c.execute('DELETE FROM chat_plans WHERE chat_id IN (?,?)',
                      (chat_id, chat_versions.editing(chat_id)))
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
    '文脈がいっぱいになったため、これより前の長いツール結果の本文は、この後消える。'
    '依頼に答えるために要るものを残すこと。\n'
    '- needs: 依頼に答えるには、何と何が分かればよいかを短く並べる。値が複数ある'
    'ときは、どれを使うかを決めているものも入れる。\n'
    '- keep: 読んだファイルごとに、needs のそれぞれに答える行の番号を lines に'
    '並べる。値・名前・条件を決めている行を挙げ、関係の無い行は入れない。その行の'
    '原文と、それを囲む if や関数の頭だけが、そのまま残る。読んだファイルは1つも'
    '落とさない。前に残した行は、挙げなくても残る。\n'
    '- steps: 終わった段階は done、まだの段階は todo。result には、行では残せない'
    'こと（コマンドやジョブの結果など）だけを書く。読んだ結果の解釈や結論は'
    '書かない。')
_SHAPE = TOOL['function']['parameters']
# 範囲でなく行の番号で選ばせる。範囲だと、離れた値を拾うのに間の行まで残り、
# 容量を使い切って、後のファイルの値が消える（§120）。
KEEP_SHAPE = {
    **_SHAPE, 'required': ['needs', 'keep', 'steps'], 'properties': {
        # 先に書かせると、値だけを残して、どれを使うかの行を落とすことが減る。
        'needs': {'type': 'array', 'maxItems': 6, 'items': _S},
        'keep': {'type': 'array', 'maxItems': 30, 'items': {
            'type': 'object', 'additionalProperties': False,
            'required': ['file', 'lines'], 'properties': {
                'file': _S, 'lines': {
                    'type': 'array', 'maxItems': 40,
                    'items': {'type': 'integer'}}}}},
        **_SHAPE['properties']}}
_BRANCH = re.compile(r'\W*(else|elif|elseif|except|catch|finally)\b')
# 語の1つか値だけが違う行を、同じ形の行とみなす。
_WORD = re.compile(r'"[^"]*"|\'[^\']*\'|\d+(?:\.\d+)?|[A-Z]?[a-z]+'
                   r'|[A-Z]+(?![a-z])|[^\W\d_a-zA-Z]+|[^\w\s]|_')
SAME_SHAPE = 8     # これより多いのは、候補でなく一覧や決まり文句（§120）
ASKED_CHARS = 4    # 質問と行の言葉が、この字数以上同じなら足す
KEPT_CHARS = 8000  # 残す原文の合計。ツール結果1件分と同じ
_KEPT = '\n<<残した原文>>\n'


def _numbered(text):
    """「番号│本文」の行だけを、{番号: 本文} にする。"""
    lines = {}
    for line in text.splitlines():
        number, mark, body = line.partition('│')
        if mark and number.isdecimal():
            lines[int(number)] = body
    return lines


def _kept_before(messages):
    """前に残した原文。{ファイル: {行番号: 本文}}、古い順。"""
    kept = {}
    for message in messages:
        text = message.get('content') or ''
        if message.get('role') == 'user' and text.startswith(_KEPT):
            for part in text.split('\n■ ')[1:]:
                kept[part.partition('\n')[0]] = _numbered(part)
    return kept


def _seen_lines(messages, hits=True):
    """ツールの結果としてモデルに渡した原文。{ファイル: {行番号: 本文}}。

    hits を外すと、検索で当たっただけの行を除く。
    """
    seen = {}
    for message in messages:
        text = message.get('content') or ''
        if message.get('role') != 'tool':
            continue
        try:
            result = json.loads(text)
        except ValueError:
            continue
        if not isinstance(result, dict):
            continue
        data = result.get('data')
        data = data if isinstance(data, dict) else {}
        read = [(result.get('file'), result.get('text')),
                (data.get('path'), data.get('content'))] + [
            (item.get('path'), item.get('content'))
            for item in data.get('files') or [] if isinstance(item, dict)]
        for name, body in read:
            if isinstance(name, str) and isinstance(body, str):
                seen.setdefault(name, {}).update(_numbered(body))
        found = (result.get('matches') or []) + (data.get('matches') or [])
        for hit in found if hits else []:
            if isinstance(hit, dict) and type(hit.get('line')) is int:
                # 検索の抜粋は行の一部のことがある。読んだ本文を優先する。
                seen.setdefault(hit.get('path'), {}).setdefault(
                    hit['line'], hit.get('excerpt') or '')
    return seen


def _with_heads(lines, chosen):
    """選んだ行と、それを囲む行（if や関数の頭）。字下げで見分ける。

    モデルに任せると、値やボタンの行だけを挙げ、条件の行を落とすことがある。
    """
    numbers = set(chosen)
    for start in chosen:
        text = lines[start].expandtabs(4)
        depth, number = len(text) - len(text.lstrip()), start - 1
        while depth > 0 and number in lines:
            text = lines[number].expandtabs(4)
            indent = len(text) - len(text.lstrip())
            if text.strip() and indent < depth:
                numbers.add(number)
                # else の側なら、同じ深さの if まで見る。
                depth = indent + bool(_BRANCH.match(text))
            number -= 1
    return {n: lines[n] for n in numbers}


def _shape(line):
    text = line.expandtabs(4)
    return len(text) - len(text.lstrip()), [
        '0' if word[0].isdigit() else "''"
        if word[0] in '"\'' and len(word) > 1 else word
        for word in _WORD.findall(text)]


def _with_same_shape(lines, chosen):
    """選んだ行と、同じ形の行（段Aの値を選んだら、段B・段Cの値も）。

    どの値を使うかは、思考を切った書き留めでは決められない。使う段を書いた行を
    選んだ直後に、別の段の値を選ぶ。候補を残し、答えるときに決めさせる。
    """
    numbers = set(chosen)
    shapes = {n: _shape(text) for n, text in lines.items()}
    for start in chosen:
        depth, words = shapes[start]
        if sum(w[0].isalnum() or w == "''" for w in words) < 2:
            continue  # 閉じ括弧だけのような行は、どこにでもある。
        same = [n for n, (other, theirs) in shapes.items()
                if other == depth and len(theirs) == len(words)
                and lines[n].strip() != lines[start].strip()
                and sum(a != b for a, b in zip(words, theirs)) <= 1]
        if len(same) <= SAME_SHAPE:
            numbers.update(same)
    return numbers


def _question(messages):
    """いま答えている質問の文。"""
    for message in reversed(messages):
        text = message.get('content') or ''
        if message.get('role') == 'user' and text != ASK \
                and not text.startswith((_START, _KEPT)):
            return question_of(text)
    return ''


def _shared(question, line):
    """質問と行に共通する言葉。ひらがなだけの「ていない」などは数えない。"""
    at = 0
    while at < len(line):
        end = at
        while end < len(line) and line[at:end + 1] in question:
            end += 1
        word = line[at:end].strip()
        if len(word) >= ASKED_CHARS and re.search(r'[^\W\d_ぁ-ん]', word):
            yield word
        at = max(end, at + 1)


def _asked_lines(question, lines):
    """質問の言葉がそのまま出ている行。

    「問い合わせ先も教えて」と頼まれたのに、その行をどのファイルからも挙げない
    ことがある。何行にも出る言葉は、行を選ぶ手がかりにならないので使わない。
    """
    words = {w for text in lines.values() for w in _shared(question, text)}
    found = ([n for n, text in lines.items() if w in text] for w in words)
    return {n for hits in found if len(hits) <= SAME_SHAPE for n in hits}


def excerpts(messages, keep):
    """残す行の原文。渡していない行は、選ばれても出さない（§120）。

    モデルの言葉で書き残すと、間違えた解釈が事実として残る。前に残した行は、
    選び直させずに残す。選び直すたびに、要る行が落ちていく。
    """
    question = _question(messages)
    asked = [{'file': name, 'lines': sorted(_asked_lines(question, lines))}
             for name, lines in _seen_lines(messages, hits=False).items()]
    kept = _choose(messages, asked + (keep if isinstance(keep, list) else []),
                   _with_same_shape)
    if _size(kept) > KEPT_CHARS:
        # 入り切らないなら、足した行より、モデルが選んだ行を優先する。
        kept = _choose(messages, keep, lambda lines, chosen: chosen)
    return _fitted(kept)


def _size(kept):
    return sum(len('%d│%s' % line) for lines in kept.values()
               for line in lines.items())


def _choose(messages, keep, widen):
    seen, kept = _seen_lines(messages), _kept_before(messages)
    for item in keep if isinstance(keep, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get('file'), str) \
                or not isinstance(item.get('lines'), list):
            continue
        name = item['file']
        lines = seen.get(name) or {}
        chosen = _with_heads(lines, widen(lines, [
            n for n in item['lines'] if type(n) is int and n in lines]))
        if chosen:  # 選んだファイルを新しい方へ移す。
            kept[name] = {**kept.pop(name, {}), **chosen}
    return kept


def _fitted(kept):
    parts = {name: ['%d│%s' % (n, lines[n]) for n in sorted(lines)]
             for name, lines in kept.items()}
    size, dropped = sum(len(t) for p in parts.values() for t in p), []
    while size > KEPT_CHARS and len(parts) > 1:  # 古いファイルから省く。
        dropped.append(next(iter(parts)))
        size -= sum(map(len, parts.pop(dropped[-1])))
    if size > KEPT_CHARS:  # 1つで超えるときは、後ろの行を省く。
        (name, lines), = parts.items()
        dropped.append(name)
        while size > KEPT_CHARS:
            size -= len(lines.pop())
    out = [line for name, lines in parts.items()
           for line in ['■ ' + name, *lines]]
    if dropped:
        out.append('（容量のため省いた分がある: %s。使うなら読み直す）'
                   % '、'.join(dropped))
    return '\n'.join(out)


def to_write_down(messages):
    """消す前に書き留めさせる会話。頼む意味が無ければ None。

    最後の往復は、モデルがまだ読んでいないので含めない。消して空く量が、
    書き留める量より少ないときも頼まない（ファイルの一覧だけのときなど）。
    """
    rounds = [i for i, m in enumerate(messages) if m.get('tool_calls')]
    if not rounds or sum(
            estimate(m['content']) for m in messages[:rounds[-1]]
            if removable(m)) <= MAX_WRITTEN:
        return None
    return messages[:rounds[-1]] + [{'role': 'user', 'content': ASK}]


def drop_written(messages, kept):
    """書き留めた分の結果を、まとめて省き、残す原文と入れ替える。"""
    messages[:] = [m for m in messages if not (
        m.get('role') == 'user'
        and (m.get('content') or '').startswith(_KEPT))]
    last = max(i for i, m in enumerate(messages) if m.get('tool_calls'))
    for message in messages[:last]:
        if removable(message):
            message['content'] = OMITTED
    if kept:
        messages.insert(last, {'role': 'user', 'content': (
            _KEPT + '前に読んだ原文のうち、根拠になる行。\n' + kept)})


class PlanTurn:
    """1回の回答の間の受付。"""

    def __init__(self, store, chat_id, model, edited=None):
        self.store, self.chat_id, self.model = store, chat_id, model
        self.edited = edited

    def text(self):
        return describe(self.store.get(
            self.chat_id if self.edited is None
            else chat_versions.editing(self.chat_id)))

    async def write_down(self, complete, messages, tools, before):
        """読み終えた結果を、残す行と計画にさせる。書けたら計画、だめなら None。

        before は直前の推論の予算。同じ道具と同じ文脈の大きさで頼む。変えると、
        モデルの読み込みか、会話の読み直しからになる。
        失敗しても作業は止めない。呼び出し側が、これまでどおり古い順に省く。
        """
        asked = to_write_down(messages)
        if asked is None:
            return None
        written = parse_object(await complete(
            self.model, asked, 'summary', tools=tools,
            format=KEEP_SHAPE, resolved_plan={
                **before, 'think': False, 'options': {
                    **before['options'], 'num_predict': max(256, min(
                        MAX_WRITTEN, before['options']['num_predict']
                        - estimate(ASK)))}}))
        written = written if isinstance(written, dict) else {}
        written.pop('needs', None)
        kept = excerpts(asked, written.pop('keep', None))
        _, plan = await asyncio.to_thread(self.execute, written, True)
        if plan is not None:
            drop_written(messages, kept)
            # 全部済みでも渡す。回答に使う事実が、ここにしか残っていない。
            place(messages, describe(plan, finished=True))
        return plan

    def execute(self, args, written=False):
        """(モデルへ返す結果, 画面へ出す計画)。直せる失敗は理由を返す。"""
        try:
            plan = self.store.save(self.chat_id, args, self.model, written,
                                   self.edited)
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
