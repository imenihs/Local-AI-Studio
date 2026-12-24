# -*- coding: utf-8 -*-
"""編集する場所が1つに決まらないときの説明（実行能力設計 §97、設計ID H-01・H-02）。

「一致しない」だけでは、小さなモデルは同じパッチを出し直し続けた（実モデルで
確認）。どの編集の、どの文字が違うのかと、直し方を返す。

- 探すのは説明のためだけで、近い場所へ編集を当てることはしない。
- 今の中身は、str() には入れない。ジョブの記録・計画・ログにも残る文だから。
  その相手が同じファイルを読める場合だけ、入口が explain() で足す。
"""
import json
import unicodedata
from difflib import SequenceMatcher

GRAM = 3             # 近い場所を探すときに比べる文字数
MAX_TEXT = 200_000   # これより大きい中身は探さない（編集できる大きさと同じ）
MAX_OLD = 4000       # 探すのに使う old の長さ
MAX_COMPARE = 600    # 1文字ずつ比べる長さ
MIN_ALIKE = 0.5      # これより似ていなければ「近い」と言わない
SHOWN_DIFFS = 3
SHOWN_LINES = 5
SHOWN_TEXT = 400     # 返す中身の長さ。チャットのエラーは1000字で切れる
LEAD = 'Edit anchor must match exactly once'


class EditMismatch(ValueError):
    """old が、今の中身のちょうど1か所に一致しなかった。"""

    def __init__(self, text, old, index=0, original=None, file=None):
        super().__init__(LEAD)
        self.text, self.old = text, old
        self.index, self.file = index, file
        self.count = text.count(old)
        # 前の編集を当てたせいで消えた場所か。直す相手は old ではなく編集の順番。
        self.replaced = self.count == 0 and original is not None \
            and original.count(old) > 0
        self.lead = LEAD
        # 中身の出どころ。読んでよいかを、入口が確かめるのに使う。
        self.workspace = self.candidate = None

    def __str__(self):
        where = 'edits[%d]' % self.index
        if self.file:
            where = '%s の %s' % (self.file, where)
        if self.count > 1:
            why = 'old が複数の場所に一致する。前後の行を足して、1か所に決める'
        elif self.replaced:
            why = ('old は、前の edits を当てた後の中身には無い。前の edits と'
                   '重なる変更は、1つの edits にまとめる')
        else:
            why = 'old が今の中身に見つからない'
        return '%s: %s の %s' % (self.lead, where, why)

    def explain(self, readable):
        """相手が中身を読めるなら、違う所と直し方を足す。"""
        if not readable:
            return str(self)
        from .remote_ops.masking import mask_secrets
        return mask_secrets(str(self) + '。' + self._detail())

    def _detail(self):
        if self.count > 1:
            lines, at = [], self.text.find(self.old)
            while at >= 0 and len(lines) < SHOWN_LINES:
                lines.append(str(_line(self.text, at)))
                at = self.text.find(self.old, at + len(self.old))
            return '%dか所: %s行目%s' % (
                self.count, '・'.join(lines),
                ' など' if self.count > len(lines) else '')
        found = None if self.replaced else nearest(self.text, self.old)
        if self.replaced:
            return ''
        if found is None:
            return '似た場所も無いので、ファイルを読み直して old を作り直す'
        diffs = '、'.join('指定は %s だが実際は %s' % pair
                         for pair in found['differences'])
        span = '%d行目' % found['start'] if found['start'] == found['end'] \
            else '%d〜%d行目' % (found['start'], found['end'])
        return ('いちばん近いのは%s。違う所: %s。変えたいのがここなら、違う'
                '文字を実際のとおりに直す。その行を変えないなら、old と new の'
                '両方からその行を外し、変える行だけにする。今の中身%s: %s' % (
                    span, diffs, '（一部）' if found['cut'] else '',
                    _show(found['text'])))


def _line(text, position):
    return text.count('\n', 0, position) + 1


def _show(value):
    """見分けにくい文字（改行・タブ・全角空白など）を、分かる形で書く。"""
    shown = json.dumps(value, ensure_ascii=False)
    return ''.join(
        '\\u%04x' % ord(c) if c != ' ' and ord(c) < 0x10000
        and unicodedata.category(c) in ('Zs', 'Cf', 'Zl', 'Zp') else c
        for c in shown)


def _around(text, old):
    """old にいちばん似た所の位置を、短い文字列の並びから見つける。

    1行が長いファイルや、文字が足し引きされた場合にも効くように、行では
    なく、位置のずれが同じものを数える。
    """
    grams = {}
    for i in range(len(old) - GRAM + 1):
        gram = old[i:i + GRAM]
        if gram.strip():
            grams.setdefault(gram, [])
            if len(grams[gram]) < 8:
                grams[gram].append(i)
    if not grams:
        return None
    width = max(32, len(old) // 4)
    seen = {}
    for i in range(len(text) - GRAM + 1):
        gram = text[i:i + GRAM]
        for offset in grams.get(gram, ()):
            seen.setdefault((i - offset) // width, set()).add(gram)
    best, score = None, 0
    for bucket, own in seen.items():
        # ずれの境目をまたぐことがあるので、隣と合わせて数える。
        count = len(own | seen.get(bucket + 1, set()))
        if count > score:
            best, score = bucket, count
    if score < len(grams) * MIN_ALIKE:
        return None
    return max(0, best * width), min(
        len(text), (best + 2) * width + len(old) + width)


def _focus(part, old):
    """長い old は、最初に違う行の前後だけに絞る。part の中での位置も返す。"""
    if len(old) <= MAX_COMPARE:
        return 0, part, old, False
    have, want = part.splitlines(True), old.splitlines(True)
    for tag, a1, a2, b1, b2 in SequenceMatcher(
            None, have, want, False).get_opcodes():
        # 先頭の挿入は old より前の行で、違いではない。
        if tag == 'equal' or b1 == b2 == 0:
            continue
        a, b = max(0, a1 - 1), max(0, b1 - 1)
        return (sum(map(len, have[:a])),
                ''.join(have[a:a2 + 1])[:MAX_COMPARE * 2],
                ''.join(want[b:b2 + 1])[:MAX_COMPARE], True)
    return 0, part[:MAX_COMPARE * 2], old[:MAX_COMPARE], True


def nearest(text, old):
    """いちばん近い場所と、違う所。似た所が無ければ None。"""
    if len(text) > MAX_TEXT or len(old) < GRAM:
        return None
    area = _around(text, old[:MAX_OLD])
    if area is None:
        return None
    offset, part, want, cut = _focus(text[area[0]:area[1]], old[:MAX_OLD])
    offset += area[0]
    blocks = [b for b in SequenceMatcher(
        None, part, want, False).get_matching_blocks() if b.size >= GRAM]
    if not blocks or sum(b.size for b in blocks) < len(want) * MIN_ALIKE:
        return None
    first, last = blocks[0], blocks[-1]
    # 前後の端は、比べる範囲の外まで広げない。old の側に余りがあるときだけ、
    # 同じ長さの分を実際の側から出す。
    begin = max(0, first.a - first.b)
    end = min(len(part), last.a + last.size
              + len(want) - last.b - last.size)
    differences = []

    def differ(a1, a2, b1, b2):
        if part[a1:a2] != want[b1:b2] and len(differences) < SHOWN_DIFFS:
            differences.append((
                _show(want[max(0, b1 - 6):b2 + 6][:80]),
                _show(part[max(begin, a1 - 6):min(end, a2 + 6)][:80])))

    differ(begin, first.a, 0, first.b)
    for one, two in zip(blocks, blocks[1:]):
        differ(one.a + one.size, two.a, one.b + one.size, two.b)
    differ(last.a + last.size, end, last.b + last.size, len(want))
    if not differences:
        return None
    start_at, end_at = offset + begin, max(offset + begin, offset + end - 1)
    line_from = text.rfind('\n', 0, start_at) + 1
    line_to = text.find('\n', end_at)
    lines = text[line_from:len(text) if line_to < 0 else line_to]
    if len(lines) > SHOWN_TEXT:
        # 長い行は、違う所の近くだけを出す。
        lines, cut = text[start_at:start_at + SHOWN_TEXT], True
    return {'start': _line(text, start_at), 'end': _line(text, end_at),
            'differences': differences, 'text': lines, 'cut': cut}


def may_read(error, judge, config):
    """この相手が、比べた中身を今読めるか。判断できなければ読めない扱い。

    judge は、読むための道具の名前と引数から共通判定を返す関数。毎回の確認が
    要る設定なら、確認なしに中身を見せない。
    """
    from .permission_status import effective_permission
    if not effective_permission(config.get('development', {}),
                                'allow_source_read'):
        return False
    try:
        decision = judge('read_candidate_source', {
            'id': error.candidate, 'file': error.file}) \
            if error.candidate else judge('read_workspace_source', {
                'workspace': error.workspace or 'self', 'file': error.file})
        return bool(decision['allowed']
                    and not decision['confirmation_required'])
    except Exception:  # 判定できない理由は、編集の失敗の説明には要らない
        return False


def explained(call, judge, config):
    """call を実行し、場所が決まらない失敗には、読める範囲の説明を付ける。"""
    try:
        return call()
    except EditMismatch as e:
        raise ValueError(e.explain(may_read(e, judge, config))) from e
