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


def _git(root, *args, timeout=60):
    import os
    import shutil
    import subprocess
    exe = shutil.which('git')
    if not exe:
        raise RuntimeError('git executable not found')
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C.UTF-8'}
    result = subprocess.run([exe, '-C', str(root), '-c', 'core.quotepath=false', *args],
                            capture_output=True, env=env, timeout=timeout)
    out = result.stdout.decode('utf-8', 'replace')
    if result.returncode:
        raise RuntimeError('git ' + args[0] + ' failed: '
                           + result.stderr.decode('utf-8', 'replace')[:800])
    return out


def auto_promote_candidate(base, job_id, diff_hash, goal='', verification_level=''):
    """承認なし自動適用: 正式反映して git コミットまで行う。

    呼び出し側 (runner) が verification_level=none/related 合格と
    ローカル設定 allow_auto_promote を確認した場合だけ呼ぶ。
    コミットが条件で、失敗したら反映を戻す。戻しも失敗したら明示エラー。
    """
    import sqlite3
    base = Path(base).resolve()
    guard = _load_guard(base)
    folder, root, files, candidate = guard.load(base, job_id)
    # 先に git リポジトリとコミット対象パスを確定する。反映後に
    # コミットできないと分かる事態を避けるための事前確認。
    top = Path(_git(root, 'rev-parse', '--show-toplevel').strip()).resolve()
    if not root.is_relative_to(top):
        raise RuntimeError('候補ルートが git リポジトリ外です: ' + str(root))
    prefix = root.relative_to(top).as_posix()
    result = promote_candidate(base, job_id, diff_hash)
    changed = result.get('changed', [])
    if result.get('already_promoted'):
        return {**result, 'auto_promoted': True, 'committed': False,
                'detail': '既に正式反映済みのため再コミットしません'}
    paths = [(prefix + '/' + name) if prefix != '.' else name for name in changed]
    message = (goal.strip()[:200] or '自動適用') + '\n\n' \
        + 'Job: ' + str(job_id) + '\n' \
        + 'Verification-Level: ' + (verification_level or 'unknown') + '\n' \
        + 'Via: Local AI Studio auto_promote'
    try:
        _git(top, 'add', '-A', '--', *paths)
        _git(top, 'commit', '-q', '-m', message, '--only', '--', *paths)
        head = _git(top, 'rev-parse', 'HEAD').strip()
    except Exception as commit_error:
        # コミット失敗時は反映を戻す。戻し失敗は握り潰さず両方を明示する。
        try:
            guard.rollback(base, job_id, require_stopped=False)
        except Exception as rollback_error:
            raise RuntimeError(
                '自動適用のコミットに失敗し、反映の取り消しにも失敗しました。'
                '手動確認が必要です。commit: ' + str(commit_error)
                + ' / rollback: ' + str(rollback_error)) from commit_error
        raise RuntimeError('自動適用のコミットに失敗したため反映を取り消しました: '
                           + str(commit_error)) from commit_error
    journal_path = folder / 'promotion.json'
    try:
        journal = json.loads(journal_path.read_text(encoding='utf-8'))
        journal['auto_promoted'] = True
        journal['commit'] = head
        journal['verification_level'] = verification_level
        journal_path.write_text(json.dumps(journal, indent=2), encoding='utf-8')
    except (OSError, ValueError):
        pass
    return {**result, 'auto_promoted': True, 'committed': True,
            'commit': head, 'paths': paths,
            'detail': '承認なしで正式反映し、gitコミットしました。'
                      '戻す場合はこのコミットを revert してください。'
                      '稼働中プロセスは旧コードのままなので再起動が必要です'}
