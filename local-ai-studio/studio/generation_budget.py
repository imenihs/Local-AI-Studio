# -*- coding: utf-8 -*-
"""委任の出力上限を時間予算と実測速度から決める（設計ID T 対策1）。

従来は、トークン上限（役割ごとの固定値）と時間予算（クラスごとの固定値）が
別々に決まっていて矛盾していた。たとえば gemma（約 20 tok/s）では、quick の
時間内に初回の上限 4096 にすら届かなかった。上限到達で上限を倍にして作り直す
段も、時間予算の中ではほぼ実行できなかった。

ここでは上限を時間予算に一本化する。
- 出力上限 = 残り時間（延長分を含む）× そのモデルで最近測った最大の生成速度。
- 生成を止めるのは時間予算の役目のまま。上限はコンテキスト長の確保量を
  決めるためだけに使う。最大速度を使うので、時間より先に上限で止まることは
  観測した速度の範囲では起きない。
- 速度は委任記録の推論試行（generation_tps）から取る。GPU は表示や他アプリと
  共有していて、同じ要求でも 8〜30 tok/s の幅で変わる（2026-12-21 実測）。
  そのため VRAM 計測の単発値ではなく、委任時の実測を使う。
- 記録が足りないモデルは従来の固定値に戻し、その理由を記録に残す。
"""

MIN_SAMPLES = 3       # これ未満の実測しかなければ固定値に戻す
RECENT_SAMPLES = 10   # 直近この件数の実測だけを見る（モデル更新・環境変化に追従）
MIN_TOKENS = 512      # 時間予算が極端に短い場合でも最低限の回答枠を残す


def recent_generation_tps(sessions, model, limit=RECENT_SAMPLES):
    """委任記録から、指定モデルの直近の生成速度（tok/s）を新しい順に返す。

    完了フレームが届いた試行（stop / length）の実測値だけを使う。
    """
    speeds = []
    ordered = sorted((s for s in sessions or [] if isinstance(s, dict)),
                     key=lambda s: s.get('created_at') or 0, reverse=True)
    for session in ordered:
        if session.get('model') != model:
            continue
        for attempt in reversed(session.get('attempts') or []):
            if not isinstance(attempt, dict):
                continue
            for record in reversed(attempt.get('inference') or []):
                if not isinstance(record, dict):
                    continue
                tps = record.get('generation_tps')
                if (record.get('finish') in ('stop', 'length')
                        and isinstance(tps, (int, float)) and tps > 0):
                    speeds.append(float(tps))
                    if len(speeds) >= limit:
                        return speeds
    return speeds


def time_based_generation(sessions, model, budget_seconds, extension_ratio):
    """(出力上限トークン数 または None, 根拠の記録) を返す。

    None は「固定値に戻す」を意味する。根拠は委任記録にそのまま残す。
    """
    speeds = recent_generation_tps(sessions, model)
    if len(speeds) < MIN_SAMPLES:
        return None, {'basis': 'fixed',
                      'reason': 'insufficient_speed_records',
                      'samples': len(speeds), 'required': MIN_SAMPLES}
    seconds = max(0.0, float(budget_seconds)) * (1.0 + float(extension_ratio))
    tps = max(speeds)
    tokens = max(MIN_TOKENS, int(seconds * tps))
    return tokens, {'basis': 'time_budget', 'seconds': round(seconds, 1),
                    'tps': round(tps, 2), 'samples': len(speeds),
                    'tokens': tokens}
