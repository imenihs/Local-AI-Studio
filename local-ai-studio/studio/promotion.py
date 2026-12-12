# -*- coding: utf-8 -*-
"""候補の正式反映（Web UI承認経由）。

正式反映はローカル承認のみという原則は変えない。Web UI からの承認は、
許可ネットワーク（localhost / LAN / VPN、プロキシ経由は拒否）からの
直接アクセスで、人が差分を確認して確認ダイアログを通した場合だけ
integration 側がここを呼ぶ。MCP からは到達できない。

実処理は release_guard（ハッシュ照合・バックアップ・ジャーナル）に委ね、
ここでは差分ハッシュの一致確認と結果の整形だけを行う。
"""
import importlib.util
import json
from pathlib import Path


def _load_guard(base):
    path = Path(base) / 'release_guard.py'
    spec = importlib.util.spec_from_file_location('localai_release_guard', path)
    if spec is None or spec.loader is None:
        raise RuntimeError('release_guard.py が見つかりません: ' + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def promotion_status(base, job_id):
    """反映済みかどうかを promotion.json から読む。無ければ None。"""
    journal = Path(base) / '.localai-work' / str(job_id) / 'promotion.json'
    if not journal.is_file():
        return None
    try:
        data = json.loads(journal.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'status': 'unknown'}
    return {'status': data.get('status'), 'changed': data.get('changed', [])}


def promote_candidate(base, job_id, diff_hash):
    """差分確認済みの候補を承認して正式反映する。

    diff_hash は画面で確認した差分のハッシュで、ジョブ記録と一致する
    場合だけ進める（確認した中身と反映する中身の同一性を保つ）。
    """
    base = Path(base).resolve()
    if not isinstance(diff_hash, str) or not diff_hash:
        raise ValueError('差分ハッシュが必要です。差分を確認してから承認してください')
    existing = promotion_status(base, job_id)
    if existing and existing.get('status') == 'promoted':
        return {'promoted': True, 'already_promoted': True,
                'changed': existing.get('changed', []),
                'restart_required': True,
                'detail': 'この候補は既に正式反映済みです'}
    guard = _load_guard(base)
    result = guard.completed(base, job_id)
    if result.get('diff_hash') != diff_hash:
        raise RuntimeError('差分が確認時点から変わっています。差分を再確認してください')
    guard.approve(base, job_id, confirmed=True)
    # 本体稼働中の反映を許すため停止確認は行わない。稼働中プロセスは
    # 旧コードで動き続けるので、反映後の再起動が必要な旨を返す。
    guard.promote(base, job_id, require_stopped=False)
    status = promotion_status(base, job_id) or {}
    return {'promoted': True, 'already_promoted': False,
            'changed': status.get('changed', []),
            'restart_required': True,
            'detail': '正式反映しました。稼働中プロセスは旧コードのままなので、'
                      '反映を有効にするには再起動してください'}
