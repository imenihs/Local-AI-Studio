# -*- coding: utf-8 -*-
"""チャットエージェント段階3の実行系（SSH固定操作・git実行系）。

admin・共有資格のみ。読み取り系 SSH 操作は即時、実行系・破壊的操作は
実行前確認を通し、背景スレッドで進めて結果を照会できるようにする。
監査は既存監査ログへ残し、記録できない場合は実行しない fail-closed。
任意コマンド・force・送り先指定の引数は存在しない（分割前と同一）。
"""
import hashlib
import json
import threading
import time
import uuid

from .chat_agent_definitions import (SSH_OPERATIONS, SSH_PARAM_KEYS,
                                     SSH_READ_OPERATIONS)


class ExecutionMixin:
    """SSH固定操作・git実行系と背景実行管理。単体では使わず本体へ合成する。"""

    # --- 段階3: SSH固定操作・git実行系（admin のみ、承認必須） ---
    def _audit_record(self, event, operation, target=None, status=None,
                      detail=None, job_id=None):
        """監査ログへ1件残す。未束縛なら None、書けなければ例外。

        本文・資格情報は渡さない（detail は操作の要約だけ。AuditLog
        側でもマスク・上限が掛かる）。
        """
        if self.audit is None:
            return None
        return self.audit.record(event, operation, job_id=job_id,
                                 status=status, target=target,
                                 detail=detail)

    @staticmethod
    def _args_key(tool, args):
        # 確認提示と confirm 実行で引数が1つでも違えば別物として扱う。
        # confirm 自体は除く。ファイル本文もハッシュにだけ入り、
        # 保留記録・監査・要約へ本文は残らない。
        payload = {k: v for k, v in args.items() if k != 'confirm'}
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, ensure_ascii=False,
            default=str).encode('utf-8')).hexdigest()
        return (tool, digest)

    def _execution_confirmation(self, scope, level, tool, args, turn,
                                summary, keywords=()):
        """実行系の実行前確認。確認が要る場合は結果 dict、不要なら None。

        承認・却下と同じく turn 文脈必須（fail closed）で、同一ターン
        内の自己確認と同意の言葉が無い発言での confirm を拒否する。
        """
        if level != 'admin':
            raise ValueError('実行系ツールは admin のみ実行できます')
        key = self._args_key(tool, args)
        if args.get('confirm') is not True:
            try:
                self._audit_record(
                    'chat_confirmation_required', tool,
                    target=summary.get('target') or summary.get('workspace'),
                    status='confirmation_required',
                    detail=str(summary.get('operation') or tool)[:200],
                    job_id=summary.get('job_id'))
            except Exception:
                pass  # 提示自体は無害。実行開始時の監査で fail-closed
            return self._confirmation_required(
                scope, turn, key, summary,
                '対象・操作・影響の要約をユーザーへ提示し、明示的な同意を'
                '得た後の応答でのみ、同じ引数に confirm=true を付けて'
                '再実行すること。引数を変えた場合は確認からやり直すこと。')
        if not isinstance(turn, dict) or not turn.get('turn_id'):
            raise ValueError(
                '実行系にはチャット内での確認提示とユーザーの明示同意が'
                '必要です')
        self._require_confirmation(
            scope, turn, key,
            tuple(keywords) + self._AGREE_WORDS + ('承認', '実行して'))
        return None

    def _start_execution(self, kind, label, summary, fn, audit_target=None,
                         job_id=None):
        """確認済み実行系を背景スレッドで開始し execution_id を返す。

        run_checks / push 等はツールタイムアウト（既定30秒）を容易に
        超えるため、同期実行で結果を捨てる形にしない。開始の監査に
        書けなければ実行しない（fail-closed）。同時実行は2件まで。
        """
        with self._execution_lock:
            running = [r for r in self._executions.values()
                       if r['status'] == 'running']
            if len(running) >= 2:
                raise ValueError(
                    '実行系が混み合っています。完了後に再実行してください')
            finished = [k for k, r in self._executions.items()
                        if r['status'] != 'running']
            for key in finished[:-20]:
                self._executions.pop(key, None)
            execution_id = uuid.uuid4().hex
            record = {'execution_id': execution_id, 'kind': kind,
                      'label': label, 'status': 'running',
                      'summary': summary, 'started': time.time(),
                      'result': None, 'error': None}
            self._executions[execution_id] = record
        try:
            self._audit_record('chat_execution_started', kind,
                               target=audit_target, status='running',
                               detail=label[:200], job_id=job_id)
        except Exception as e:
            with self._execution_lock:
                self._executions.pop(execution_id, None)
            raise ValueError(
                '監査ログへ記録できないため実行しません: %s'
                % (str(e) or type(e).__name__)[:500]) from None
        thread = threading.Thread(
            target=self._execution_thread,
            args=(execution_id, fn, audit_target, job_id),
            daemon=True, name='chat-agent-execution')
        thread.start()
        return {'execution_id': execution_id, 'kind': kind,
                'label': label, 'status': 'running', 'summary': summary,
                'note': '実行を開始した。get_execution_result で結果・'
                        '失敗理由を確認できる。画面を開いている間は'
                        '完了通知も表示される。'}

    def _execution_thread(self, execution_id, fn, audit_target, job_id):
        try:
            result = fn()
            if isinstance(result, dict) and result.get('error'):
                status = 'error'
                error = str(result['error'])[:1000]
            elif isinstance(result, dict) and result.get('status') in (
                    'failed', 'refused', 'not_executed', 'timeout',
                    'cancelled', 'error'):
                # SSH固定操作の成否は status が正本。拒否・未実行を
                # 成功と混同しない形でそのまま残す。
                status = result['status']
                error = (result.get('error_message')
                         or result.get('error_kind'))
            else:
                status = 'succeeded'
                error = None
            result = self._trim_execution_result(result)
        except Exception as e:  # 失敗も結果として残し、成功扱いしない
            result = None
            status = 'error'
            error = (str(e) or type(e).__name__)[:1000]
        audit_error = None
        try:
            self._audit_record(
                'chat_execution_finished',
                (self._executions.get(execution_id) or {}).get('kind'),
                target=audit_target, status=status,
                detail=str(error)[:200] if error else None,
                job_id=job_id)
        except Exception as e:
            # 実行自体は終わっているため、監査失敗を結果に明示する。
            audit_error = (str(e) or type(e).__name__)[:500]
        with self._execution_lock:
            record = self._executions.get(execution_id)
            if record is not None:
                record['status'] = status
                record['result'] = result
                record['error'] = error
                record['finished'] = time.time()
                if audit_error:
                    record['audit_error'] = audit_error

    @staticmethod
    def _trim_execution_result(result):
        if not isinstance(result, dict):
            return result
        trimmed = dict(result)
        for key, value in list(trimmed.items()):
            if isinstance(value, str) and len(value) > 6000:
                trimmed[key] = value[-6000:]
                trimmed[key + '_truncated'] = True
        data = trimmed.get('data')
        if isinstance(data, dict):
            data = dict(data)
            for key, value in list(data.items()):
                if isinstance(value, str) and len(value) > 6000:
                    data[key] = value[-6000:]
                    data[key + '_truncated'] = True
            trimmed['data'] = data
        return trimmed

    def _execution_result(self, scope, level, args):
        if level != 'admin':
            raise ValueError('実行結果の確認は admin のみ実行できます')
        with self._execution_lock:
            record = self._executions.get(args['execution_id'])
            record = dict(record) if record else None
        if record is None:
            raise ValueError(
                'Unknown execution_id（再起動で記録が消えた可能性が'
                'あります。未実行・成功とは扱わないでください）')
        return record

    def _ssh_operation(self, scope, level, args, turn=None):
        if level != 'admin':
            raise ValueError('SSH固定操作は admin のみ実行できます')
        target = args.get('target')
        operation = args.get('operation')
        if not isinstance(target, str) or not target:
            raise ValueError('target must be a registered SSH target name')
        if operation not in SSH_OPERATIONS:
            raise ValueError(
                '固定操作以外は実行できません（任意コマンドは不可）: %r。'
                '使える操作: %s' % (operation, ', '.join(SSH_OPERATIONS)))
        params = args.get('params') or {}
        if not isinstance(params, dict):
            raise ValueError('params must be an object')
        allowed = {'list_files': {'directory', 'contains'}, 'read_files': {'paths'},
                   'read_instructions': {'paths'}, 'run_checks': {'profile'},
                   'read_file_page': {'path', 'offset_bytes', 'limit_bytes'},
                   'search_text': {'terms', 'directory', 'max_hits', 'cursor'}}.get(operation, set())
        if set(params) - allowed and not set(params) - SSH_PARAM_KEYS:
            raise ValueError(operation + ' params: ' + (', '.join(sorted(allowed)) or 'なし'))
        unknown = set(params) - SSH_PARAM_KEYS
        if unknown:
            raise ValueError(
                'params で使えないキーです（任意コマンド・保持日数指定は'
                '不可）: %s' % ', '.join(sorted(unknown)))
        paths = params.get('paths')
        if paths is not None and (not isinstance(paths, list)
                                  or not all(isinstance(p, str)
                                             for p in paths)):
            raise ValueError('params.paths must be a list of paths')
        for key in ('offset_bytes', 'limit_bytes', 'max_hits'):
            if params.get(key) is not None and type(params[key]) is not int:
                raise ValueError('params.%s must be an integer' % key)
        if params.get('terms') is not None and (
                not isinstance(params['terms'], list)
                or not all(isinstance(t, str) for t in params['terms'])):
            raise ValueError('params.terms must be a list of strings')
        for key in ('directory', 'profile', 'path', 'cursor'):
            if params.get(key) is not None and not isinstance(
                    params[key], str):
                raise ValueError('params.%s must be a string' % key)
        files = args.get('files')
        if files:
            if operation != 'apply_files':
                raise ValueError('files は apply_files のときだけ使えます')
            if not isinstance(files, list) or not all(
                    isinstance(f, dict) for f in files):
                raise ValueError('files must be a list of objects')
            for payload in files:
                extra = set(payload) - {'path', 'content',
                                        'expected_sha256', 'expect_absent'}
                if extra:
                    raise ValueError(
                        'files で使えないキーです: %s'
                        % ', '.join(sorted(extra)))
                if not isinstance(payload.get('path'), str):
                    raise ValueError('files[].path must be a string')
        job_id = args.get('job_id')
        base_sha = args.get('base_sha')
        for key, value in (('job_id', job_id), ('base_sha', base_sha)):
            if value is not None and not isinstance(value, str):
                raise ValueError('%s must be a string' % key)
        read_only = operation in SSH_READ_OPERATIONS
        summary = {'target': target, 'operation': operation,
                   'impact': 'read' if read_only else 'write/execute',
                   'job_id': job_id, 'base_sha': base_sha,
                   'params': {k: params[k] for k in sorted(params)},
                   'file_paths': [f['path'] for f in files or []]}
        run = getattr(self.remote, 'ssh_operation', None)
        if run is None:
            raise ValueError('SSH実行経路が接続されていません')
        if read_only:
            # 読み取り系は即時実行。成否・拒否理由は結果 status が正本で、
            # 監査は SSH executor 側の既存記録に残る。
            result = run(target, operation, params=params or None,
                         job_id=job_id, base_sha=base_sha, files=None)
            return {**result, 'target': target, 'impact': 'read'}
        pending = self._execution_confirmation(
            scope, level, 'ssh_operation', args, turn, summary,
            keywords=(operation,))
        if pending is not None:
            return pending
        return self._start_execution(
            'ssh:' + operation, '%s %s' % (target, operation), summary,
            lambda: run(target, operation, params=params or None,
                        job_id=job_id, base_sha=base_sha,
                        files=files or None),
            audit_target=target, job_id=job_id)

    def _ssh_plan(self, scope, level, args):
        if level != 'admin':
            raise ValueError('SSH計画の確認は admin のみ実行できます')
        target = args.get('target')
        job_id = args.get('job_id')
        files = args.get('files')
        if not isinstance(target, str) or not target:
            raise ValueError('target must be a registered SSH target name')
        if not isinstance(job_id, str) or not job_id:
            raise ValueError('job_id must be a string')
        if not isinstance(files, list) or not all(
                isinstance(f, str) for f in files):
            raise ValueError('files must be a list of paths')
        plan = getattr(self.remote, 'ssh_plan', None)
        if plan is None:
            raise ValueError('SSH実行経路が接続されていません')
        result = plan(target, job_id, files,
                      profile=args.get('profile'),
                      base_sha=args.get('base_sha'))
        return {**result, 'target': target,
                'note': 'dry-run 計画であり、何も実行していない。'}

    def _git_write(self, scope, level, name, args, turn=None):
        if level != 'admin':
            raise ValueError('git実行系は admin のみ実行できます')
        workspace = self._workspace(args)
        summary = {'workspace': workspace, 'operation': name}
        keywords = {'git_commit': ('コミット', 'commit'),
                    'git_fetch': ('fetch', 'フェッチ'),
                    'git_pull': ('pull', 'プル'),
                    'git_push': ('push', 'プッシュ')}[name]
        if name == 'git_commit':
            paths = args.get('paths')
            message = args.get('message')
            if not isinstance(paths, list) or not paths or not all(
                    isinstance(p, str) for p in paths):
                raise ValueError('paths must list changed files')
            if not isinstance(message, str) or not message.strip():
                raise ValueError('message must be a non-empty string')
            summary['paths'] = paths
            summary['message'] = message
        elif name == 'git_push':
            summary['impact'] = ('現在ブランチを設定済み upstream へ送る'
                                 '（force・送り先指定なし）')
        elif name == 'git_pull':
            summary['impact'] = ('fast-forward のみ、作業ツリーが'
                                 'クリーンなときだけ')
        else:
            summary['impact'] = '設定済みリモートから取得するだけ'
        pending = self._execution_confirmation(
            scope, level, name, args, turn, summary, keywords=keywords)
        if pending is not None:
            return pending
        git = self.git_for(workspace)
        # 既存 git_tools 経由のみ。force・remote・ref の引数は存在しない。
        if name == 'git_commit':
            fn = lambda: git.commit(args['paths'], args['message'])
        elif name == 'git_fetch':
            fn = git.fetch
        elif name == 'git_pull':
            fn = git.pull
        else:
            fn = lambda: git.push(confirm=True)
        return self._start_execution(name, '%s (%s)' % (name, workspace),
                                     summary, fn, audit_target=workspace)
