# -*- coding: utf-8 -*-
"""全件回帰の実施状態の永続記録と自動昇格判定（DESIGN_RECORD §53）。

関係試験だけで自動適用を重ねると、選定外の回帰が長期間検出されない。
最終合格時刻・最終結果・失敗名・最終合格以降の自動適用回数を記録し、
次回自動適用候補の検証を全件へ昇格すべきかを決定的に判定する。
未実施・失敗を合格扱いしない。記録が無い初回は安全側で昇格する。
"""
import json
import time
from pathlib import Path, PurePosixPath

# 昇格間隔（§53で開発側判定）。回数と時間のどちらか早い方で昇格する。
AUTO_PROMOTE_LIMIT = 10
FULL_PASS_MAX_AGE_SECONDS = 12 * 3600
_STATE_FILE = 'full-regression-state.json'
_FAILED_STATUSES = ('fail', 'error', 'timeout')


def _state_path(base):
    return Path(base) / '.localai-work' / _STATE_FILE


def _default_state():
    return {'last_full_status': None, 'last_full_at': None,
            'last_full_pass_at': None, 'last_full_test_count': None,
            'last_full_failures': [],
            'auto_promotes_since_full_pass': 0, 'corrupt': False}


def load_state(base):
    """状態を読む。無い場合は既定値、壊れている場合は corrupt=True。

    破損を合格扱いにしないため、corrupt は昇格要否で全件昇格に倒す。
    """
    path = _state_path(base)
    if not path.is_file():
        return _default_state()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        state = _default_state()
        state['corrupt'] = True
        return state
    if not isinstance(data, dict):
        state = _default_state()
        state['corrupt'] = True
        return state
    state = _default_state()
    for key in state:
        if key in data:
            state[key] = data[key]
    if not isinstance(state['last_full_failures'], list):
        state['last_full_failures'] = []
    if type(state['auto_promotes_since_full_pass']) is not int:
        state['auto_promotes_since_full_pass'] = 0
    return state


def _save_state(base, state):
    path = _state_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                   encoding='utf-8', newline='\n')
    tmp.replace(path)


def escalation_reason(state, now=None):
    """全件昇格が要る理由。不要なら None。"""
    now = time.time() if now is None else now
    if state.get('corrupt'):
        return '全件回帰状態の記録が破損しているため'
    if state.get('last_full_status') in _FAILED_STATUSES:
        return '前回全件回帰が失敗しているため'
    if not state.get('last_full_pass_at'):
        return '全件回帰の合格記録が無いため'
    if state.get('auto_promotes_since_full_pass', 0) >= AUTO_PROMOTE_LIMIT:
        return ('最終合格以降の自動適用が%d回に達したため'
                % state['auto_promotes_since_full_pass'])
    if now - state['last_full_pass_at'] > FULL_PASS_MAX_AGE_SECONDS:
        return '最終合格から12時間を超えたため'
    return None


def is_docs_only(names):
    """変更が docs 配下の .md だけか（§53の試験なし範囲・昇格免除）。"""
    names = [str(name).replace('\\', '/') for name in (names or [])]
    if not names:
        return False
    for name in names:
        path = PurePosixPath(name)
        if path.suffix.lower() != '.md' or 'docs' not in path.parts[:-1]:
            return False
    return True


def record_full_result(base, result, now=None):
    """全件実行結果を記録する。pass 以外は合格時刻を更新しない。"""
    now = time.time() if now is None else now
    state = load_state(base)
    status = result.get('status')
    failures = [line.strip() for line in
                str(result.get('log_tail') or '').splitlines()
                if line.startswith(('FAIL: ', 'ERROR: '))]
    state['last_full_status'] = status
    state['last_full_at'] = now
    state['last_full_test_count'] = result.get('test_count')
    state['last_full_failures'] = failures[:50]
    state['corrupt'] = False
    if status == 'pass':
        state['last_full_pass_at'] = now
        state['auto_promotes_since_full_pass'] = 0
    _save_state(base, state)
    return state


def record_auto_promote(base):
    """自動適用1回を数える。記録失敗で反映自体は戻さない前提で呼ぶ。"""
    state = load_state(base)
    state['auto_promotes_since_full_pass'] = \
        state.get('auto_promotes_since_full_pass', 0) + 1
    _save_state(base, state)
    return state


def health_summary(base, now=None):
    """health 表示用。状態・失敗名・昇格要否と理由だけを出す。"""
    state = load_state(base)
    reason = escalation_reason(state, now=now)
    return {**state, 'full_regression_due': reason is not None,
            'full_regression_due_reason': reason,
            'auto_promote_limit': AUTO_PROMOTE_LIMIT,
            'full_pass_max_age_seconds': FULL_PASS_MAX_AGE_SECONDS}
