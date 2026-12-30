# 根拠引用・カバレッジ・追加取得要求の形式検証（設計ID T、R-03で
# delegation_session.py から機能分割）。意味判断は代行せず、形式と
# 供給範囲の照合だけを決定的に行う。既存import互換のため
# delegation_session から再輸出する。
"""Evidence citation, coverage and fetch-request format validation."""
import json, re

from .line_numbers import plain_lines
from .textutil import fit_text


def _outline(text, start_line=1, max_entries=200, path=''):
    """定義・見出しの索引（行番号付き）。意味判断ではなく決定的抽出。

    切り捨て時にモデルが「何が未供給か」を知り、追加取得の範囲を
    特定できるようにするための目次であり、本文の代替ではない。
    """
    entries = []
    for i, line in enumerate(text.splitlines()):
        stripped = line.strip()
        is_heading = path.lower().endswith(('.md', '.txt', '.rst')) and \
            re.match(r'#{1,6}\s+\S', stripped)
        if re.match(r'(async\s+def|def|class|function)\s+\w+', stripped) \
                or is_heading:
            entries.append(f'{start_line + i}: {stripped[:120]}')
            if len(entries) >= max_entries:
                entries.append('…（索引は先頭200件まで）')
                break
    return entries


def _outline_lines(outline):
    """索引項目（'行番号: 定義'）から行番号だけを取り出す（§47）。"""
    lines = []
    for entry in outline or []:
        head = str(entry).split(':', 1)[0].strip()
        if head.isdigit():
            lines.append(int(head))
    return lines


_EVIDENCE_RE = re.compile(r'\[根拠[:：]\s*([^\]]+)\]')
_COVERAGE_RE = re.compile(r'\[カバレッジ:\s*([^=\]]+)=([^\]]+)\]')


def coverage_declarations(answer, output_format='prose'):
    """回答中のカバレッジ申告 {path: 状態} を取り出す。意味は判定しない。

    散文では [カバレッジ: path=供給済|追加取得済|未確認]、JSONでは
    coverage オブジェクトで申告する。申告はモデルの自己申告であり、
    システムは形式と網羅だけを決定的に検証する（T-03追加取得誘導）。
    """
    if not isinstance(answer, str):
        return {}
    if output_format == 'json':
        text = answer.strip()
        if text.startswith('```') and text.endswith('```') and '\n' in text:
            text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        try:
            obj = json.loads(text)
        except ValueError:
            return {}
        cov = obj.get('coverage') if isinstance(obj, dict) else None
        if isinstance(cov, dict):
            return {str(k).strip(): str(v).strip() for k, v in cov.items()}
        return {}
    return {m.group(1).strip(): m.group(2).strip()
            for m in _COVERAGE_RE.finditer(answer)}


def validate_coverage(answer, output_format, required_paths,
                      incomplete_paths=()):
    """切り捨て/未供給ファイルの申告網羅を検証する。

    戻り値は (未申告パス一覧, 未確認申告パス一覧)。未申告は差し戻し
    対象、未確認申告は回答を受け入れるが partial として記録する。
    モデルが「不要」と判断する自由は残し、黙った欠落だけを防ぐ。
    """
    declared = coverage_declarations(answer, output_format)
    # 例示プレースホルダをそのまま写した申告は、対象が1件だけなら
    # その実パスへの申告として形式正規化する（意味判断はしない）。
    # 対象が複数ある場合は曖昧なため正規化しない。
    if len(required_paths) == 1:
        for placeholder in ('実パス', 'path'):
            if placeholder in declared and required_paths[0] not in declared:
                declared[required_paths[0]] = declared.pop(placeholder)
    incomplete = set(incomplete_paths)
    # 追加取得自体が切り捨てられた範囲は「追加取得済」と申告しても
    # 未完了として差し戻す。続き取得か未確認申告が必要。
    missing = [p for p in required_paths
               if p not in declared
               or (p in incomplete
                   and declared.get(p, '').startswith('追加取得済'))]
    unconfirmed = [p for p in required_paths
                   if declared.get(p, '').startswith('未確認')]
    return missing, unconfirmed


def derive_coverage(answer, output_format, required_paths,
                    supplied_paths=(), fetched_paths=(), scoped_paths=()):
    """供給状態をmanifest事実から機械生成する（§28・§46）。

    供給状態はシステムが決定的に知っている事実であり、モデルの
    自己申告を証拠にしない。監督側の明示範囲指定（scoped_paths）は
    範囲限定の事実そのものであり、モデル申告なしでも範囲内のみと
    記録する。全体指定の切り捨て・未供給では、モデル申告として
    意味を持つ「範囲内のみで結論が成立する」という意味判断が
    無ければ未確認として記録する。モデルが未確認と申告した場合は
    監督指定があっても未確認を優先する。未申告・誤申告（未完了
    なのに追加取得済等）で訂正ループは回さない。
    戻り値は (coverage {path: 状態}, 未確認パス一覧)。
    """
    declared = coverage_declarations(answer, output_format)
    if len(required_paths) == 1:
        for placeholder in ('実パス', 'path'):
            if placeholder in declared and required_paths[0] not in declared:
                declared[required_paths[0]] = declared.pop(placeholder)
    coverage = {p: '供給済' for p in supplied_paths}
    coverage.update({p: '追加取得済' for p in fetched_paths})
    scoped = set(scoped_paths)
    unconfirmed = []
    for p in required_paths:
        declaration = str(declared.get(p, ''))
        if declaration.startswith('未確認'):
            coverage[p] = '未確認'
            unconfirmed.append(p)
        elif declaration.startswith('範囲内のみ') or p in scoped:
            coverage[p] = '範囲内のみ'
        else:
            coverage[p] = '未確認'
            unconfirmed.append(p)
    return coverage, unconfirmed


def normalize_carried_answer(answer):
    """継続引継ぎ用に前回回答のカバレッジ申告だけを除去する。

    前回の申告は前回の供給状態に対するもので、今回の供給には無効。
    そのまま渡すと形式を写し続けて訂正ループを使い切る実例が出た
    （委任と調査の設計 §26）。意味内容・根拠参照は書き換えない。
    """
    if not isinstance(answer, str):
        return answer
    return _COVERAGE_RE.sub('', answer)


def coverage_table(manifest_files):
    """モデル向けカバレッジ表。供給状態と未供給範囲を実値で示す。"""
    lines = []
    for f in manifest_files:
        rng = f.get('range') or [None, None]
        if f.get('via') == 'fetch_request' and f.get('truncated'):
            state = '追加取得（一部のみ、続きあり）'
        elif f.get('via') == 'fetch_request':
            state = '追加取得済'
        elif not f.get('supplied'):
            state = '未供給'
        elif f.get('truncated'):
            state = '切り捨て（先頭のみ供給）'
        elif f.get('partial_range') and f.get('scope_specified'):
            state = '範囲指定供給（監督指定・範囲内のみ、範囲外未供給）'
        elif f.get('partial_range'):
            state = '部分供給（範囲外未供給）'
        else:
            state = '供給済'
        total = f.get('total_lines')
        nxt = f.get('next_start')
        outside = f.get('outside_ranges') or []
        lines.append('- %s: %s（範囲 %s-%s行%s%s%s）' % (
            f['path'], state, rng[0], rng[1],
            '／全%s行' % total if total else '',
            '／続きは%s行から' % nxt if nxt else '',
            '／範囲外 ' + '・'.join('%s-%s行' % (a, b) for a, b in outside)
            if outside else ''))
    return '\n'.join(lines)


def parse_fetch_requests(answer):
    """モデル出力から構造化追加取得要求を取り出す。無ければ空リスト。

    理由文に括弧や改行が混ざっても拾えるよう、正規表現ではなく
    JSONデコーダで候補位置から順に解析する。
    """
    if not isinstance(answer, str) or 'fetch_requests' not in answer:
        return []
    decoder = json.JSONDecoder()
    for m in re.finditer(r'\{', answer):
        try:
            obj, _ = decoder.raw_decode(answer[m.start():])
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        reqs = obj.get('fetch_requests')
        if not isinstance(reqs, list):
            continue
        out = []
        for r in reqs[:10]:
            if isinstance(r, dict) and isinstance(r.get('path'), str):
                out.append({'path': r['path'],
                            'start': r.get('start'), 'end': r.get('end'),
                            'reason': str(r.get('reason', ''))[:200]})
        if out:
            return out
    return []


# 行範囲の付け方（空白・コロン・括弧・行/行目・L・#）の末尾パターン。
_EVIDENCE_RANGE_RE = re.compile(
    r'(?:\s*\([^)]*\)|\s*[:：#]\s*L?\d+(?:\s*[-~〜]\s*L?\d*)?'
    r'|\s+L?\d+(?:\s*[-~〜]\s*L?\d*)?\s*(?:行目?)?'
    r'|\s*[-~〜]\s*\d+\s*(?:行目?)?)\s*$')
# パスの直後が区切りで、残りにファイル名らしい語（. や / を含む）が無い。
_SAME_FILE_RE = re.compile(r'\s*[,、，][^./\\]*')


def normalize_evidence_ref(ref, manifest_paths):
    """根拠参照をmanifest実在パスへ正規化する。無ければNone。

    表記揺れ（§27）: 行範囲の付け方、引用符・バッククォート、
    先頭./、バックスラッシュ、空白入りスラッシュを吸収する。
    パス自体の推測はしない。未知パスは未知のまま返す対象になる。
    """
    if not isinstance(ref, str):
        return None
    text = ref.strip().strip('`"\'')
    candidates = [text]
    stripped = _EVIDENCE_RANGE_RE.sub('', text).strip().strip('`"\'')
    if stripped != text:
        candidates.append(stripped)
    for cand in list(candidates):
        cand = cand.replace('\\', '/').replace('`', '')
        cand = re.sub(r'\s*/\s*', '/', cand)
        if cand.startswith('./'):
            cand = cand[2:]
        if cand not in candidates:
            candidates.append(cand)
    for cand in candidates:
        if cand in manifest_paths:
            return cand
    # 「path (41-105行) および追加取得結果」のような後続語付き表記は、
    # manifest実在パスで始まり区切りが続く場合にそのパスとして照合する。
    for cand in candidates:
        for path in sorted(manifest_paths, key=len, reverse=True):
            if cand.startswith(path) and cand[len(path):len(path) + 1] \
                    in (' ', ':', '：', '#', '(', '（'):
                return path
            # 「path, 1-5行」「path、第3章」も同じ引用として読む（§47.1）。
            # 後ろに別のファイル名が続く並びは、片方を確かめないまま
            # 通すことになるので認めない。
            if cand.startswith(path) and _SAME_FILE_RE.fullmatch(
                    cand[len(path):]):
                return path
    return None


def summarize_fetched_section(section, token_budget=400):
    """追加取得セクションの決定的抽出要約（§27）。

    文脈積み上げで古い取得分を落とす代わりに、対象・行範囲・
    定義/見出し索引・再取得方法だけを残す。要約は原文ではない
    ことを明示し、モデルの生成文は使わない（証拠にしない）。
    """
    lines = section.splitlines()
    header = lines[0] if lines else ''
    m = re.match(r'---\s+(\S+)\s+\((\d+)-(\d+)行\)\s*---', header)
    if m:
        path, start = m.group(1), int(m.group(2))
        title = f'{path} ({m.group(2)}-{m.group(3)}行)'
    else:
        path, start, title = '', 1, header.strip('- ')[:80]
    # 渡した本文には行番号が付いている。索引は元の行から作る（§115）。
    body = ''.join(section.splitlines(keepends=True)[1:])
    outline = _outline(plain_lines(body), start, max_entries=60,
                       path=path)
    body = ['【要約（原文ではない）】' + title]
    if outline:
        body.append('索引: ' + ' / '.join(outline))
    body.append('原文が必要なら追加取得要求で範囲を指定して再取得すること。')
    return fit_text('\n'.join(body), max(80, int(token_budget)))


def evidence_refs(answer):
    """回答中の [根拠: path] 参照を列挙する。妥当性は判定しない。"""
    if not isinstance(answer, str):
        return []
    return [m.strip() for m in _EVIDENCE_RE.findall(answer)]


# 引用の行・行範囲の抽出（§47・§48）。表記揺れは §27 の吸収範囲に
# 限る。複数範囲表記は全範囲を拾い、後続範囲を未照合にしない。
# パス部分を除いた残りから範囲トークンを拾い、ファイル名中の数字を
# 範囲と誤認しない。裸の範囲は語・ドットに続く数字を対象にしない。
_EVIDENCE_RANGE_TOKEN_RE = re.compile(
    r'L(?P<ls>\d+)\s*[-~〜]\s*L?(?P<le>\d+)'
    r'|(?P<cs>\d+)\s*[-~〜]\s*(?P<ce>\d+)\s*行'
    r'|[:：#]\s*L?(?P<ss>\d+)(?:\s*[-~〜]\s*L?(?P<se>\d+))?'
    r'|(?<![\w.])(?P<ps>\d+)\s*[-~〜]\s*(?P<pe>\d+)(?![\w])'
    r'|L(?P<l1>\d+)'
    r'|(?P<g1>\d+)\s*行目?'
    r'|行\s*(?P<g2>\d+)(?![\w-])'
    r'|\((?P<b1>\d+)\)')


def parse_evidence_ref_ranges(ref, manifest_paths):
    """根拠参照を (path, [(開始行, 終了行), ...]) へ分解する（§48）。

    パスがmanifestに無ければNone。行番号なし引用は範囲の空列で、
    従来どおりパス実在のみで可とする。終了行が省略された表記は
    開始行の単一行引用として扱う。同じ範囲の重複表記は1つに寄せる。
    """
    path = normalize_evidence_ref(ref, manifest_paths)
    if path is None:
        return None
    text = str(ref).replace('`', '')
    if path in text:
        text = text.replace(path, ' ', 1)
    ranges = []
    for m in _EVIDENCE_RANGE_TOKEN_RE.finditer(text):
        groups = m.groupdict()
        start = end = None
        for start_key, end_key in (('ls', 'le'), ('cs', 'ce'),
                                   ('ss', 'se'), ('ps', 'pe')):
            if groups[start_key] is not None:
                start = int(groups[start_key])
                end = (int(groups[end_key]) if groups[end_key]
                       else start)
                break
        if start is None:
            for key in ('l1', 'g1', 'g2', 'b1'):
                if groups[key] is not None:
                    start = end = int(groups[key])
                    break
        if start is not None and (start, end) not in ranges:
            ranges.append((start, end))
    return path, ranges


def parse_evidence_ref(ref, manifest_paths):
    """根拠参照を (path, (開始行, 終了行) または None) へ分解する（§47）。

    複数範囲表記では最初の範囲を返す互換入口。全範囲の照合は
    parse_evidence_ref_ranges を使う（§48）。
    """
    parsed = parse_evidence_ref_ranges(ref, manifest_paths)
    if parsed is None:
        return None
    path, ranges = parsed
    return path, (ranges[0] if ranges else None)


def evidence_range_sources(manifest_files, instruction_files=()):
    """引用照合の供給範囲を根拠種別ごとに集める（§48）。

    {path: {'supplied': [...], 'outline': [...],
    'instruction': [...]}}。初期供給・追加取得はsupplied、索引行
    （単一行）はoutline、指示書の注入行範囲はinstruction。要約
    置換・省略された追加取得分も、一度供給された事実として
    manifestの範囲を残す。
    """
    sources = {}
    def add(path, kind, start, end):
        if path and type(start) is int and type(end) is int \
                and end >= start:
            sources.setdefault(path, {'supplied': [], 'outline': [],
                                      'instruction': []})[kind].append(
                                          (start, end))
    for entry in manifest_files or []:
        supplied = entry.get('supplied_range') or [None, None]
        add(entry.get('path'), 'supplied', supplied[0], supplied[1])
        for line in entry.get('outline_lines') or []:
            add(entry.get('path'), 'outline', line, line)
    for entry in instruction_files or []:
        supplied = entry.get('supplied_range') or [None, None]
        add(entry.get('path'), 'instruction', supplied[0], supplied[1])
    return sources


def evidence_ranges(manifest_files, instruction_files=()):
    """引用照合の供給範囲の和集合 {path: [(開始, 終了), ...]}（§47）。"""
    return {path: (kinds['supplied'] + kinds['outline']
                   + kinds['instruction'])
            for path, kinds in evidence_range_sources(
                manifest_files, instruction_files).items()}


# 形式外の引用らしい表記（§49）。[根拠:]形式の外にある
# 「manifest実在パス＋行範囲」の隣接表記だけを対象にし、行範囲の
# 無いパス言及（単なる注釈と区別できない）は対象にしない。
_INFORMAL_RANGE_RE = re.compile(
    r'^(?:\s*[:：#]\s*L?\d+(?:\s*[-~〜]\s*L?\d+)?'
    r'(?:\s*[,、]\s*L?\d+(?:\s*[-~〜]\s*L?\d+)?)*'
    r'|\s*\(\s*\d+(?:\s*[-~〜]\s*\d+)?\s*行?'
    r'(?:\s*[,、]\s*\d+(?:\s*[-~〜]\s*\d+)?\s*行?)*\s*\)'
    r'|\s+L\d+(?:\s*[-~〜]\s*L?\d+)?'
    r'|\s+\d+\s*[-~〜]\s*\d+\s*行'
    r'|\s+\d+\s*行目?)')


def _informal_evidence_checks(answer, allowed_paths, formal_keys):
    """形式外のパス＋行範囲表記を未照合として列挙する（§49）。

    訂正ループへは回さず引用形式も必須化しない。正式引用と同一
    パス・同一範囲の重複と、形式外同士の重複は除く。意味的妥当性
    は判定せず、照合済みとの誤認だけを防ぐ提示である。
    """
    if not isinstance(answer, str) or not allowed_paths:
        return []
    # 正式引用とカバレッジ申告の内側は形式外として数えない。
    text = _COVERAGE_RE.sub(' ', _EVIDENCE_RE.sub(' ', answer))
    found = []
    seen = set(formal_keys)
    for path in sorted(allowed_paths, key=len, reverse=True):
        for match in re.finditer(re.escape(path), text):
            # より長いパスの末尾一致は、そのパスの言及ではない。
            before = text[match.start() - 1] if match.start() else ''
            if before and (before.isalnum() or before in '/._-'):
                continue
            tail = _INFORMAL_RANGE_RE.match(text[match.end():])
            if not tail:
                continue
            ref = (path + tail.group(0)).strip()
            parsed = parse_evidence_ref_ranges(ref, allowed_paths)
            if not parsed or not parsed[1]:
                continue
            key = (path, tuple(parsed[1]))
            if key in seen:
                continue
            seen.add(key)
            found.append({
                'ref': ref, 'path': path,
                'ranges': [{'range': [start, end],
                            'basis': 'unchecked'}
                           for start, end in parsed[1]],
                'basis': 'unchecked', 'format': 'informal'})
    return found


def evidence_ref_checks(answer, manifest_files, instruction_files=()):
    """根拠参照ごとの照合結果を要点で辿れる形にする（§48・§49）。

    各範囲の根拠種別は supplied（供給/追加取得）・outline（索引行）・
    instruction（指示書）・mixed（和集合でのみ成立）・outside
    （範囲外）。行番号なしはpath_only、未知パスはunknown。正式引用
    にはformat=formalを付け、[根拠:]形式の外にあるパス＋行範囲の
    隣接表記はformat=informal・basis=uncheckedとして併記する
    （§49、訂正対象にはしない）。引用の意味的妥当性は判定しない。
    1参照1件の短い形に留め、提示密度を太らせない。
    """
    sources = evidence_range_sources(manifest_files, instruction_files)
    allowed_paths = {entry.get('path') for entry in manifest_files or []
                     if entry.get('path')}
    allowed_paths.update(p for p, kinds in sources.items()
                         if any(kinds.values()))
    checks = []
    for ref in evidence_refs(answer):
        parsed = parse_evidence_ref_ranges(ref, allowed_paths)
        if parsed is None:
            checks.append({'ref': ref, 'path': None, 'ranges': [],
                           'basis': 'unknown', 'format': 'formal'})
            continue
        path, ranges = parsed
        if not ranges:
            checks.append({'ref': ref, 'path': path, 'ranges': [],
                           'basis': 'path_only', 'format': 'formal'})
            continue
        kinds = sources.get(path) or {'supplied': [], 'outline': [],
                                       'instruction': []}
        union = (kinds['supplied'] + kinds['outline']
                 + kinds['instruction'])
        range_checks = []
        for start, end in ranges:
            basis = 'outside'
            for kind in ('supplied', 'outline', 'instruction'):
                if _range_covered(kinds[kind], start, end):
                    basis = kind
                    break
            if basis == 'outside' and _range_covered(union, start, end):
                basis = 'mixed'
            range_checks.append({'range': [start, end], 'basis': basis})
        bases = {c['basis'] for c in range_checks}
        checks.append({'ref': ref, 'path': path,
                       'ranges': range_checks,
                       'basis': (bases.pop() if len(bases) == 1
                                 else 'multiple'),
                       'format': 'formal'})
    # 形式外の引用らしい表記は未照合として併記する（§49）。
    formal_keys = {(c['path'], tuple(
        tuple(r['range']) for r in c['ranges']))
        for c in checks if c.get('path') and c.get('ranges')}
    checks.extend(_informal_evidence_checks(
        answer, allowed_paths, formal_keys))
    return checks


def _range_covered(ranges, start, end):
    """[start, end] が範囲の和集合に完全に含まれるか（§47）。"""
    if end < start:
        return False
    pos = start
    for range_start, range_end in sorted(ranges or []):
        if range_start <= pos <= range_end + 1:
            pos = max(pos, range_end + 1)
    return pos > end


def _format_ranges(ranges):
    """供給範囲を訂正指示用に短く表す。索引の単一行は件数で示す。"""
    merged = []
    for start, end in sorted(ranges or []):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    parts = []
    singles = [s for s, e in merged if s == e]
    for start, end in merged:
        if start != end:
            parts.append('%d-%d行' % (start, end))
    if singles:
        shown = '・'.join(str(s) for s in singles[:10])
        parts.append('索引行 %s%s' % (
            shown, 'ほか%d件' % (len(singles) - 10)
            if len(singles) > 10 else ''))
    return '、'.join(parts) or '（供給範囲なし）'


def validate_answer(answer, output_format, manifest_paths,
                    supplied_ranges=None):
    """形式検証。失敗は (error, detail) を返し、訂正ループの材料にする。

    散文成果物にJSONを必須にしない。根拠参照はmanifest実在を見て、
    supplied_ranges（evidence_rangesの和集合）が与えられた場合は
    行・行範囲が供給範囲内にあることも照合する（§47）。引用の
    意味的妥当性は判定しない。
    """
    if output_format == 'json':
        text = answer.strip()
        if text.startswith('```') and text.endswith('```') and '\n' in text:
            text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as e:
            return (f'JSON解析失敗: {e.msg} (位置 {e.pos})',
                    'JSONオブジェクトだけを返すこと')
        if not isinstance(obj, dict):
            return ('JSONオブジェクトではない', 'オブジェクト形式で返すこと')
    refs = evidence_refs(answer)
    # 索引だけ供給されたファイルも索引行の引用対象になる（§47）。
    allowed_paths = set(manifest_paths)
    if supplied_ranges:
        allowed_paths.update(p for p, rs in supplied_ranges.items() if rs)
    # 行範囲付き・装飾付き表記はパス部分へ正規化して照合する（§27）。
    unknown = [r for r in refs
               if normalize_evidence_ref(r, allowed_paths) is None]
    if unknown:
        allowed = ', '.join(sorted(allowed_paths)) or '（引用可能なファイルなし。根拠参照を付けないこと）'
        return ('根拠参照が文脈manifestに存在しない: ' + ', '.join(unknown),
                '引用できるのは次のパスだけ: ' + allowed
                + '。ほかの語や、見つからなかったファイルには引用を付けず、'
                  '文章で書くこと（例: 「○○は見つからなかった」）')
    if supplied_ranges is not None:
        # 行引用は供給範囲の和集合内だけ可（§47）。部分重なりも
        # 未供給部分を根拠にしているため訂正対象とし、訂正指示に
        # 供給範囲を示して範囲を縮める・外す・追加取得を選ばせる。
        outside = []
        for ref in refs:
            # 複数範囲表記は全範囲を照合し、後続範囲を未照合に
            # しない（§48）。
            parsed = parse_evidence_ref_ranges(ref, allowed_paths)
            if not parsed or not parsed[1]:
                continue
            path, ranges = parsed
            if path in supplied_ranges and any(
                    not _range_covered(supplied_ranges[path], start, end)
                    for start, end in ranges):
                outside.append((ref, path))
        if outside:
            detail = '。'.join(
                '%s の供給範囲は %s' % (
                    path, _format_ranges(supplied_ranges[path]))
                for _ref, path in outside)
            return ('根拠引用の行範囲が供給範囲外: '
                    + ', '.join(ref for ref, _path in outside),
                    detail + '。引用を供給範囲内の行へ直すか、'
                    '行番号を外すか、追加取得を要求すること')
    return None
