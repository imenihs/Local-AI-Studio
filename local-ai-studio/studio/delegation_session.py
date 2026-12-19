# 委任セッション（設計ID T第1段階）。文脈manifest・期限予算・訂正ループ・
# 却下理由・結果エンベロープを、意味判断を代行せずに記録・強制する層。
# 決定的処理は形式検証・安全境界・資源管理・状態記録に限る。
"""Delegation session records, context manifest, budget and correction helpers."""
import hashlib, json, os, re, threading, time, uuid
from pathlib import Path

from .budget_guidance import FINISHED_STATUSES, summarize_budget_history
from .record_store import JsonRecordStore
from .textutil import estimate, fit_text

# 予算クラス（秒）。役割固定deadlineの廃止に伴う初期値で、実測で見直す。
BUDGET_CLASSES = {'quick': 120, 'standard': 300, 'deep': 600}
BUDGET_MAX_SECONDS = 600
CORRECTION_MAX = 3
FETCH_MAX = 5
EXTENSION_RATIO = 0.5
SESSION_KEEP = 200
# 文脈予約（推定トークン）。取得配分と積み上げ要約化で使う実測初期値。
FETCH_RESERVE_TOKENS = 2500
SUMMARIZE_RESERVE_TOKENS = 6700
# 予約調整の判定基準（§29）。実測記録がこの件数未満では予約を変えない。
RESERVE_REVIEW_MIN_RECORDS = 10


class ResourceWaitTimeout(Exception):
    """資源待ちが上限を超えた。生成予算とは分けて記録する（§29）。"""


def resource_wait_limit(budget_seconds):
    """資源待ちの実時間上限（秒）。待ちは生成予算に数えないが無制限にしない。

    上限が無いと、GPUロック競合や接続切断でセッションが running のまま
    残り、呼び出し側は結果も継続入口も得られない（実機確認）。
    """
    return max(120.0, float(budget_seconds))


def compact_fetched_sections(sections, base_tokens, ceiling_tokens,
                             reserve_tokens=SUMMARIZE_RESERVE_TOKENS):
    """追加取得分の積み上げを文脈上限内へ収める（§27/§29）。

    古い取得分は決定的抽出要約へ置換し、要約でも収まらなければ
    古い要約から本文を省略する。最後の1件は要約化せず収まる範囲へ
    切り詰める。戻り値は (sections, 要約置換件数, 本文省略件数) で、
    切り詰めを要約置換と数えない（件数記録の実態合わせ）。
    """
    sections = list(sections)
    summarized = 0
    omitted = 0
    limit = ceiling_tokens - reserve_tokens
    while sections and base_tokens + estimate(
            '\n\n'.join(sections)) > limit:
        if len(sections) == 1:
            available = max(600, limit - base_tokens)
            sections[0] = fit_text(sections[0], available) + (
                '\n（文脈予算のため一部のみ供給。続きは'
                '追加取得要求で範囲を指定すること）')
            omitted += 1
            break
        oldest = sections.pop(0)
        if oldest.startswith('【要約'):
            omitted += 1
            continue
        sections.insert(0, summarize_fetched_section(oldest))
        summarized += 1
        if base_tokens + estimate('\n\n'.join(sections)) > limit:
            sections.pop(0)
            omitted += 1
    return sections, summarized, omitted


def summarize_input_breakdowns(records):
    """入力内訳記録から予約調整の判定材料を集計する（§29）。

    records は manifest.input_breakdown と context_summarization を
    持つ辞書の列。判定基準: 記録が RESERVE_REVIEW_MIN_RECORDS 件
    未満では予約を変えず 'insufficient_records' とする。件数が足りた
    場合も自動では予約を変えず、切り詰め・要約置換・省略の発生率を
    根拠として返す（調整は実測を見て人が決める）。
    """
    rows = [r for r in records if isinstance(r, dict)
            and isinstance(r.get('input_breakdown'), dict)]
    n = len(rows)
    def rate(key):
        return (sum(1 for r in rows
                    if (r.get('context_summarization') or {}).get(key))
                / n) if n else 0.0
    return {
        'records': n,
        'min_records': RESERVE_REVIEW_MIN_RECORDS,
        'decision': ('insufficient_records'
                     if n < RESERVE_REVIEW_MIN_RECORDS else 'reviewable'),
        'avg_full_prompt_tokens': (
            sum(r['input_breakdown'].get('full_prompt_tokens', 0)
                for r in rows) / n) if n else 0.0,
        'summarized_rate': rate('summarized'),
        'omitted_rate': rate('omitted'),
        'fetch_reserve_tokens': FETCH_RESERVE_TOKENS,
        'summarize_reserve_tokens': SUMMARIZE_RESERVE_TOKENS}

# セッション状態。予算切れ・無応答・資源待ち・形式エラーを混同しない。
STATUSES = ('complete', 'partial', 'budget_exceeded', 'model_idle',
            'waiting_resource', 'format_error', 'cancelled', 'failed',
            'interrupted')

# 意味判断代行の棚卸し表（T-10）。delegate経路のみ。第2段階はチャット経路。
MEANING_JUDGMENT_INVENTORY = [
    {'place': 'integration.specialist 役割固定deadline',
     'behaviour': 'planning90/test_design120/review120/design180/code360秒で一括取消',
     'class': '撤去', 'action': '予算クラス quick/standard/deep と呼び出し側指定へ置換（T-04）'},
    {'place': 'integration.specialist files本文未供給',
     'behaviour': 'filesは指示書探索用で本文がモデルへ渡らない',
     'class': '置換', 'action': '文脈manifest付きで本文供給、切り捨て明示（T-03）'},
    {'place': 'integration.with_web_sources 6000字切り捨て',
     'behaviour': 'URL取得本文を黙ってfit_textで切る',
     'class': '置換', 'action': '切り捨てをmanifestと結果に明示する'},
    {'place': 'engine.ask_specialist 役割固定thinking/予算',
     'behaviour': '役割でthinking既定と生成予算を固定',
     'class': '置換', 'action': '既定値化し purpose/model/thinking で上書き可能に（T-07）'},
    {'place': 'context.plan temperature固定',
     'behaviour': 'temperature=0.2固定',
     'class': '置換', 'action': 'Policy.temperatureで呼び出し側指定可能、既定0.2維持'},
    {'place': 'delegation.parse_object/apply_edits',
     'behaviour': 'JSON厳密解析・編集アンカー一致・件数上限で即却下',
     'class': '置換', 'action': '形式検証は残し、失敗は訂正ループへ差し戻す（T-05）'},
    {'place': 'instruction_conflicts 正規表現矛盾検出',
     'behaviour': '指示書間の明示的矛盾を機械検出して停止',
     'class': '残す', 'action': '安全境界（設計ID K）として維持。意味的矛盾へ拡張しない'},
    {'place': 'classify_delegate_failure キーワード分類',
     'behaviour': '例外文言から失敗原因を分類',
     'class': '残す', 'action': '状態記録のための分類。結論の妥当性判定ではない'},
    {'place': 'prompt長24000字上限',
     'behaviour': '依頼文の長さで拒否',
     'class': '残す', 'action': '資源管理。文脈供給分はmanifest予算で別管理'},
]


def resolve_budget(budget_class=None, budget_seconds=None):
    """予算クラス／秒指定を検証して秒数を返す。未知クラスは明示エラー。"""
    if budget_seconds is not None:
        if type(budget_seconds) is not int or not 5 <= budget_seconds <= BUDGET_MAX_SECONDS:
            raise ValueError(
                f'budget_seconds must be an integer 5-{BUDGET_MAX_SECONDS}')
        return budget_seconds, budget_class or 'custom'
    name = budget_class or 'standard'
    if name not in BUDGET_CLASSES:
        raise ValueError('Unknown budget_class: ' + repr(name)
                         + ' (allowed: ' + ','.join(BUDGET_CLASSES) + ')')
    return BUDGET_CLASSES[name], name


def progress_extension(budget, counted, already_extended):
    """追加取得・訂正で進展したのに残り予算が乏しい場合の延長秒数。

    初回生成が予算の大半を使い、追加取得後に再生成する時間が残らない
    実例への対策。進展が根拠の場合だけ1回、予算の50%を上限に延ばす。
    """
    if already_extended or budget <= 0:
        return 0.0
    remaining = budget - counted
    if remaining >= budget * 0.25:
        return 0.0
    return budget * EXTENSION_RATIO


def fetch_share(ceiling_tokens, prompt_tokens, fetched_tokens, requests):
    """追加取得1件あたりの文脈配分（推定トークン）。

    生成・system・メモ分の予約は2500トークン。予約が大きすぎると
    2回目以降の取得が数行だけになり、続き取得が実用にならない
    （実機確認）。最低600トークンは確保し、上限超過は生成側の
    文脈不足エンベロープで明示する。
    """
    budget = max(0, ceiling_tokens - prompt_tokens - fetched_tokens
                 - FETCH_RESERVE_TOKENS)
    return max(600, budget // max(1, requests))


def sha256_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def parse_file_spec(spec):
    """files指定を (path, start, end) へ分解する。範囲は path:開始-終了。

    範囲指定は監督AIが対象関数・節だけを供給するための入口であり、
    大きなファイルの先頭切り捨てで対象が落ちる事故を避ける。
    """
    m = re.match(r'^(.+?):(\d+)(?:-(\d*))?$', spec)
    if not m:
        return spec, 1, None
    start = int(m.group(2))
    end = int(m.group(3)) if m.group(3) else None
    if start < 1 or (end is not None and end < start):
        raise ValueError('files range must be path:start-end with 1<=start<=end: ' + spec)
    return m.group(1), start, end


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


def build_file_context(reader, files, token_budget):
    """files本文をトークン予算で供給し、切り捨て・除外をmanifestへ明示する。

    reader(path, start, end) は {'text','total_lines','start','end'} を
    返すか例外を投げる。予算は文字数ではなく推定トークンで数える
    （ASCII主体のコードを文字数で切ると予算の半分以下しか使えない）。
    切り捨て時は先頭本文に加えて定義・見出し索引を付け、モデルが
    追加取得すべき範囲を特定できる形にする。黙った切り捨てはしない。
    """
    manifest = []
    sections = []
    remaining = max(0, int(token_budget))
    specs = list(files or [])
    for index, spec in enumerate(specs):
        path, start, end = parse_file_spec(spec)
        # 明示範囲指定は監督側が意図的に絞った供給であり、切り捨て・
        # 未供給とは原因が違う（§46）。到達状態を申告形式で決めない
        # ため、指定の事実をmanifestへ残す。
        scope_specified = bool(re.match(r'^.+?:\d+(?:-\d*)?$', spec))
        try:
            got = reader(path, start, end)
            text = got['text']
        except Exception as e:
            manifest.append({'path': path, 'supplied': False,
                             'range': [start, end],
                             'requested_range': [start, end],
                             'scope_specified': scope_specified,
                             'reason': 'unreadable: ' + str(e)[:200],
                             'how_to_get': 'パスと範囲を確認して再指定する'})
            continue
        digest = sha256_text(text)
        got_start = got.get('start', start)
        got_end = got.get('end', got_start + text.count('\n'))
        entry = {'path': path, 'supplied': True, 'sha256': digest,
                 'chars_total': len(text), 'tokens_total': estimate(text),
                 'total_lines': got.get('total_lines'),
                 'range': [got_start, got_end],
                 'requested_range': [start, end],
                 'scope_specified': scope_specified}
        # 範囲指定供給は切り捨てではないが、ファイル全体の供給でもない。
        # 範囲外を「存在しない」と誤認させないため、部分供給として
        # 範囲外範囲をmanifestへ明示する。監督指定自体が範囲限定の
        # システム生成coverageになる（§46）。
        total_lines = got.get('total_lines')
        outside = []
        if type(total_lines) is int and total_lines > 0:
            if got_start > 1:
                outside.append([1, got_start - 1])
            if got_end < total_lines:
                outside.append([got_end + 1, total_lines])
        entry['partial_range'] = bool(outside)
        entry['outside_ranges'] = outside
        if estimate(text) <= remaining:
            entry.update({'chars_supplied': len(text),
                          'tokens_supplied': estimate(text),
                          'truncated': False,
                          'supplied_range': [got_start, got_end],
                          'next_start': None})
            sections.append(
                f'--- {path} ({got_start}-{got_end}行, sha256:{digest[:12]}) ---\n{text}')
            remaining -= estimate(text)
        elif remaining > 0:
            # 索引に予算の最大1/4を使い、残りを先頭本文に充てる。
            outline = _outline(text, got_start, path=path)
            outline_text = ''
            if outline:
                outline_text = fit_text(
                    '【未供給範囲を含む索引（行番号: 定義・見出し）】\n'
                    + '\n'.join(outline), max(200, remaining // 4))
            # 先頭本文で予算を使い切ると入力処理が重くなり、追加取得分も
            # 残らない。切り捨て時は本文を残予算の半分までに抑え、
            # 索引→追加取得で対象範囲だけを足す形にする。
            body_budget = min(max(0, remaining - estimate(outline_text)),
                              max(1200, remaining // 2))
            # 順序バイアス防止: 後方のファイルにも配分を残す。先頭の
            # 大きなファイルが予算を使い切り、後方が構造的に未供給に
            # なる形を避ける（索引は全件分を先に確保する二段配分の代替）。
            files_left = len(specs) - index
            if files_left > 1:
                body_budget = min(body_budget,
                                  max(200, remaining // files_left))
            body = fit_text(text, body_budget) if body_budget else ''
            # 続き位置を行単位で正確に示すため、行の途中で切らない。
            if body and not body.endswith('\n') and '\n' in body:
                body = body.rsplit('\n', 1)[0] + '\n'
            supplied_lines = body.count('\n')
            supplied_end = got_start + supplied_lines - 1 if supplied_lines else got_start - 1
            entry.update({'chars_supplied': len(body),
                          'tokens_supplied': estimate(body) + estimate(outline_text),
                          'truncated': True, 'outline_entries': len(outline),
                          # 索引行は存在確認の引用対象（§47）。行番号を
                          # manifestへ残し、引用照合の和集合に入れる。
                          'outline_lines': _outline_lines(outline),
                          'supplied_range': [got_start, supplied_end] if supplied_lines else None,
                          'next_start': supplied_end + 1,
                          'reason': '文脈予算のため先頭のみ供給（索引付き）',
                          'how_to_get': '追加取得要求で範囲を指定する'})
            sections.append(
                f'--- {path} ({got_start}-{got_end}行中 先頭約{supplied_lines}行のみ, '
                f'sha256:{digest[:12]}) ---\n{body}\n'
                '（以下切り捨て。対象が未供給範囲にある場合は推測せず、'
                '索引の行番号から追加取得要求で範囲を指定すること）'
                + ('\n' + outline_text if outline_text else ''))
            remaining -= entry['tokens_supplied']
        else:
            outline = _outline(text, got_start, path=path)
            entry.update({'supplied': False, 'chars_supplied': 0,
                          'tokens_supplied': 0, 'truncated': True,
                          'supplied_range': None, 'next_start': got_start,
                          'outline_entries': len(outline),
                          'outline_lines': _outline_lines(outline),
                          'reason': '文脈予算超過のため未供給',
                          'how_to_get': '追加取得要求で範囲を指定する'})
            if outline:
                sections.append(
                    f'--- {path} (本文未供給。索引のみ) ---\n'
                    + '\n'.join(outline[:50]))
        manifest.append(entry)
    return manifest, '\n\n'.join(sections)


def manifest_summary(manifest):
    """結果応答用の文脈manifest要点（§45）。

    証拠の正確さは永続記録と回収応答（get_delegation_session）の
    詳細で保ち、結果応答では供給範囲の判断材料だけを出す。情報を
    捨てるのではなく取得経路を分け、固定文字数上限では切らない。
    供給・切り捨て・未供給が0件でも件数0を明示する。
    """
    manifest = manifest or {}
    files = []
    truncated = 0
    unsupplied = 0
    has_outline = False
    for entry in manifest.get('files') or []:
        if entry.get('truncated'):
            truncated += 1
        if not entry.get('supplied'):
            unsupplied += 1
        # 索引行は全列挙せず件数と最小-最大スパンだけを出す（§48）。
        # スパンは所属判定には使えず、引用ごとの根拠種別は
        # evidence_ref_checks で辿る。
        outline = [line for line in entry.get('outline_lines') or []
                   if type(line) is int]
        if outline:
            has_outline = True
        files.append({
            'path': entry.get('path'),
            'supplied': bool(entry.get('supplied')),
            'supplied_range': entry.get('supplied_range'),
            'truncated': bool(entry.get('truncated')),
            'partial_range': bool(entry.get('partial_range')),
            'scope_specified': bool(entry.get('scope_specified')),
            'requested_range': entry.get('requested_range'),
            'next_start': entry.get('next_start'),
            'outline_lines_count': len(outline),
            'outline_lines_span': ([min(outline), max(outline)]
                                   if outline else None),
        })
    # 指示書の注入範囲も要点で辿れる形にする（§48）。sha256等の
    # 詳細は回収応答側に残す。
    instruction_files = [{
        'path': entry.get('path'),
        'supplied_range': entry.get('supplied_range'),
        'truncated': bool(entry.get('truncated')),
    } for entry in manifest.get('instruction_files') or []]
    # 依頼量と予算クラスも要点で読める形にする（§49）。切り捨て
    # 文脈の到達は読込の冷温差と追加取得往復数が律速で、投入時点で
    # 監督側が取消・範囲を絞った再投入・予算変更を判断する材料に
    # なる。依頼量が欠測の記録ではnullと明示し、推奨判定はしない。
    breakdown = manifest.get('input_breakdown') or {}
    full_prompt_tokens = breakdown.get('full_prompt_tokens')
    summary = {
        'detail': 'summary',
        'files': files,
        'files_count': len(files),
        'truncated_count': truncated,
        'unsupplied_count': unsupplied,
        'instruction_files': instruction_files,
        'instruction_files_count': len(instruction_files),
        'context_token_budget': manifest.get('context_token_budget'),
        'context_ceiling_tokens': manifest.get(
            'context_ceiling_tokens'),
        'full_prompt_tokens': (full_prompt_tokens
                               if isinstance(full_prompt_tokens,
                                             (int, float)) else None),
        'budget_class': manifest.get('budget_class'),
        'budget_seconds': manifest.get('budget_seconds'),
        'detail_via': 'get_delegation_session の manifest',
    }
    if has_outline:
        # スパン内でも索引行とは限らず、索引行は存在確認のみで
        # 本文の挙動説明の根拠にはならない（§47・§48）。
        summary['outline_note'] = (
            '索引行は定義・見出しの存在確認のみ。スパン内でも'
            '索引行とは限らず、本文の挙動説明の根拠は供給範囲か'
            '追加取得による')
    return summary


def continuation_slice(path, start, end, supplied_ranges):
    """要求範囲から未供給の続きスライスを返す。

    supplied_ranges は {'path','range':[開始,終了]} の列。要求の先頭から
    連続して供給済みの部分を飛ばし、続きがあれば (開始, 終了, 変換したか)
    を返す。全て供給済みなら None。同じ範囲の再要求を無進展で終わらせず、
    次の未供給部分へ進めるための決定的処理であり、意味判断はしない。
    """
    covered_end = start - 1
    ranges = sorted(
        (r['range'][0], r['range'][1]) for r in supplied_ranges
        if r.get('path') == path and r.get('range')
        and type(r['range'][0]) is int and type(r['range'][1]) is int)
    for range_start, range_end in ranges:
        if range_start <= covered_end + 1:
            covered_end = max(covered_end, range_end)
    if covered_end < start:
        return start, end, False
    if covered_end >= end:
        return None
    return covered_end + 1, end, True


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
    （DESIGN_RECORD §26）。意味内容・根拠参照は書き換えない。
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
        cand = cand.replace('\\', '/')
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
    outline = _outline('\n'.join(lines[1:]), start, max_entries=60,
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
            for key in ('l1', 'g1', 'b1'):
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
                + '。それ以外は [根拠: path] を付けないこと')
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
class SessionStore(JsonRecordStore):
    """委任セッションの永続記録。runtime配下JSON、直近SESSION_KEEP件。

    直列化・原子置換・破損隔離は JsonRecordStore（§31/§32）が担う。
    """

    def __init__(self, path):
        super().__init__(path, SESSION_KEEP)

    def create(self, record):
        record = dict(record)
        record.setdefault('session_id', uuid.uuid4().hex[:16])
        record.setdefault('created_at', time.time())
        record.setdefault('attempts', [])
        record.setdefault('rejections', [])
        with self._lock:
            sessions = self._load()
            sessions.append(record)
            self._save(sessions)
        return record

    def get(self, session_id):
        with self._lock:
            for s in self._load():
                if s.get('session_id') == session_id:
                    return s
        return None

    def list(self, limit=20, status=None):
        # 長い委任で呼び出し側が時間切れになっても、セッションIDを
        # 知らなくても直近の記録から結果を回収できるようにする。
        # 一覧は要約だけを返し、本文は get で取得する。
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be an integer in 1..100')
        with self._lock:
            sessions = self._load()
        # 予約判定の集計入口（§31）。状態フィルタや表示件数に依らず
        # 全記録の入力内訳から集計し、記録不足を明示する。集計で
        # 予約を自動変更しない。
        reserve_summary = summarize_input_breakdowns([
            {'input_breakdown': (s.get('manifest') or {}).get(
                'input_breakdown'),
             'context_summarization': s.get('context_summarization')}
            for s in sessions])
        if status is not None:
            sessions = [s for s in sessions if s.get('status') == status]
        out = []
        for s in reversed(sessions[-limit:]):
            manifest = s.get('manifest') or {}
            # 起動時interrupted化（§31）前から残る記録や、別プロセスで
            # 実行中の記録を見分けるため stale 表示は残す。
            updated = s.get('updated_at') or s.get('created_at') or 0
            stale = (s.get('status') == 'running'
                     and time.time() - updated > 900)
            out.append({
                'session_id': s.get('session_id'),
                'status': s.get('status'), 'phase': s.get('phase'),
                'phase_history': s.get('phase_history') or [],
                'thinking_chars': s.get('thinking_chars') or 0,
                'progress_summary': s.get('progress_summary') or {},
                'cancel_requested': bool(s.get('cancel_requested_at')),
                'cancel_requested_at': s.get('cancel_requested_at'),
                'stale': stale,
                'role': s.get('role'), 'model': s.get('model'),
                'workspace': manifest.get('workspace'),
                'purpose': manifest.get('purpose'),
                'parent_session_id': s.get('parent_session_id'),
                'work_session_id': s.get('work_session_id'),
                'continuation': s.get('continuation'),
                'created_at': s.get('created_at'),
                'updated_at': s.get('updated_at'),
                'elapsed_seconds': s.get('elapsed_seconds'),
                'attempts': len(s.get('attempts') or []),
                'answer_chars': len(s.get('answer') or ''),
                'partial_answer_chars': len(s.get('partial_answer') or ''),
                'rejections': len(s.get('rejections') or []),
                # 最新の採否（§41）。未記録はNoneで不採用と区別する。
                'outcome': (s.get('outcome') or {}).get('outcome'),
                # 付け忘れ防止（§42）。一覧は密度を下げないよう
                # 真偽だけを出し、案内本文は回収応答側に置く。
                'outcome_unrecorded': (
                    s.get('status') in FINISHED_STATUSES
                    and (s.get('outcome') or {}).get('outcome')
                    not in ('adopted', 'partial', 'rejected')),
            })
        return {'sessions': out, 'total': len(sessions),
                'reserve_summary': reserve_summary,
                # 投入時の予算目安（§37）。全記録の実績集計で、
                # 自動で予算を変えず推奨判定もしない。
                'budget_guidance': summarize_budget_history(sessions)}

    def budget_guidance(self, model=None, thinking=None,
                        detail='full', budget_class=None):
        """過去実績の予算目安（§37）。一致なしは件数0を明示する。

        detail='summary' は結果・受付応答向けの要点（§44）で、
        詳細集計は一覧応答（detail=full）に残す。
        """
        with self._lock:
            sessions = self._load()
        return summarize_budget_history(
            sessions, model=model, thinking=thinking,
            detail=detail, budget_class=budget_class)

    def update(self, session_id, **fields):
        with self._lock:
            sessions = self._load()
            for s in sessions:
                if s.get('session_id') == session_id:
                    s.update(fields)
                    s['updated_at'] = time.time()
                    self._save(sessions)
                    return s
        return None

    def update_if_status(self, session_id, expected, **fields):
        """状態が expected のときだけ更新する。取消・最終状態の競合で
        後着の更新が確定状態を上書きしないための入口（§31）。"""
        with self._lock:
            sessions = self._load()
            for s in sessions:
                if s.get('session_id') == session_id:
                    if s.get('status') != expected:
                        return None
                    s.update(fields)
                    s['updated_at'] = time.time()
                    self._save(sessions)
                    return s
        return None

    def mark_interrupted(self):
        """起動時に running 記録を interrupted 化する（§31）。

        背景実行はメモリ内のみで再起動を跨げない。到達点
        （partial・attempts・manifest）を保持し、継続入口を付けて
        呼び出し側が再開できる形にする。最終状態は上書きしない。
        """
        changed = []
        with self._lock:
            sessions = self._load()
            for s in sessions:
                if s.get('status') != 'running':
                    continue
                s.update(
                    status='interrupted', phase='done',
                    failure_code='restart_interrupted',
                    interrupted_at=time.time(),
                    continuation={
                        'session_id': s.get('session_id'),
                        'work_session_id': s.get('work_session_id'),
                        'how': 'delegate_* に session_id を指定して継続、'
                               'または continue_work_session'})
                s['updated_at'] = time.time()
                changed.append(s.get('session_id'))
            if changed:
                self._save(sessions)
        return changed

    def record_outcome(self, session_id, outcome, reason=None):
        """委任成果の採否を記録する（§41）。

        到達状態（status）は変えない。採否で status を書き換えると
        完了率の集計が歪むためである。partial/rejected で理由が
        ある場合は却下理由記録へも同期し、継続・後続委任の文脈
        注入で同じ誤りを繰り返させない。履歴は outcomes に残し、
        最新を outcome に置く。
        """
        from .budget_guidance import OUTCOMES
        if outcome not in OUTCOMES:
            raise ValueError('Unknown outcome: ' + repr(outcome))
        with self._lock:
            s = self.get(session_id)
            if s is None:
                return None
            entry = {'outcome': outcome, 'reason': reason,
                     'at': time.time()}
            outcomes = list(s.get('outcomes') or []) + [entry]
            fields = {'outcomes': outcomes, 'outcome': entry}
            if outcome in ('partial', 'rejected') and reason:
                rejections = list(s.get('rejections') or [])
                rejections.append({'category': 'outcome_' + outcome,
                                   'text': reason, 'at': entry['at']})
                fields['rejections'] = rejections
            return self.update(session_id, **fields)

    def add_rejection(self, session_id, category, text):
        with self._lock:
            s = self.get(session_id)
            if s is None:
                return None
            s.setdefault('rejections', []).append(
                {'category': category, 'text': text, 'at': time.time()})
            return self.update(session_id, rejections=s['rejections'],
                               status='rejected')
