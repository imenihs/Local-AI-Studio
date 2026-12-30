# 委任セッション（設計ID T第1段階）。文脈manifest・期限予算・訂正ループ・
# 却下理由・結果エンベロープを、意味判断を代行せずに記録・強制する層。
# 決定的処理は形式検証・安全境界・資源管理・状態記録に限る。
"""Delegation session records, context manifest, budget and correction helpers."""
import hashlib, json, os, re, threading, time, uuid
from pathlib import Path

from . import request_trace
from .budget_guidance import FINISHED_STATUSES, summarize_budget_history
from .delegation_evidence import (
    _COVERAGE_RE, _EVIDENCE_RANGE_RE, _EVIDENCE_RANGE_TOKEN_RE,
    _EVIDENCE_RE, _INFORMAL_RANGE_RE, _format_ranges,
    _informal_evidence_checks, _outline, _outline_lines,
    _range_covered, coverage_declarations,
    coverage_table, derive_coverage, evidence_range_sources,
    evidence_ranges, evidence_ref_checks, evidence_refs,
    normalize_carried_answer, normalize_evidence_ref, parse_evidence_ref,
    parse_evidence_ref_ranges, parse_fetch_requests,
    summarize_fetched_section, validate_answer, validate_coverage)
from .record_store import JsonRecordStore
from .line_numbers import number_lines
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
        # 番号を付けた形で渡す（§115）。
        shown = number_lines(text, got_start)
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
        # 番号の分だけで、全部渡せる本文を半分に減らさない。予算は文脈の6割なので、
        # 1割までのはみ出しは残りの分に収まる。
        if estimate(shown) <= remaining or (
                estimate(text) <= remaining
                and estimate(shown) <= remaining * 1.1):
            entry.update({'chars_supplied': len(text),
                          'tokens_supplied': estimate(shown),
                          'truncated': False,
                          'supplied_range': [got_start, got_end],
                          'next_start': None})
            sections.append(
                f'--- {path} ({got_start}-{got_end}行, sha256:{digest[:12]}) ---\n{shown}')
            remaining = max(0, remaining - estimate(shown))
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
            body = fit_text(shown, body_budget) if body_budget else ''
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
        request_trace.stamp(record)
        with self._lock:
            sessions = self._load()
            sessions.append(record)
            self._save(sessions)
        return record

    def snapshot(self):
        """全記録の写し（集計用。設計ID T の速度実測の読み出しに使う）。"""
        with self._lock:
            return list(self._load())

    def get(self, session_id):
        with self._lock:
            for s in self._load():
                if s.get('session_id') == session_id:
                    return s
        return None

    def list(self, limit=20, status=None, visible=None):
        # 長い委任で呼び出し側が時間切れになっても、セッションIDを
        # 知らなくても直近の記録から結果を回収できるようにする。
        # 一覧は要約だけを返し、本文は get で取得する。
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be an integer in 1..100')
        with self._lock:
            sessions = self._load()
        if visible is not None:
            # 他人の記録は件数・集計にも含めない（§76）。
            sessions = [s for s in sessions if visible(s) is not None]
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
                request_trace.FIELD: s.get(request_trace.FIELD),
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
