# 投入時の予算クラス目安（§37）。過去の委任実績を集計して判断材料だけを
# 出す。自動で予算を変えず、推奨クラスの自動判定もしない。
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


def summarize_budget_history(sessions, model=None, thinking=None):
    """モデル・thinking・予算クラス別の実績集計（§37）。

    model/thinking を指定すると一致する実績だけを集計し、一致が
    無ければ件数0を明示する。実績が薄い間の目安は信頼度が低い
    ことを note で示し、件数を誇張しない。
    """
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
        classes[name] = {
            'records': len(group),
            'statuses': dict(Counter(s.get('status') for s in group)),
            'complete_rate': round(
                sum(1 for s in group if s.get('status') == 'complete')
                / len(group), 3),
            'extended_rate': round(
                sum(1 for p in progress if p.get('budget_extended'))
                / len(group), 3),
            'avg_budget_used_percent': _avg(
                [p.get('budget_used_percent') for p in progress]),
            'avg_thinking_chars_per_minute': _avg(
                [p.get('thinking_chars_per_minute') for p in progress]),
            'avg_elapsed_seconds': _avg(
                [s.get('elapsed_seconds') for s in group]),
        }
    return {
        'basis': 'past_delegation_sessions',
        'model': model,
        'thinking': thinking,
        'records': len(rows),
        'by_budget_class': classes,
        'note': ('過去実績の集計であり、自動で予算は変更しない。'
                 '推奨クラスの自動判定もしない。件数が少ない'
                 '組み合わせの目安は信頼度が低い。'),
    }
