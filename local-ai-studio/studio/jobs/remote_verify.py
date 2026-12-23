# -*- coding: utf-8 -*-
"""開発ジョブ本体へ組み込むリモート固定操作列。

候補生成後、対象PC側の独立worktreeへ候補ファイルを適用し、固定
テストプロファイルを実行して差分・結果を回収する。呼び出し側が
指定できるのは方式（ssh/agent）・登録済み対象・固定プロファイル名・
基準SHAだけであり、任意コマンド・任意操作列は受け付けない。
操作列そのものはサーバ側で固定する:

    probe -> repo_state -> read_instructions -> create_worktree
    -> apply_files -> run_checks -> collect_diff -> remove_worktree

GitHub方式（B）はここに含めない。Bは取得済みコミットSHAの検証が
前提で、未コミット候補ファイルを適用する経路を持たないためである。
候補をpushした後の検証は既存 github_verify_sha を使う。

安全側の決めごと:
- 基準SHAは必須。対象HEADが基準SHAと違う、または既存作業ツリーが
  dirty な場合は開始しない（未コミット変更を保全し、基準ずれで
  テストした結果を合格にしない）。
- 適用ファイルは候補範囲内だけ。秘密ファイルは送信前に拒否する。
  既存ファイルは期待ハッシュ、新規ファイルは不存在を必須とする。
- 指示ファイルは対象側でも取得し、ローカル収集分とパス・ハッシュが
  一致すること、機械的矛盾が無いことを適用前に確認する。本文は
  結果・イベントへ残さない。
- 未実施・失敗・拒否・タイムアウト・キャンセルは区別し、どれも
  合格にしない。リモート指定ジョブは auto_promote と併用できない
  （submit側で拒否し、実行側でも二重に抑止する）。
- worktreeは成功時に破棄する（keep_worktree 指定時を除く）。失敗・
  タイムアウト・キャンセル時は調査のため保持し、その旨を明示する。
  保持分は既存の保持期限クリーンアップ対象になる。再試行は新しい
  ジョブID＝新しいworktree／operation_id で行い、古い保持分と
  競合しない。同一ジョブ内の再実行では operation_id が固定される
  ため、エージェント側の冪等記録で二重実行されない。
"""
import asyncio
import hashlib
import re
import time

from ..instruction_conflicts import (detect_instruction_conflicts,
                                    format_conflicts)
from ..project_instructions import conflict_id
from ..remote_ops import is_secret_path, mask_secrets, validate_relative_path
from ..remote_ops.protocol import MAX_FILES_PER_OP, RemoteOpError

REMOTE_METHODS = ('ssh', 'agent')
REMOTE_SEQUENCE = ('probe', 'repo_state', 'read_instructions',
                   'create_worktree', 'apply_files', 'run_checks',
                   'collect_diff', 'remove_worktree')
_SPEC_KEYS = {'method', 'target', 'workspace', 'profile', 'base_sha',
              'timeout_seconds', 'keep_worktree'}
_TARGET_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')
_PROFILE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_SHA_RE = re.compile(r'^[0-9a-f]{40}$|^[0-9a-f]{64}$')
_WORKSPACE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')

# 段階状態から全体状態への写像。succeeded 以外は決して pass にしない。
_OVERALL = {'failed': 'fail', 'refused': 'refused',
            'not_executed': 'not_executed', 'timeout': 'timeout',
            'cancelled': 'cancelled'}


def normalize_remote_spec(spec):
    """remote指定の形を検証し、正規化する。未知項目は拒否する。"""
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise ValueError('remote must be an object')
    unknown = set(spec) - _SPEC_KEYS
    if unknown:
        raise ValueError(
            'Unknown remote field(s): ' + ', '.join(sorted(unknown))
            + '; arbitrary commands/operations are not accepted')
    method = spec.get('method')
    if method == 'github':
        raise ValueError(
            'remote.method=github is not supported in a development job: '
            'the GitHub method verifies an already-pushed commit SHA and '
            'cannot apply an uncommitted candidate; use github_verify_sha '
            'after pushing, or method ssh/agent for candidate verification')
    if method not in REMOTE_METHODS:
        raise ValueError('remote.method must be one of: ssh, agent')
    target = spec.get('target')
    if not isinstance(target, str) or not _TARGET_RE.match(target):
        raise ValueError('remote.target must name a registered SSH target '
                         'or agent id')
    profile = spec.get('profile')
    if not isinstance(profile, str) or not _PROFILE_RE.match(profile):
        raise ValueError('remote.profile must name a fixed test profile '
                         'configured on the target')
    base_sha = spec.get('base_sha')
    if not isinstance(base_sha, str) or not _SHA_RE.match(base_sha):
        raise ValueError('remote.base_sha must be a full pinned commit SHA')
    workspace = spec.get('workspace')
    if method == 'ssh' and workspace is not None:
        raise ValueError('remote.workspace is agent-only; an SSH target is '
                         'already bound to its configured remote root')
    if workspace is not None and (
            not isinstance(workspace, str)
            or not _WORKSPACE_RE.match(workspace)):
        raise ValueError('remote.workspace must name a workspace registered '
                         'on the client agent')
    timeout = spec.get('timeout_seconds', 900)
    if type(timeout) is not int or not 30 <= timeout <= 3600:
        raise ValueError('remote.timeout_seconds must be an int in 30..3600')
    keep = spec.get('keep_worktree', False)
    if type(keep) is not bool:
        raise ValueError('remote.keep_worktree must be boolean')
    normalized = {'method': method, 'target': target, 'profile': profile,
                  'base_sha': base_sha, 'timeout_seconds': timeout,
                  'keep_worktree': keep}
    if workspace is not None:
        normalized['workspace'] = workspace
    return normalized


def _step_summary(operation, operation_id, result):
    """操作結果を、本文・秘密を含まない要約へ落とす。"""
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    summary = {
        'operation': operation,
        'operation_id': operation_id,
        'status': result.get('status') or 'failed',
        'error_kind': result.get('error_kind'),
        'error_message': mask_secrets(
            str(result.get('error_message') or ''))[:1000] or None,
        'exit_code': result.get('exit_code'),
        'target_sha': result.get('target_sha'),
    }
    if operation == 'repo_state':
        summary['head_sha'] = data.get('head_sha') or data.get('head')
        summary['dirty'] = bool(data.get('dirty')
                                or data.get('dirty_count'))
    if operation == 'collect_diff':
        changed = data.get('changed_files')
        if changed is None:
            changed = [c.get('path') for c in data.get('changed') or []
                       if isinstance(c, dict)]
        summary['changed_files'] = [str(c) for c in changed or []][:100]
        summary['diff_sha256'] = data.get('diff_sha256')
        summary['diff_truncated'] = bool(data.get('diff_truncated'))
        summary['excluded_secret_count'] = data.get(
            'excluded_secret_count', 0)
    if operation == 'run_checks':
        log = result.get('log') or data.get('log_excerpt') or ''
        summary['log_tail'] = mask_secrets(str(log))[-12000:]
        summary['log_truncated'] = bool(
            result.get('log_truncated') or data.get('log_truncated'))
    return summary


def _instruction_entries(result):
    """SSH／エージェント両形式の指示ファイル取得結果を正規化する。

    本文は矛盾検出にだけ使い、呼び出し側へは返さない。
    """
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    raw = data.get('files')
    if raw is None:
        raw = data.get('instructions') or []
    entries = []
    for item in raw:
        if not isinstance(item, dict) or not item.get('path'):
            continue
        entries.append({'path': str(item['path']),
                        'sha256': item.get('sha256'),
                        'truncated': bool(item.get('truncated')),
                        'text': item.get('content') or ''})
    missing = data.get('missing')
    if missing is None:
        missing = not entries
    return entries, bool(missing)


async def run_remote_verification(service, job_id, spec, scope, candidate,
                                  manifest, local_instructions, emit):
    """固定操作列を実行し、ジョブ結果へ束縛する要約dictを返す。

    service は RemoteService（または同等インターフェースの差し替え）で、
    validate_remote_job(spec) と
    execute_remote_job_operation(spec, operation_id, operation, payload,
    timeout_seconds) を持つこと。emit(kind, **fields) はイベント記録。
    キャンセル時は要約をイベントへ残してから CancelledError を再送する。
    """
    started = time.monotonic()
    deadline = started + spec['timeout_seconds']
    remote_job_id = 'las-' + job_id
    result = {
        'status': 'not_executed',
        'method': spec['method'], 'target': spec['target'],
        'workspace': spec.get('workspace'), 'profile': spec['profile'],
        'base_sha': spec['base_sha'], 'remote_job_id': remote_job_id,
        'sequence': list(REMOTE_SEQUENCE), 'steps': [],
        'worktree_kept': None, 'worktree_keep_reason': None,
        'instructions': None, 'changed_files': [], 'diff_sha256': None,
    }
    emit('remote_verification_started', method=spec['method'],
         target=spec['target'], profile=spec['profile'],
         base_sha=spec['base_sha'], remote_job_id=remote_job_id)

    def remaining():
        return max(0.0, deadline - time.monotonic())

    def finish(status, reason=None):
        # 未到達の段階は未実施として明示し、成功と混同させない。
        done = {s['operation'] for s in result['steps']}
        for operation in REMOTE_SEQUENCE:
            if operation not in done:
                result['steps'].append({
                    'operation': operation,
                    'operation_id': f'las:{job_id}:{operation}',
                    'status': 'not_executed', 'error_kind': None,
                    'error_message': reason or 'not reached',
                    'exit_code': None, 'target_sha': None})
        result['status'] = status
        result['duration_seconds'] = round(time.monotonic() - started, 3)
        emit('remote_verification_finished', status=status,
             method=spec['method'], target=spec['target'],
             base_sha=spec['base_sha'], remote_job_id=remote_job_id,
             worktree_kept=result['worktree_kept'],
             steps=[{'operation': s['operation'], 'status': s['status']}
                    for s in result['steps']])
        return result

    # 実行開始時点でも設定を再確認する。投入後に無効化・登録解除
    # されていたら、候補があってもリモートへは送らない。
    try:
        service.validate_remote_job(spec)
    except Exception as e:
        result['steps'].append({
            'operation': 'validate', 'operation_id': f'las:{job_id}:validate',
            'status': 'refused', 'error_kind': 'refused',
            'error_message': mask_secrets(str(e))[:1000],
            'exit_code': None, 'target_sha': None})
        return finish('refused', 'remote configuration refused at run start')

    # 送信前検証: 範囲・秘密ファイル・候補内容・期待ハッシュ。
    # ここで落ちたら何も送信していないので not_executed／refused。
    if not 1 <= len(scope) <= MAX_FILES_PER_OP:
        result['steps'].append({
            'operation': 'validate', 'operation_id': f'las:{job_id}:validate',
            'status': 'refused', 'error_kind': 'refused',
            'error_message': f'remote verification supports '
                             f'1-{MAX_FILES_PER_OP} files, got {len(scope)}',
            'exit_code': None, 'target_sha': None})
        return finish('refused', 'file count outside remote limit')
    payload_files = []
    candidate_hashes = {}
    for name in scope:
        try:
            validate_relative_path(name)
        except RemoteOpError as e:
            result['steps'].append({
                'operation': 'validate',
                'operation_id': f'las:{job_id}:validate',
                'status': 'refused', 'error_kind': 'refused',
                'error_message': mask_secrets(str(e))[:1000],
                'exit_code': None, 'target_sha': None})
            return finish('refused', 'secret or unsafe path refused')
        if is_secret_path(name):
            result['steps'].append({
                'operation': 'validate',
                'operation_id': f'las:{job_id}:validate',
                'status': 'refused', 'error_kind': 'refused',
                'error_message': 'Refusing secret file: ' + name,
                'exit_code': None, 'target_sha': None})
            return finish('refused', 'secret file refused')
        raw = (candidate / name).read_bytes()
        try:
            content = raw.decode('utf-8')
        except UnicodeDecodeError:
            result['steps'].append({
                'operation': 'validate',
                'operation_id': f'las:{job_id}:validate',
                'status': 'refused', 'error_kind': 'refused',
                'error_message': 'Candidate file is not UTF-8 text: ' + name,
                'exit_code': None, 'target_sha': None})
            return finish('refused', 'non-text candidate refused')
        digest = hashlib.sha256(raw).hexdigest()
        candidate_hashes[name] = digest
        expected = manifest.get(name)
        payload_files.append({
            'path': name, 'content': content, 'sha256': digest,
            'expected_sha256': expected,
            'expect_absent': expected is None})
    result['candidate_hashes'] = candidate_hashes

    worktree_created = False
    current_operation = None

    async def execute(operation, payload):
        operation_id = f'las:{job_id}:{operation}'
        if remaining() <= 0:
            # 期限切れ後に新たな操作を送らない。未実施ではなく
            # タイムアウトとして明示する。
            summary = {'operation': operation,
                       'operation_id': operation_id, 'status': 'timeout',
                       'error_kind': 'timeout',
                       'error_message': 'remote timeout before ' + operation,
                       'exit_code': None, 'target_sha': None}
            result['steps'].append(summary)
            return {'status': 'timeout', 'data': {}}, summary
        emit('remote_operation_started', operation=operation,
             operation_id=operation_id)
        raw_result = await service.execute_remote_job_operation(
            spec, operation_id, operation, payload,
            timeout_seconds=remaining())
        if not isinstance(raw_result, dict):
            raw_result = {'status': 'failed', 'error_kind': 'protocol',
                          'error_message': 'malformed remote result',
                          'data': {}}
        summary = _step_summary(operation, operation_id, raw_result)
        result['steps'].append(summary)
        emit('remote_operation_finished', operation=operation,
             operation_id=operation_id, status=summary['status'],
             error_kind=summary['error_kind'])
        return raw_result, summary

    def base_payload(**extra):
        payload = {'job_id': remote_job_id, 'base_sha': spec['base_sha'],
                   'workspace': spec.get('workspace')}
        payload.update(extra)
        return payload

    try:
        # probe / repo_state: 到達性と基準SHA・clean確認が前提。
        for operation in ('probe', 'repo_state'):
            current_operation = operation
            if remaining() <= 0:
                return finish('timeout', 'remote timeout before ' + operation)
            _, summary = await execute(operation, base_payload())
            if summary['status'] != 'succeeded':
                return finish(_OVERALL.get(summary['status'], 'fail'),
                              operation + ' did not succeed')
            if operation == 'repo_state':
                head = summary.get('head_sha') or summary.get('target_sha')
                if head != spec['base_sha']:
                    summary['status'] = 'refused'
                    summary['error_kind'] = 'base_mismatch'
                    summary['error_message'] = (
                        f'target HEAD {head} does not match pinned '
                        f'base_sha {spec["base_sha"]}')
                    return finish('refused', 'base SHA mismatch')
                if summary.get('dirty'):
                    summary['status'] = 'refused'
                    summary['error_kind'] = 'refused'
                    summary['error_message'] = (
                        'target working tree is dirty; uncommitted '
                        'changes are preserved and remote verification '
                        'does not start')
                    return finish('refused', 'target working tree dirty')

        # read_instructions: 対象側の規約を取得し、ローカル収集分との
        # 一致と機械的矛盾の無さを適用前に確認する。
        current_operation = 'read_instructions'
        raw_result, summary = await execute(
            'read_instructions', base_payload(paths=list(scope)))
        if summary['status'] != 'succeeded':
            return finish(_OVERALL.get(summary['status'], 'fail'),
                          'read_instructions did not succeed')
        entries, missing = _instruction_entries(raw_result)
        conflicts = detect_instruction_conflicts(entries)
        local_files = {f['path']: f.get('sha256')
                       for f in (local_instructions or {}).get('files', [])
                       if 'sha256' in f}
        remote_files = {e['path']: e['sha256'] for e in entries}
        # 監督が判断した矛盾は、対象PCの指示書も同じ中身のときだけ通す（§84）。
        decided = set((local_instructions or {}).get('decided') or ())
        open_conflicts = [c for c in conflicts
                          if conflict_id(c, remote_files) not in decided]
        result['instructions'] = {
            'missing': missing,
            'files': [{'path': e['path'], 'sha256': e['sha256'],
                       'truncated': e['truncated']} for e in entries],
            'conflicts': conflicts,
            'matches_local': remote_files == local_files,
        }
        if any(e['truncated'] for e in entries):
            summary['status'] = 'refused'
            summary['error_message'] = (
                'remote instruction file truncated; full rules could '
                'not be verified')
            return finish('refused', 'remote instructions truncated')
        if open_conflicts:
            summary['status'] = 'refused'
            summary['error_message'] = (
                'instruction conflicts detected on target: '
                + format_conflicts(open_conflicts))
            return finish('refused', 'remote instruction conflicts')
        if remote_files != local_files:
            summary['status'] = 'refused'
            summary['error_kind'] = 'base_mismatch'
            summary['error_message'] = (
                'remote instruction files do not match the local '
                'workspace (path/hash); target identity not confirmed')
            return finish('refused', 'instruction files mismatch')

        # create_worktree / apply_files: 独立worktree内だけへ適用する。
        current_operation = 'create_worktree'
        _, summary = await execute('create_worktree', base_payload())
        if summary['status'] != 'succeeded':
            return finish(_OVERALL.get(summary['status'], 'fail'),
                          'create_worktree did not succeed')
        worktree_created = True
        result['worktree_kept'] = True
        result['worktree_keep_reason'] = 'kept until verification completes'

        current_operation = 'apply_files'
        _, apply_summary = await execute(
            'apply_files', base_payload(files=payload_files))
        apply_ok = apply_summary['status'] == 'succeeded'

        # run_checks: 適用できた場合だけ固定プロファイルを実行する。
        checks_summary = None
        if apply_ok:
            current_operation = 'run_checks'
            if remaining() <= 0:
                checks_summary = {
                    'operation': 'run_checks',
                    'operation_id': f'las:{job_id}:run_checks',
                    'status': 'timeout', 'error_kind': 'timeout',
                    'error_message': 'remote timeout before run_checks',
                    'exit_code': None, 'target_sha': None}
                result['steps'].append(checks_summary)
            else:
                _, checks_summary = await execute(
                    'run_checks', base_payload(profile=spec['profile']))

        # collect_diff: 検査が失敗・タイムアウトでも差分と結果を回収する。
        current_operation = 'collect_diff'
        collect_summary = None
        if remaining() > 0:
            _, collect_summary = await execute('collect_diff', base_payload())
            result['changed_files'] = collect_summary.get(
                'changed_files', [])
            result['diff_sha256'] = collect_summary.get('diff_sha256')
        else:
            collect_summary = {
                'operation': 'collect_diff',
                'operation_id': f'las:{job_id}:collect_diff',
                'status': 'timeout', 'error_kind': 'timeout',
                'error_message': 'remote timeout before collect_diff',
                'exit_code': None, 'target_sha': None}
            result['steps'].append(collect_summary)

        # 全体判定: 適用・検査・回収の全てが成功した場合だけ pass。
        if not apply_ok:
            overall = _OVERALL.get(apply_summary['status'], 'fail')
        elif checks_summary is None or checks_summary['status'] != 'succeeded':
            overall = _OVERALL.get(
                (checks_summary or {}).get('status'), 'not_executed')
        elif collect_summary['status'] != 'succeeded':
            overall = _OVERALL.get(collect_summary['status'], 'fail')
        else:
            overall = 'pass'

        # 後始末: 成功時は破棄、失敗時は調査のため保持する。
        if overall == 'pass' and not spec['keep_worktree']:
            current_operation = 'remove_worktree'
            _, remove_summary = await execute(
                'remove_worktree', base_payload())
            if remove_summary['status'] in ('succeeded', 'not_executed'):
                result['worktree_kept'] = False
                result['worktree_keep_reason'] = None
            else:
                # 破棄できなかったことを黙って合格にしない。
                result['worktree_kept'] = True
                result['worktree_keep_reason'] = 'remove_worktree failed'
                overall = _OVERALL.get(remove_summary['status'], 'fail')
        elif overall == 'pass':
            result['worktree_kept'] = True
            result['worktree_keep_reason'] = 'keep_worktree requested'
        else:
            result['worktree_kept'] = True
            result['worktree_keep_reason'] = (
                'kept for inspection after ' + overall)
        return finish(overall)
    except asyncio.CancelledError:
        # キャンセル時は検査停止を試み、worktreeは状態不明のため保持。
        if worktree_created and current_operation == 'run_checks':
            try:
                await asyncio.wait_for(
                    asyncio.shield(service.execute_remote_job_operation(
                        spec, f'las:{job_id}:cancel_checks', 'cancel_checks',
                        base_payload(), timeout_seconds=60)),
                    timeout=70)
            except Exception:
                pass  # 停止確認できなくてもキャンセル自体は伝播する
        result['steps'].append({
            'operation': current_operation or 'unknown',
            'operation_id': f'las:{job_id}:{current_operation}',
            'status': 'cancelled', 'error_kind': 'cancelled',
            'error_message': 'job cancelled during remote verification',
            'exit_code': None, 'target_sha': None})
        result['worktree_kept'] = True if worktree_created else None
        result['worktree_keep_reason'] = (
            'kept after cancellation; state may be unknown'
            if worktree_created else None)
        finish('cancelled', 'job cancelled')
        raise
    except Exception as e:
        # 想定外例外も未実施／失敗として明示し、合格にしない。
        result['steps'].append({
            'operation': current_operation or 'unknown',
            'operation_id': f'las:{job_id}:{current_operation}',
            'status': 'failed', 'error_kind': 'remote_error',
            'error_message': mask_secrets(
                f'{type(e).__name__}: {e}')[:1000],
            'exit_code': None, 'target_sha': None})
        if worktree_created:
            result['worktree_kept'] = True
            result['worktree_keep_reason'] = 'kept after unexpected error'
        return finish('fail', 'unexpected remote verification error')
