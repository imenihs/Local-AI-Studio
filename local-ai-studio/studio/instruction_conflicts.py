# -*- coding: utf-8 -*-
"""指示ファイル同士の矛盾を、機械的に判定できる範囲だけ検出する。

自然言語の意味的矛盾を完全判定することはできない。本モジュールは
誤検出を抑えるため、対象（subject）が正規化後に完全一致する明示的な
肯定／否定・必須／禁止、同じ対象への数値上限・下限・固定値の相違、
改行コード等の形式指定の相違だけを決定的ルールで拾う。

引用・例示・コードブロック・条件付き・例外・否定の否定・疑問文は
判定対象から外す（外した文に含まれる矛盾は未検出として残る）。
同義語の言い換え（例:「タブ」と「tab」）や文脈依存の矛盾も検出
できない。検出結果には本文を引用せず、ファイル・行・対象・極性
（または値）という短い根拠だけを入れる。指示本文や秘密をログへ
余計に出さないためである。
"""
import re
import unicodedata
from pathlib import PurePosixPath

MAX_CONFLICTS = 20

# 例示・引用・条件・例外を示す文は、規則そのものではない可能性が
# 高いため判定から外す。取りこぼしは未検出として残る。
_SKIP_MARKERS = (
    '例えば', 'たとえば', '例:', '例：', 'e.g.', 'for example',
    'サンプル', '引用', '例文', '例である', 'という記述', 'と書く', 'ただし', '例外', '場合', 'ときは', '時は',
    'unless', 'except', 'if ', 'when ',
)
# 否定の否定・「必須ではない」等は極性を単純化できないため外す。
_DOUBLE_NEGATIVE = re.compile(
    r'(禁止|必須|必要|不要|使う|使用|する|して)(では|じゃ)ない'
    r'|しないことはない|なくはない|not\s+(?:forbidden|required|prohibited)',
    re.I)


def _normalize_subject(raw):
    """対象表現を比較用に正規化する。曖昧な長い句は対象にしない。"""
    text = unicodedata.normalize('NFKC', raw or '')
    # 文の前置き（「〜では」「〜において」等）より後ろだけを対象にする。
    for sep in ('。', '、', ':', '：', ';', '；'):
        if sep in text:
            text = text.rsplit(sep, 1)[-1]
    text = re.sub(r'^(?:[-*+]\s+|\d+[.)]\s+|#+\s*)', '', text.strip())
    text = re.sub(r'^(?:必ず|常に|原則として|基本的に)\s*', '', text)
    text = text.strip(' \t「」『』"\'`')
    # 「Xの使用」「Xを使用」形式は対象を X に寄せる。
    text = re.sub(r'(?:の使用|の利用|を使用|を利用)$', '', text)
    text = re.sub(r'\s+', ' ', text).strip().casefold()
    if not 2 <= len(text) <= 40:
        return None
    if any(c in text for c in '。!?？\n'):
        return None
    return text


def _clean_line(line):
    """判定対象行を整える。対象外なら None。"""
    stripped = line.strip()
    if not stripped or stripped.startswith('>'):
        return None  # 空行・引用行は規則として扱わない
    if stripped.endswith(('?', '？')):
        return None
    lowered = stripped.casefold()
    if any(marker in lowered for marker in _SKIP_MARKERS):
        return None
    if _DOUBLE_NEGATIVE.search(stripped):
        return None
    # インラインコードの記号だけ外し、中の対象名は残す。
    return stripped.replace('`', '')


# 肯定（必須・使用）と否定（禁止・不使用）の明示パターン。
# 対象が完全一致した場合だけ矛盾にするため、抽出は保守的に行う。
_POLARITY_PATTERNS = (
    # Xは必須 / Xが禁止 / Xは不要 など
    (re.compile(r'^(.+?)(?:は|が)(必須|必要|不可欠)(?:である|です|だ)?[。.\s]*$'),
     'required'),
    (re.compile(r'^(.+?)(?:は|が)(禁止|不可|不要|許容されない|認められない)'
                r'(?:である|です|だ)?[。.\s]*$'), 'forbidden'),
    # Xの使用は禁止 / Xの使用を必須とする など
    (re.compile(r'^(.+?)の(?:使用|利用)(?:は|を)(禁止|不可)'), 'forbidden'),
    (re.compile(r'^(.+?)の(?:使用|利用)(?:は|を)(必須|必要)'), 'required'),
    # Xを使うこと / Xを使用する / Xを用いること
    (re.compile(r'^(.+?)を(?:使う|使用する|用いる)(?:こと)?[。.\s]*$'),
     'required'),
    (re.compile(r'^(.+?)を(?:使わない|使用しない|用いない)(?:こと)?[。.\s]*$'),
     'forbidden'),
    # Xすること / Xしてはいけない（動詞句が対象）
    (re.compile(r'^(.+?)すること[。.\s]*$'), 'required'),
    (re.compile(r'^(.+?)(?:してはいけない|してはならない|しないこと)[。.\s]*$'),
     'forbidden'),
    (re.compile(r'^(.+?)(?:しなければならない|しなければいけない)[。.\s]*$'),
     'required'),
    # 英語: X is required / X is forbidden / must use X / never use X など
    (re.compile(r'^(.+?)\s+is\s+(?:required|mandatory)\b', re.I), 'required'),
    (re.compile(r'^(.+?)\s+is\s+(?:forbidden|prohibited|not allowed)\b', re.I),
     'forbidden'),
    (re.compile(r'^(?:must|shall|always)\s+use\s+(.+?)[.\s]*$', re.I),
     'required'),
    (re.compile(r'^(?:must not|shall not|never|do not|don\'t)\s+use\s+(.+?)[.\s]*$',
                re.I), 'forbidden'),
    (re.compile(r'^use\s+(.+?)[.\s]*$', re.I), 'required'),
)

# 数値指定: 同じ対象・単位への上限／下限／固定値。
_NUMERIC_PATTERNS = (
    (re.compile(r'^(.+?)(?:は|を|が)?\s*(\d+(?:\.\d+)?)\s*'
                r'(文字|行|個|件|kb|mb|秒|分|%|px)?\s*(以内|以下|まで|上限)'),
     'max'),
    (re.compile(r'^(.+?)(?:は|を|が)?\s*(\d+(?:\.\d+)?)\s*'
                r'(文字|行|個|件|kb|mb|秒|分|%|px)?\s*(以上|最低)'),
     'min'),
    (re.compile(r'^(.+?)(?:は|を)\s*(\d+(?:\.\d+)?)\s*'
                r'(文字|行|個|件|kb|mb|秒|分|%|px)?\s*'
                r'(?:ちょうど|固定|とすること|にすること|とする)'),
     'exact'),
    (re.compile(r'^(?:maximum|max)\s+(.+?)\s*(?:is|:|=)?\s*(\d+(?:\.\d+)?)'
                r'\s*(chars?|lines?|kb|mb|seconds?|%)?', re.I), 'max'),
    (re.compile(r'^(.+?)\s+(?:at most|no more than)\s+(\d+(?:\.\d+)?)'
                r'\s*(chars?|lines?|kb|mb|seconds?|%)?', re.I), 'max'),
    (re.compile(r'^(.+?)\s+(?:at least|minimum of)\s+(\d+(?:\.\d+)?)'
                r'\s*(chars?|lines?|kb|mb|seconds?|%)?', re.I), 'min'),
)

# 形式指定: 改行コード・文字コード・インデント方式の固定値。
_FORMAT_PATTERNS = (
    (re.compile(r'^(改行コード|line endings?)(?:は|を)\s*(LF|CRLF|CR)(?![A-Za-z])', re.I),
     'line_ending'),
    (re.compile(r'^(文字コード|エンコーディング|encoding)(?:は|を)\s*'
                r'(UTF-8|UTF-16|Shift[_-]?JIS|EUC-JP|ASCII)(?![A-Za-z0-9])', re.I),
     'encoding'),
    (re.compile(r'^(インデント|indent(?:ation)?)(?:は|を|に)\s*'
                r'(タブ|tabs?|スペース\s*\d+|spaces?\s*\d+)', re.I),
     'indent'),
)


def _statements(path, text):
    """1ファイル分の明示的指定を抽出する。本文は保持しない。"""
    out = []
    in_fence = False
    for lineno, raw_line in enumerate((text or '').splitlines(), 1):
        if raw_line.strip().startswith(('```', '~~~')):
            in_fence = not in_fence
            continue
        if in_fence:
            continue  # コードブロック内は例示として扱わない
        line = _clean_line(raw_line)
        if line is None:
            continue
        for pattern, polarity in _POLARITY_PATTERNS:
            match = pattern.match(line)
            if not match:
                continue
            subject = _normalize_subject(match.group(1))
            if subject:
                out.append({'kind': 'polarity', 'subject': subject,
                            'polarity': polarity, 'path': path,
                            'line': lineno})
            break
        for pattern, bound in _NUMERIC_PATTERNS:
            match = pattern.match(line)
            if not match:
                continue
            subject = _normalize_subject(match.group(1))
            if subject:
                unit = (match.group(3) or '').casefold()
                out.append({'kind': 'numeric', 'subject': subject,
                            'bound': bound, 'value': float(match.group(2)),
                            'unit': unit, 'path': path, 'line': lineno})
            break
        for pattern, fmt in _FORMAT_PATTERNS:
            match = pattern.match(line)
            if not match:
                continue
            value = re.sub(r'[\s_-]+', '', match.group(2)).casefold()
            out.append({'kind': 'format', 'subject': fmt, 'value': value,
                        'path': path, 'line': lineno})
            break
    return out


def _applies_together(path_a, path_b):
    """同じ対象ファイルへ両方効く配置か（同一／親子ディレクトリ）。"""
    dir_a = PurePosixPath(path_a).parent.parts
    dir_b = PurePosixPath(path_b).parent.parts
    if dir_a == ('.',):
        dir_a = ()
    if dir_b == ('.',):
        dir_b = ()
    shorter, longer = sorted((dir_a, dir_b), key=len)
    return longer[:len(shorter)] == shorter


def _public(statement, keys):
    return {key: statement[key] for key in keys}


def detect_instruction_conflicts(entries):
    """指示ファイル群から機械的に検出できる矛盾だけを返す。

    entries は {'path': 相対パス, 'text' または 'content': 本文} の列。
    戻り値は本文を含まない根拠（対象・極性／値・ファイル・行）の列で、
    最大 MAX_CONFLICTS 件。検出できない意味的矛盾は含まれない
    （「矛盾なし」ではなく「機械的検出なし」として扱うこと）。
    """
    statements = []
    for entry in entries or []:
        if not isinstance(entry, dict) or not entry.get('path'):
            continue
        text = entry.get('text')
        if text is None:
            text = entry.get('content')
        if isinstance(text, str):
            statements.extend(_statements(str(entry['path']), text))
    conflicts = []

    def add(conflict):
        if len(conflicts) < MAX_CONFLICTS:
            conflicts.append(conflict)

    # 肯定と否定: 同じ対象へ required と forbidden が両方ある場合。
    by_subject = {}
    for st in statements:
        if st['kind'] == 'polarity':
            by_subject.setdefault(st['subject'], []).append(st)
    for subject, group in sorted(by_subject.items()):
        required = [s for s in group if s['polarity'] == 'required']
        forbidden = [s for s in group if s['polarity'] == 'forbidden']
        for req in required:
            hit = next((f for f in forbidden
                        if _applies_together(req['path'], f['path'])), None)
            if hit:
                add({'kind': 'polarity', 'subject': subject,
                     'a': _public(req, ('path', 'line', 'polarity')),
                     'b': _public(hit, ('path', 'line', 'polarity'))})
                break

    # 数値: 同じ対象・単位で上限同士／下限同士／固定値同士が違う、
    # または下限が上限を超える場合。上限の相違は「厳しい方で満たせる」
    # 場合でも指定として食い違うため、判断を仰ぐ対象として拾う。
    numeric = {}
    for st in statements:
        if st['kind'] == 'numeric':
            numeric.setdefault((st['subject'], st['unit']), []).append(st)
    for (subject, unit), group in sorted(numeric.items()):
        for bound in ('max', 'min', 'exact'):
            same = [s for s in group if s['bound'] == bound]
            for first in same:
                hit = next((s for s in same
                            if s['value'] != first['value']
                            and _applies_together(first['path'], s['path'])),
                           None)
                if hit:
                    add({'kind': 'numeric', 'subject': subject, 'unit': unit,
                         'a': _public(first, ('path', 'line', 'bound', 'value')),
                         'b': _public(hit, ('path', 'line', 'bound', 'value'))})
                    break
        mins = [s for s in group if s['bound'] in ('min', 'exact')]
        maxs = [s for s in group if s['bound'] in ('max', 'exact')]
        for low in mins:
            hit = next((s for s in maxs
                        if s is not low and low['value'] > s['value']
                        and _applies_together(low['path'], s['path'])), None)
            if hit:
                add({'kind': 'numeric', 'subject': subject, 'unit': unit,
                     'a': _public(low, ('path', 'line', 'bound', 'value')),
                     'b': _public(hit, ('path', 'line', 'bound', 'value'))})
                break

    # 形式: 同じ形式項目へ違う固定値が指定されている場合。
    formats = {}
    for st in statements:
        if st['kind'] == 'format':
            formats.setdefault(st['subject'], []).append(st)
    for subject, group in sorted(formats.items()):
        for first in group:
            hit = next((s for s in group
                        if s['value'] != first['value']
                        and _applies_together(first['path'], s['path'])), None)
            if hit:
                add({'kind': 'format', 'subject': subject,
                     'a': _public(first, ('path', 'line', 'value')),
                     'b': _public(hit, ('path', 'line', 'value'))})
                break
    return conflicts


def format_conflicts(conflicts):
    """矛盾を本文なしの1行要約にする（エラー文・イベント用）。"""
    parts = []
    for conflict in conflicts or []:
        a, b = conflict.get('a') or {}, conflict.get('b') or {}
        detail_a = a.get('polarity') or (
            f"{a.get('bound')}={a.get('value')}" if 'bound' in a
            else a.get('value'))
        detail_b = b.get('polarity') or (
            f"{b.get('bound')}={b.get('value')}" if 'bound' in b
            else b.get('value'))
        parts.append(
            f"{conflict.get('kind')}:{conflict.get('subject')} "
            f"{a.get('path')}:{a.get('line')}({detail_a}) vs "
            f"{b.get('path')}:{b.get('line')}({detail_b})")
    return '; '.join(parts)
