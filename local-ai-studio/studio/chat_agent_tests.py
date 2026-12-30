# -*- coding: utf-8 -*-
"""チャットエージェントの候補テスト実行。

固定テストプロファイル・関係回帰・AIが名前で選んだテスト（§101）を候補
スナップショットへ実行し、背景スレッドの状態と結果要約を返す mixin。
任意コマンドは受け付けない。
ホスト実行の二重オプトイン・資源上限は test_runner 側の既存判定。
"""
import asyncio
import re
import threading
import time
import uuid
from pathlib import Path

from . import candidate_check
from .copy_cleanup import REMOVED_MESSAGE, copy_removed
from .test_evidence import chosen_names, record


class CandidateTestsMixin:
    """候補テストの開始・実行・結果照会。単体では使わず本体へ合成する。"""

    # --- テスト実行（固定プロファイル・関係回帰・名前で選んだテスト） ---
    def _run_tests(self, scope, level, args, turn=None):
        self._require_own_job(scope, level, args['id'])
        row, profile, tests, workspace = self._test_request(args)
        self._require_workspace(scope, level, workspace)
        self._require_job_resource('exec.test', args['id'])
        summary = {'id': args['id'], 'workspace': workspace,
                   'test_profile': profile,
                   'scope': '選んだテスト: ' + ', '.join(tests) if tests
                   else '固定テストプロファイル' if profile
                   else '関係回帰（変更ファイルに関係するテストのみ）'}
        pending = self._operator_confirmation(
            scope, level, args, turn, 'run_candidate_tests', summary)
        if pending is not None:
            return pending
        return self.start_tests(row, profile, tests, workspace,
                                scope.owner_id if level == 'operator'
                                else None)

    def _test_request(self, args):
        """何を動かすかを確かめる。承認を頼む前に、誤りを返すため。"""
        row = self.jobs.get(args['id'])
        if row.get('status') not in ('needs_review', 'failed'):
            raise ValueError(
                'テスト実行は完了した候補（needs_review / failed）だけに'
                '対して行えます。現在の状態: %s' % row.get('status'))
        if copy_removed(self.jobs.base, row['id']):
            raise ValueError(REMOVED_MESSAGE)
        workspace = (row.get('request') or {}).get('workspace', 'self')
        profile = args.get('test_profile')
        if profile is not None and (
                not isinstance(profile, str)
                or not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,64}', profile)):
            raise ValueError('Invalid test_profile name')
        tests = args.get('tests')
        if tests is not None:
            if profile is not None:
                raise ValueError('tests と test_profile は、どちらか一方だけを'
                                 '指定してください')
            folder = self._own_suite(row['id'], workspace)
            if folder is None:
                raise ValueError(
                    'この対象では、テストを名前で選べません。'
                    'test_profile（登録済みの固定プロファイル）を指定するか、'
                    'run_isolated_command に candidate_id を付けて確かめて'
                    'ください')
            tests = chosen_names(folder, tests)
        return row, profile, tests, workspace

    def _own_suite(self, job_id, workspace):
        """Studio 自身の unittest があるフォルダ。別の対象なら None。"""
        candidate = Path(self.jobs.base) / '.localai-work' / job_id \
            / 'candidate'
        if not candidate.is_dir():
            raise ValueError('候補スナップショットが残っていません: '
                             + str(job_id))
        root = self.jobs.workspace_root(workspace).resolve()
        base = Path(self.jobs.base).resolve()
        return candidate if root == base \
            else candidate / base.name if root == base.parent else None

    def start_from_mcp(self, args, owner_id):
        """外のAIからの開始。許可は、入口の共通判定が確かめてある。"""
        row, profile, tests, workspace = self._test_request(args)
        return self.start_tests(row, profile, tests, workspace, owner_id)

    def result_for_mcp(self, args):
        with self._test_lock:
            run = dict(self._test_runs.get(args['test_run_id']) or {})
        if run.get('job_id') != args['id']:
            raise ValueError(
                'Unknown test_run_id（Studio の再起動で消えた可能性がある。'
                '終わった分は get_development_job の contract.test_runs に'
                '残る。未確認を合格とは扱わないこと）')
        return self.test_state(run)

    def start_tests(self, row, profile, tests, workspace, owner_id):
        """背景で動かし始める。許可と持ち主は、呼ぶ側が確かめてある。"""
        with self._test_lock:
            # 確かめてから始めるまでの間に、写しが片づけられることがある。
            if copy_removed(self.jobs.base, row['id']):
                raise ValueError(REMOVED_MESSAGE)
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
            self._test_runs[test_run_id] = {
                'test_run_id': test_run_id, 'job_id': row['id'],
                'status': 'running', 'test_profile': profile,
                'tests': tests, 'workspace': workspace,
                'owner_id': owner_id, 'started': time.time(),
                'result': None}
        thread = threading.Thread(
            target=self._test_thread, args=(test_run_id, row, profile, tests),
            daemon=True, name='chat-agent-tests')
        thread.start()
        return {'test_run_id': test_run_id, 'id': row['id'],
                'status': 'running', 'test_profile': profile,
                **({'tests': tests} if tests else {}),
                'note': 'テストを開始した。get_candidate_test_result で'
                        '結果を確認できる。画面を開いている間は完了通知'
                        'も表示される。'}

    def claim_copy(self, job_id, begin):
        """テストが動いていなければ begin を行う。写しの片づけで使う。"""
        with self._test_lock:
            if any(r['job_id'] == job_id and r['status'] == 'running'
                   for r in self._test_runs.values()):
                return False
            begin()
            return True

    def _test_thread(self, test_run_id, row, profile, tests=None):
        started = time.time()
        try:
            if self.test_executor is not None:
                result = self.test_executor(row, profile)
            else:
                result = self._execute_tests(row, profile, tests)
            result = result or {}
            status = result.get('status') or 'error'
        except Exception as e:  # 失敗も結果として残し、成功扱いしない
            result = {'status': 'error',
                      'detail': (str(e) or type(e).__name__)[:1000]}
            status = 'error'
        # 記録してから、終わったと伝える。残せなかったことも結果で伝える。
        if not record(self.jobs, row.get('id'), test_run_id,
                      {**result, 'status': status},
                      (row.get('result') or {}).get('diff_hash'), tests,
                      profile, started):
            result = {**result, 'recorded': False}
        with self._test_lock:
            run = self._test_runs.get(test_run_id)
            if run is not None:
                run['status'] = status
                run['result'] = result
                run['finished'] = time.time()

    def _execute_tests(self, row, profile_name, tests=None):
        """候補スナップショットへ、頼まれたテストを実行する。

        名前で選んだテストがあれば、それだけを動かす（§101）。無ければ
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
        test_candidate = self._own_suite(job_id, workspace)
        candidate = Path(self.jobs.base) / '.localai-work' / job_id \
            / 'candidate'
        # 承認する差分と、動かす中身が同じであることを確かめる。
        changed = candidate_check.altered(row, candidate)
        if changed:
            raise ValueError(candidate_check.CHANGED + ', '.join(changed[:5]))
        profile = None if tests else resolve_test_profile(
            self.config, workspace, profile_name)
        if profile:
            result = asyncio.run(
                run_test_profile(candidate, self.config, profile, None))
            result.setdefault('test_scope', 'profile')
            return self._trim_test_result(result)
        if test_candidate is None:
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
            changed_files=scope_files, verification_level='related',
            tests=tests))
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
        return self.test_state(record)

    @staticmethod
    def test_state(record):
        return {'test_run_id': record['test_run_id'],
                'id': record['job_id'], 'status': record['status'],
                'test_profile': record.get('test_profile'),
                **({'tests': record['tests']} if record.get('tests')
                   else {}),
                'result': record.get('result')}
