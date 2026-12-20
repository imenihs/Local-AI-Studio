# -*- coding: utf-8 -*-
"""チャットエージェントの候補テスト実行。

固定テストプロファイル／関係回帰のみを候補スナップショットへ再実行し、
背景スレッドの状態と結果要約を返す mixin。任意コマンドは受け付けない。
ホスト実行の二重オプトイン・資源上限は test_runner 側の既存判定。
"""
import asyncio
import re
import threading
import time
import uuid
from pathlib import Path


class CandidateTestsMixin:
    """候補テストの開始・実行・結果照会。単体では使わず本体へ合成する。"""

    # --- テスト実行（固定プロファイル／関係回帰のみ） ---
    def _run_tests(self, scope, level, args, turn=None):
        self._require_own_job(scope, level, args['id'])
        row = self.jobs.get(args['id'])
        if row.get('status') not in ('needs_review', 'failed'):
            raise ValueError(
                'テスト実行は完了した候補（needs_review / failed）だけに'
                '対して行えます。現在の状態: %s' % row.get('status'))
        workspace = (row.get('request') or {}).get('workspace', 'self')
        self._require_workspace(scope, level, workspace)
        self._require_job_resource('exec.test', args['id'])
        profile = args.get('test_profile')
        if profile is not None and (
                not isinstance(profile, str)
                or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,64}', profile)):
            raise ValueError('Invalid test_profile name')
        summary = {'id': args['id'], 'workspace': workspace,
                   'test_profile': profile,
                   'scope': '固定テストプロファイル' if profile
                   else '関係回帰（変更ファイルに関係するテストのみ）'}
        pending = self._operator_confirmation(
            scope, level, args, turn,
            self._confirmation_key(
                'run_candidate_tests',
                {'id': args['id'], 'test_profile': profile}), summary)
        if pending is not None:
            return pending
        with self._test_lock:
            running = [r for r in self._test_runs.values()
                       if r['status'] == 'running']
            if len(running) >= 2:
                raise ValueError(
                    'テスト実行が混み合っています。完了後に再実行してください')
            # 終了済み記録は直近20件だけ保持する。
            finished = [k for k, r in self._test_runs.items()
                        if r['status'] != 'running']
            for key in finished[:-20]:
                self._test_runs.pop(key, None)
            test_run_id = uuid.uuid4().hex
            record = {'test_run_id': test_run_id, 'job_id': args['id'],
                      'status': 'running', 'test_profile': profile,
                      'workspace': workspace,
                      'owner_id': scope.owner_id
                      if level == 'operator' else None,
                      'started': time.time(), 'result': None}
            self._test_runs[test_run_id] = record
        thread = threading.Thread(
            target=self._test_thread, args=(test_run_id, row, profile),
            daemon=True, name='chat-agent-tests')
        thread.start()
        return {'test_run_id': test_run_id, 'id': args['id'],
                'status': 'running', 'test_profile': profile,
                'note': 'テストを開始した。get_candidate_test_result で'
                        '結果を確認できる。画面を開いている間は完了通知'
                        'も表示される。'}

    def _test_thread(self, test_run_id, row, profile):
        try:
            if self.test_executor is not None:
                result = self.test_executor(row, profile)
            else:
                result = self._execute_tests(row, profile)
            status = (result or {}).get('status') or 'error'
        except Exception as e:  # 失敗も結果として残し、成功扱いしない
            result = {'status': 'error',
                      'detail': (str(e) or type(e).__name__)[:1000]}
            status = 'error'
        with self._test_lock:
            record = self._test_runs.get(test_run_id)
            if record is not None:
                record['status'] = status
                record['result'] = result
                record['finished'] = time.time()
        self._record_event(row.get('id'), 'candidate_tests_finished',
                           test_run_id=test_run_id, status=status)

    def _execute_tests(self, row, profile_name):
        """候補スナップショットへ固定プロファイル／関係回帰を再実行する。

        runner の検証選択を再現する: プロファイル指定（または既定
        プロファイル）があればそれだけ、self/project は関係回帰、
        それ以外は未実行（skipped）を明示する。任意コマンド・
        full 回帰はチャットからは選べない。
        """
        from .test_runner import (resolve_test_profile, run_regressions,
                                  run_test_profile)
        job_id = row['id']
        request = row.get('request') or {}
        workspace = request.get('workspace', 'self')
        candidate = Path(self.jobs.base) / '.localai-work' / job_id \
            / 'candidate'
        if not candidate.is_dir():
            raise ValueError('候補スナップショットが残っていません: '
                             + str(job_id))
        profile = resolve_test_profile(self.config, workspace, profile_name)
        if profile:
            result = asyncio.run(
                run_test_profile(candidate, self.config, profile, None))
            result.setdefault('test_scope', 'profile')
            return self._trim_test_result(result)
        root = self.jobs.workspace_root(workspace)
        base = Path(self.jobs.base).resolve()
        if root.resolve() == base:
            test_candidate = candidate
        elif root.resolve() == base.parent:
            test_candidate = candidate / base.name
        else:
            return {'status': 'skipped', 'test_scope': 'skipped',
                    'detail': '固定テストプロファイルが未設定の'
                              'ワークスペースのためテスト未実行'
                              '（合格ではない）: ' + workspace}
        result = row.get('result') or {}
        scope_files = result.get('files') or request.get('files') or []
        timeout = self.config.get('development', {}).get(
            'test_timeout_seconds', 180)
        result = asyncio.run(run_regressions(
            test_candidate, self.config, timeout,
            changed_files=scope_files, verification_level='related'))
        return self._trim_test_result(result)

    @staticmethod
    def _trim_test_result(result):
        result = dict(result or {})
        log = result.get('log_tail')
        if isinstance(log, str) and len(log) > 4000:
            result['log_tail'] = log[-4000:]
            result['log_truncated'] = True
        commands = result.get('commands')
        if isinstance(commands, list):
            for command in commands:
                if isinstance(command, dict) \
                        and isinstance(command.get('log_tail'), str) \
                        and len(command['log_tail']) > 2000:
                    command['log_tail'] = command['log_tail'][-2000:]
        return result

    def _test_result(self, scope, level, args):
        with self._test_lock:
            record = self._test_runs.get(args['test_run_id'])
            record = dict(record) if record else None
        if record is None:
            raise ValueError(
                'Unknown test_run_id（再起動で記録が消えた可能性が'
                'あります。未実行・合格とは扱わないでください）')
        if level == 'operator' and record.get('owner_id') != scope.owner_id:
            raise ValueError('Unknown test_run_id')
        self._require_job_resource('task.read', record['job_id'])
        return {'test_run_id': record['test_run_id'],
                'id': record['job_id'], 'status': record['status'],
                'test_profile': record.get('test_profile'),
                'result': record.get('result')}
