# 投入時の予算クラス目安（§37・§38・§39）。過去の委任実績を集計して
# 判断材料だけを出す。自動で予算を変えず、推奨判定もしない。
# §38: 依頼量帯で層別し、欠測は分母から除いて件数を明示する。
# §39: 全体のモデル×thinking内訳と実測カバレッジ要約を先頭に出す。
# §40: 直近20件のカバレッジを併記し、古い欠測と現在の記録品質を分ける。
# §41: 委任成果の採否（採用/一部採用/不採用）をモデル×役割別に併記する。
# §42: 未記録の終了済み委任へ記録案内を出し、付け忘れを防ぐ（必須化しない）。
# §43: 直近20件の記録率を併記し、促しの効果を全体率と分けて読める形にする。
# §44: 結果・受付応答では目安を要点へ絞り、詳細集計は一覧に残す。
"""Budget guidance aggregated from past delegation sessions."""
from collections import Counter

# 到達状態の判断材料になる終了状態だけを集計する。実行中・取消・
# 資源待ち・失敗は予算選択の実績にならないため除く。
FINISHED_STATUSES = ('complete', 'partial', 'budget_exceeded',
                     'format_error', 'model_idle')


def _thinking_key(value):
    if value is True:
        return 'thinking'
    if value is False:
        return 'no_thinking'
    return 'default'


def _avg(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return round(sum(values) / len(values), 1) if values else None


# 依頼量帯（§38）。full_prompt_tokens（推定トークン）で分ける。
# 実績が薄い帯の率を隠す固定閾値は置かず、件数を明示して出す。
REQUEST_BANDS = ('unknown', 'lt_1000', '1000_2999', '3000_5999',
                 'gte_6000')


def _request_tokens(session):
    breakdown = (session.get('manifest') or {}).get('input_breakdown') or {}
    value = breakdown.get('full_prompt_tokens')
    return value if isinstance(value, (int, float)) else None


def _request_band(value):
    if value is None:
        return 'unknown'
    if value < 1000:
        return 'lt_1000'
    if value < 3000:
        return '1000_2999'
    if value < 6000:
        return '3000_5999'
    return 'gte_6000'


def _measured(values):
    """平均と実測・欠測件数。欠測を実測0と混同しない（§38）。"""
    numeric = [v for v in values if isinstance(v, (int, float))]
    return {'avg': _avg(numeric), 'measured': len(numeric),
            'missing': len(values) - len(numeric)}


def _coverage_item(measured, total):
    # §39: 実測・欠測・カバレッジ率。対象0件では率をnullにして
    # 「未実測」と「実測0%」を混同しない。
    return {'measured': measured, 'missing': total - measured,
            'coverage_rate': (round(measured / total, 3)
                              if total else None)}


# 直近カバレッジの対象件数（§40）。件数区切りで対象を安定させ、
# 全体率と比較できる形にする。信頼度の固定閾値ではない。
RECENT_COVERAGE_LIMIT = 20


def _coverage_summary(rows):
    """対象記録の実測カバレッジ要約（§39・§40で共通）。"""
    progress = [s.get('progress_summary') or {} for s in rows]
    return {
        'records': len(rows),
        'request_tokens': _coverage_item(
            sum(1 for s in rows if _request_tokens(s) is not None),
            len(rows)),
        'extended': _coverage_item(
            sum(1 for p in progress
                if isinstance(p.get('budget_extended'), bool)),
            len(rows)),
        'budget_used_percent': _coverage_item(
            sum(1 for p in progress
                if isinstance(p.get('budget_used_percent'),
                              (int, float))),
            len(rows)),
        'thinking_chars_per_minute': _coverage_item(
            sum(1 for p in progress
                if isinstance(p.get('thinking_chars_per_minute'),
                              (int, float))),
            len(rows)),
        'elapsed_seconds': _coverage_item(
            sum(1 for s in rows
                if isinstance(s.get('elapsed_seconds'), (int, float))),
            len(rows)),
    }


# 採否の区分（§41）。到達状態とは別軸で、監督側の採否だけを表す。
OUTCOMES = ('adopted', 'partial', 'rejected')


def outcome_prompt(session_id, status, outcome):
    """採否未記録の案内（§42）。

    終了済みで未記録のときだけ返す。記録済み・実行中・集計対象外の
    状態では出さない。記録は必須ではなく、未記録でも回収・継続は
    止めない。未記録を不採用と数えない（§41）。
    """
    if status not in FINISHED_STATUSES or outcome in OUTCOMES:
        return None
    return {
        'unrecorded': True,
        'session_id': session_id,
        'how': ('record_delegation_outcome に session_id と '
                'outcome=adopted/partial/rejected（reason任意）を'
                '指定して記録。必須ではなく、未記録でも回収・継続は'
                '止まらない。未記録は不採用と数えない'),
    }


def _outcome_of(session):
    outcome = (session.get('outcome') or {}).get('outcome')
    return outcome if outcome in OUTCOMES else None


def _outcome_bucket(group):
    # 未記録は不採用と数えず、分母は記録件数だけにする（§41）。
    counts = Counter(_outcome_of(s) for s in group
                     if _outcome_of(s) is not None)
    recorded = sum(counts.values())
    return {
        'records': len(group),
        'recorded': recorded,
        'unrecorded': len(group) - recorded,
        # 記録率（§43）。全体と直近を同じ定義で比較できるよう
        # 全ての集計に付ける。対象0件ではnullにして「未記録」と
        # 「記録率0%」を混同しない。
        'recorded_rate': (round(recorded / len(group), 3)
                          if group else None),
        'adopted': counts.get('adopted', 0),
        'partial': counts.get('partial', 0),
        'rejected': counts.get('rejected', 0),
        'usable_rate': (round(
            (counts.get('adopted', 0) + counts.get('partial', 0))
            / recorded, 3) if recorded else None),
        'adopted_rate': (round(counts.get('adopted', 0) / recorded, 3)
                         if recorded else None),
    }


def _outcome_summary(rows, recent_rows):
    """モデル×役割別の採否内訳（§41）と直近記録率（§43）。

    完了率だけでは成果が使えたか判定できないため、採否記録のある
    ものだけを分母に使えた率を示す。記録が薄い間の率は件数と
    未記録件数を併記して誤読を防ぎ、自動判定はしない。直近20件
    （§40と同じ区切り）の記録率を併記し、促しの接点が効いて
    いるかを全体の過去未記録に埋もれず読める形にする。モデル×
    役割別の直近細分は、薄い実測がさらに割れるため入れない。
    """
    by_model_role = {}
    for s in rows:
        key = (s.get('model') or 'unknown', s.get('role') or 'unknown')
        by_model_role.setdefault(key, []).append(s)
    return {
        **_outcome_bucket(rows),
        'recent': {
            'window': 'latest_20_finished_by_created_at',
            **_outcome_bucket(recent_rows),
        },
        'by_model_role': {
            model_name: {
                role: _outcome_bucket(group)
                for (m, role), group in sorted(by_model_role.items())
                if m == model_name
            } for model_name in sorted({m for m, _ in by_model_role})
        },
    }


def _coverage_rates(coverage):
    # §44: 要点では実測・欠測の内訳ではなくカバレッジ率だけを出す。
    # 内訳は一覧の詳細（detail=full）で辿れる。
    return {name: item['coverage_rate']
            for name, item in coverage.items() if name not in ('records', 'window')}


def _outcome_points(bucket):
    # §44: 記録率と使えた率を、記録件数・未記録件数と併せて出す。
    # 未記録を不採用と数えず、率の分母は記録件数だけ（§41）。
    return {name: bucket[name] for name in (
        'records', 'recorded', 'unrecorded', 'recorded_rate',
        'usable_rate')}


def _guidance_points(full, budget_class):
    """結果・受付応答向けの目安の要点（§44）。

    詳細集計は一覧応答（detail=full）に残し、ここでは監督側が
    毎回読む判断材料だけを出す。情報を捨てるのではなく取得
    経路を分け、詳細の取得先を明示する。固定の文字数上限で
    機械的に切る形は採らず、自動判定もしない。
    """
    outcome = full['outcome_summary']
    selected = full['by_budget_class'].get(budget_class) \
        if budget_class else None
    if selected is None:
        # 実績が無い選択クラスは件数0と率nullを明示する（§37）。
        selected_points = {
            'budget_class': budget_class, 'records': 0,
            'complete_rate': None, 'extended_rate': None,
            'avg_budget_used_percent': None}
    else:
        selected_points = {
            'budget_class': budget_class,
            'records': selected['records'],
            'complete_rate': selected['complete_rate'],
            'extended_rate': selected['extended_rate'],
            'avg_budget_used_percent':
                selected['avg_budget_used_percent']}
    return {
        'basis': full['basis'],
        'detail': 'summary',
        'model': full['model'],
        'thinking': full['thinking'],
        'records': full['records'],
        'coverage_rates': _coverage_rates(full['coverage']),
        'recent_coverage': {
            'window': full['recent_coverage']['window'],
            'records': full['recent_coverage']['records'],
            'coverage_rates': _coverage_rates(
                full['recent_coverage'])},
        'outcome': {
            **_outcome_points(outcome),
            'recent': {
                'window': outcome['recent']['window'],
                **_outcome_points(outcome['recent'])}},
        'selected_budget_class': selected_points,
        'detail_available': (
            'list_delegation_sessions の budget_guidance'
            '（detail=full）に詳細集計（coverage内訳・'
            'composition・by_budget_class・by_request_band・'
            'モデル×役割別採否）がある'),
        'note': ('過去実績の要点であり、自動で予算は変更しない。'
                 '推奨クラスの自動判定もしない。未記録は不採用と'
                 '数えない。'),
    }


def summarize_budget_history(sessions, model=None, thinking=None,
                             detail='full', budget_class=None):
    """モデル・thinking・予算クラス別の実績集計（§37）。

    model/thinking を指定すると一致する実績だけを集計し、一致が
    無ければ件数0を明示する。実績が薄い間の目安は信頼度が低い
    ことを note で示し、件数を誇張しない。detail='summary' では
    結果・受付応答向けに要点だけを返し、詳細は一覧に残す（§44）。
    """
    if detail not in ('full', 'summary'):
        raise ValueError('detail must be full or summary')
    rows = []
    for s in sessions or []:
        if not isinstance(s, dict) or s.get('status') not in FINISHED_STATUSES:
            continue
        manifest = s.get('manifest') or {}
        if model is not None and s.get('model') != model:
            continue
        if thinking is not None and _thinking_key(
                s.get('thinking')) != _thinking_key(thinking):
            continue
        rows.append(s)
    by_class = {}
    for s in rows:
        manifest = s.get('manifest') or {}
        name = manifest.get('budget_class') or 'custom'
        by_class.setdefault(name, []).append(s)
    classes = {}
    for name, group in sorted(by_class.items()):
        progress = [s.get('progress_summary') or {} for s in group]
        # 延長率は実測がある記録だけを分母にする（§38）。古い記録の
        # 欠測を「延長なし」と数えると実態より低く見えるため。
        extended = [p.get('budget_extended') for p in progress
                    if isinstance(p.get('budget_extended'), bool)]
        request = _measured([_request_tokens(s) for s in group])
        used = _measured([p.get('budget_used_percent') for p in progress])
        thinking_rate = _measured(
            [p.get('thinking_chars_per_minute') for p in progress])
        elapsed = _measured([s.get('elapsed_seconds') for s in group])
        classes[name] = {
            'records': len(group),
            'statuses': dict(Counter(s.get('status') for s in group)),
            'complete_rate': round(
                sum(1 for s in group if s.get('status') == 'complete')
                / len(group), 3),
            'extended_rate': (round(
                sum(1 for v in extended if v) / len(extended), 3)
                if extended else None),
            'extended_measured': len(extended),
            'extended_missing': len(group) - len(extended),
            'avg_budget_used_percent': used['avg'],
            'budget_used_measured': used['measured'],
            'budget_used_missing': used['missing'],
            'avg_thinking_chars_per_minute': thinking_rate['avg'],
            'thinking_rate_measured': thinking_rate['measured'],
            'thinking_rate_missing': thinking_rate['missing'],
            'avg_elapsed_seconds': elapsed['avg'],
            'elapsed_measured': elapsed['measured'],
            'elapsed_missing': elapsed['missing'],
            # 選択偏りを読めるよう平均依頼量を併記する（§38）。
            'avg_request_tokens': request['avg'],
            'request_tokens_measured': request['measured'],
            'request_tokens_missing': request['missing'],
        }
    # 依頼量帯×クラス層別（§38）。重い依頼が大きいクラスへ集まる
    # 選択偏りを、全体の完了率の逆転と混同せずに読める形にする。
    bands = {}
    for band in REQUEST_BANDS:
        band_rows = [s for s in rows
                     if _request_band(_request_tokens(s)) == band]
        band_classes = {}
        for name in sorted(by_class):
            group = [s for s in band_rows
                     if ((s.get('manifest') or {}).get('budget_class')
                         or 'custom') == name]
            if not group:
                continue
            band_classes[name] = {
                'records': len(group),
                'statuses': dict(Counter(s.get('status') for s in group)),
                'complete_rate': round(
                    sum(1 for s in group if s.get('status') == 'complete')
                    / len(group), 3),
            }
        bands[band] = {'records': len(band_rows),
                       'by_budget_class': band_classes}
    # 実測カバレッジ要約（§39）。薄い実測に基づく率を厚い実績と
    # 混同しないよう、目安の先頭で対象件数と各項目の実測割合を
    # 一目で読める形にする。集計は提示時に保持記録から計算する。
    coverage = _coverage_summary(rows)
    # 直近カバレッジ（§40）。古い欠測記録に引きずられた全体率と
    # 現在の記録品質を混同しないよう、終了済み記録の直近20件を
    # 記録時刻降順で切り、全体coverageの直後に併記する。対象が
    # 20件未満なら全件で、件数と区切り定義を明示する。
    recent_rows = sorted(
        rows,
        key=lambda s: (s.get('created_at')
                       if isinstance(s.get('created_at'), (int, float))
                       else float('-inf')),
        reverse=True)[:RECENT_COVERAGE_LIMIT]
    recent_coverage = {
        'window': 'latest_20_finished_by_created_at',
        **_coverage_summary(recent_rows),
    }
    # モデル×thinking内訳（§39）。全体集計の混在を内訳で読める形に
    # し、クラス集計全体の層別複製による細分化はしない。defaultは
    # thinking未指定、モデル未記録はunknownとして区別する。
    composition = {}
    for s in rows:
        model_name = s.get('model') or 'unknown'
        key = _thinking_key(s.get('thinking'))
        bucket = composition.setdefault(model_name, {}).setdefault(
            key, [])
        bucket.append(s)
    composition = {
        model_name: {
            key: {
                'records': len(group),
                'statuses': dict(Counter(
                    s.get('status') for s in group)),
                'complete_rate': round(
                    sum(1 for s in group
                        if s.get('status') == 'complete')
                    / len(group), 3),
            } for key, group in sorted(by_thinking.items())
        } for model_name, by_thinking in sorted(composition.items())
    }
    full = {
        'basis': 'past_delegation_sessions',
        'detail': 'full',
        'model': model,
        'thinking': thinking,
        'records': len(rows),
        'coverage': coverage,
        'recent_coverage': recent_coverage,
        'composition': composition,
        'outcome_summary': _outcome_summary(rows, recent_rows),
        'by_budget_class': classes,
        'by_request_band': bands,
        'note': ('過去実績の集計であり、自動で予算は変更しない。'
                 '推奨クラスの自動判定もしない。件数が少ない'
                 '組み合わせの目安は信頼度が低い。まずcoverageで'
                 '実測の薄さと、compositionでモデル・thinkingの'
                 '混在を確認すること。全体coverageは古い欠測を含むため、'
                 '現在の記録品質はrecent_coverage（直近20件）と'
                 '併せて読むこと。クラス間の完了率の差は依頼量帯'
                 '（by_request_band）と平均依頼量'
                 '（avg_request_tokens）を併せて読むこと。欠測項目は'
                 '分母から除き、欠測件数を明示する。採否（outcome_summary）'
                 'は記録のあるものだけを分母とし、未記録を不採用と'
                 '数えない。記録の付け忘れ防止の効果は、全体の'
                 'recorded_rateと直近20件のoutcome_summary.recentの'
                 'recorded_rateを併せて読むこと。'),
    }
    if detail == 'summary':
        return _guidance_points(full, budget_class)
    return full
