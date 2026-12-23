# -*- coding: utf-8 -*-
"""ジョブ本体へのリモート固定操作列組み込みの通しテスト。

実SSH／実エージェントは使わず、RemoteService の差し替え口
（validate_remote_job / execute_remote_job_operation）へ偽サービスを
注入して、成功・各段階失敗・キャンセル・再試行・設定無効・
auto_promote抑止を確認する。実サービスのSSH引数写像とエージェント
待ち合わせ・冪等・タイムアウトもここで確認する。
"""
import asyncio
import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from studio.jobs import Jobs
from studio.project_instructions import collect_instructions
from studio.jobs.remote_verify import (normalize_remote_spec,
                                      run_remote_verification)
from studio.remote_service import RemoteService
from studio.workflows import Workflows

BASE_SHA = 'a' * 40
INSTRUCTION = 'プロジェクト規約: 日本語コメント必須\n'


def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class FakeRemoteService:
    """固定操作列の差し替え。outcomes で段階ごとの状態を差し替える。"""

    def __init__(self, outcomes=None, head=BASE_SHA, dirty=False,
                 instructions=None, validate_error=None, delay_operation=None):
        self.outcomes = outcomes or {}
        self.head = head
        self.dirty = dirty
        self.instructions = instructions
        self.validate_error = validate_error
        self.delay_operation = delay_operation
        self.calls = []

    def validate_remote_job(self, spec):
        if self.validate_error:
            raise ValueError(self.validate_error)
        return spec

    async def execute_remote_job_operation(self, spec, operation_id,
                                           operation, payload,
                                           timeout_seconds=None):
        self.calls.append({'operation_id': operation_id,
                           'operation': operation, 'payload': payload})
        if operation == self.delay_operation:
            await asyncio.sleep(30)
        status = self.outcomes.get(operation, 'succeeded')
        data = {}
        if operation == 'repo_state':
            data = {'head_sha': self.head, 'dirty': self.dirty}
        elif operation == 'read_instructions':
            files = self.instructions
            if files is None:
                files = [{'path': 'CLAUDE.md', 'content': INSTRUCTION,
                          'sha256': sha(INSTRUCTION), 'truncated': False}]
            data = {'files': files, 'missing': not files}
        elif operation == 'collect_diff':
            data = {'changed_files': ['src/a.py'],
                    'diff_sha256': 'b' * 64, 'diff_truncated': False,
                    'excluded_secret_count': 0}
        elif operation == 'run_checks':
            data = {'profile': spec['profile']}
        return {'operation': operation, 'status': status,
                'exit_code': 0 if status == 'succeeded' else 1,
                'target_sha': self.head, 'file_hashes': {},
                'log': 'checks log', 'log_truncated': False,
                'error_kind': None if status == 'succeeded' else 'remote_error',
                'error_message': None if status == 'succeeded'
                else operation + ' ' + status,
                'data': data}


class RemoteJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'studio'
        self.base.mkdir()
        self.project = root / 'project'
        (self.project / 'src').mkdir(parents=True)
        # 偽リモートのSHAと実ファイルのバイト列をOSに依存させない。
        (self.project / 'CLAUDE.md').write_bytes(INSTRUCTION.encode('utf-8'))
        (self.project / 'src' / 'a.py').write_bytes(b'value = 1\n')
        self.config = {'models': {}, 'development': {
            'enabled': True, 'allow_deterministic_patch': True,
            'allow_auto_promote': True,
            'workspaces': {'self': str(self.base),
                           'project': str(self.project)}}}
        self.prompts = []

        async def ask(role, prompt):
            self.prompts.append((role, prompt))
            return 'plan'

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn

        self.db = db
        self.ask = ask
        self.fake = FakeRemoteService()
        self.jobs = Jobs(db, self.base, self.config, ask,
                         remote_service=self.fake)

    def request(self, **extra):
        req = {'goal': 'valueを2に', 'files': ['src/a.py'],
               'workspace': 'project', 'mode': 'deterministic_patch',
               'local_review': False, 'verification_level': 'none',
               'patches': {'src/a.py': {'edits': [
                   {'old': 'value = 1', 'new': 'value = 2'}]}},
               'remote': {'method': 'ssh', 'target': 'target-pc',
                          'profile': 'default', 'base_sha': BASE_SHA}}
        req.update(extra)
        return req

    def run_job(self, request=None, jobs=None):
        jobs = jobs or self.jobs

        async def scenario():
            job = jobs.submit(request or self.request())
            for _ in range(1000):
                row = jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('job timed out')

        return asyncio.run(scenario())

    def test_success_sequence_bound_to_job(self):
        row = self.run_job()
        self.assertEqual(row['status'], 'needs_review', row)
        remote = row['result']['remote_verification']
        self.assertEqual(remote['status'], 'pass')
        self.assertFalse(remote['worktree_kept'])
        self.assertEqual(
            [c['operation'] for c in self.fake.calls],
            ['probe', 'repo_state', 'read_instructions', 'create_worktree',
             'apply_files', 'run_checks', 'collect_diff', 'remove_worktree'])
        # operation_id / worktree はジョブIDに束縛される。
        for call in self.fake.calls:
            self.assertEqual(
                call['operation_id'],
                f"las:{row['id']}:{call['operation']}")
            self.assertEqual(call['payload']['job_id'], 'las-' + row['id'])
            self.assertEqual(call['payload']['base_sha'], BASE_SHA)
        apply_call = next(c for c in self.fake.calls
                          if c['operation'] == 'apply_files')
        payload = apply_call['payload']['files'][0]
        self.assertEqual(payload['content'], 'value = 2\n')
        self.assertEqual(payload['expected_sha256'], sha('value = 1\n'))
        self.assertFalse(payload['expect_absent'])
        # 指示本文は結果へ残らない。
        self.assertNotIn('日本語コメント必須',
                         str(remote['instructions']))
        self.assertTrue(remote['instructions']['matches_local'])
        # 実ソースは無傷で、正式反映もされていない。
        self.assertEqual((self.project / 'src' / 'a.py').read_text(),
                         'value = 1\n')
        events = self.jobs.events(row['id'])['events']
        kinds = [e['kind'] for e in events]
        self.assertIn('remote_verification_started', kinds)
        self.assertIn('remote_verification_finished', kinds)

    def test_new_file_expect_absent_and_keep_worktree(self):
        req = self.request(
            files=[], new_files=['src/b.py'],
            patches={'src/b.py': {'content': 'value = 3\n'}},
            remote={'method': 'agent', 'target': 'agent-1',
                    'workspace': 'project', 'profile': 'default',
                    'base_sha': BASE_SHA, 'keep_worktree': True})
        row = self.run_job(req)
        self.assertEqual(row['status'], 'needs_review', row)
        remote = row['result']['remote_verification']
        self.assertTrue(remote['worktree_kept'])
        self.assertNotIn('remove_worktree',
                         [c['operation'] for c in self.fake.calls])
        apply_call = next(c for c in self.fake.calls
                          if c['operation'] == 'apply_files')
        payload = apply_call['payload']['files'][0]
        self.assertTrue(payload['expect_absent'])
        self.assertIsNone(payload['expected_sha256'])

    def test_each_stage_failure_is_not_a_pass(self):
        cases = [
            ({'probe': 'failed'}, {}, 'fail'),
            ({}, {'head': 'c' * 40}, 'refused'),
            ({}, {'dirty': True}, 'refused'),
            ({'create_worktree': 'refused'}, {}, 'refused'),
            ({'apply_files': 'failed'}, {}, 'fail'),
            ({'run_checks': 'failed'}, {}, 'fail'),
            ({'run_checks': 'timeout'}, {}, 'timeout'),
            ({'run_checks': 'not_executed'}, {}, 'not_executed'),
            ({'run_checks': 'refused'}, {}, 'refused'),
            ({'collect_diff': 'failed'}, {}, 'fail'),
            ({'remove_worktree': 'failed'}, {}, 'fail'),
        ]
        for outcomes, kwargs, expected in cases:
            with self.subTest(outcomes=outcomes, kwargs=kwargs):
                self.fake = FakeRemoteService(outcomes=outcomes, **kwargs)
                jobs = Jobs(self.db, self.base, self.config, self.ask,
                            remote_service=self.fake)
                row = self.run_job(jobs=jobs)
                self.assertEqual(row['status'], 'failed', row)
                remote = row['result']['remote_verification']
                self.assertEqual(remote['status'], expected, remote)
                self.assertIn('Remote verification', row['error'])
                # 未到達段階は未実施として明示される。
                if outcomes.get('probe'):
                    steps = {s['operation']: s['status']
                             for s in remote['steps']}
                    self.assertEqual(steps['run_checks'], 'not_executed')
                # worktree作成後の失敗では調査のため保持される。
                if outcomes.get('run_checks'):
                    self.assertTrue(remote['worktree_kept'])

    def test_remote_instruction_problems_stop_before_apply(self):
        conflict = [
            {'path': 'CLAUDE.md', 'content': 'タブ文字を使うこと\n',
             'sha256': sha('タブ文字を使うこと\n'), 'truncated': False},
            {'path': 'src/AGENTS.md', 'content': 'タブ文字は禁止\n',
             'sha256': sha('タブ文字は禁止\n'), 'truncated': False}]
        mismatch = [{'path': 'CLAUDE.md', 'content': '別の規約\n',
                     'sha256': sha('別の規約\n'), 'truncated': False}]
        truncated = [{'path': 'CLAUDE.md', 'content': INSTRUCTION,
                      'sha256': sha(INSTRUCTION), 'truncated': True}]
        for instructions in (conflict, mismatch, truncated, []):
            with self.subTest(instructions=instructions):
                self.fake = FakeRemoteService(instructions=instructions)
                jobs = Jobs(self.db, self.base, self.config, self.ask,
                            remote_service=self.fake)
                row = self.run_job(jobs=jobs)
                self.assertEqual(row['status'], 'failed', row)
                self.assertEqual(
                    row['result']['remote_verification']['status'],
                    'refused')
                self.assertNotIn('apply_files',
                                 [c['operation'] for c in self.fake.calls])

    def test_decided_conflict_passes_only_for_the_same_rules(self):
        # 監督が判断した矛盾（§84）は、対象PCの指示書も同じ中身なら通す。
        def entry(path, text):
            return {'path': path, 'content': text, 'sha256': sha(text),
                    'truncated': False}
        rules = [entry('CLAUDE.md', 'タブ文字を使うこと\n'),
                 entry('src/AGENTS.md', 'タブ文字は禁止\n')]
        for rule in rules:
            (self.project / rule['path']).write_bytes(
                rule['content'].encode('utf-8'))
        ident = collect_instructions(
            self.project, ['src/a.py'])['unresolved'][0]['id']
        changed = [rules[0], entry('src/AGENTS.md', 'タブ文字は禁止\n追記\n')]
        for remote, status in ((rules, 'pass'), (changed, 'refused')):
            with self.subTest(status=status):
                self.fake = FakeRemoteService(instructions=remote)
                jobs = Jobs(self.db, self.base, self.config, self.ask,
                            remote_service=self.fake)
                row = self.run_job(self.request(instruction_decisions=[
                    {'id': ident, 'decision': 'src/AGENTS.md に従う'}]),
                    jobs=jobs)
                self.assertEqual(
                    row['result']['remote_verification']['status'], status,
                    row)

    def test_local_failure_skips_remote_as_not_executed(self):
        req = self.request(patches={'src/a.py': {'edits': [
            {'old': 'value = 1', 'new': 'value = 1'}]}})
        row = self.run_job(req)
        self.assertEqual(row['status'], 'failed', row)
        remote = row['result']['remote_verification']
        self.assertEqual(remote['status'], 'not_executed')
        self.assertEqual(self.fake.calls, [])

    def test_cancel_during_checks(self):
        self.fake = FakeRemoteService(delay_operation='run_checks')
        jobs = Jobs(self.db, self.base, self.config, self.ask,
                    remote_service=self.fake)

        async def scenario():
            job = jobs.submit(self.request())
            for _ in range(1000):
                if any(c['operation'] == 'run_checks'
                       for c in self.fake.calls):
                    break
                await asyncio.sleep(0.01)
            jobs.cancel(job['id'])
            for _ in range(1000):
                row = jobs.get(job['id'])
                if row['status'] == 'cancelled' and not jobs.active:
                    return row
                await asyncio.sleep(0.01)
            self.fail('job did not cancel')

        row = asyncio.run(scenario())
        self.assertEqual(row['status'], 'cancelled')
        operations = [c['operation'] for c in self.fake.calls]
        self.assertIn('cancel_checks', operations)
        events = jobs.events(row['id'])['events']
        finished = [e for e in events
                    if e['kind'] == 'remote_verification_finished']
        self.assertEqual(finished[-1]['payload']['status'], 'cancelled')

    def test_retry_uses_new_job_binding(self):
        self.fake = FakeRemoteService(outcomes={'run_checks': 'failed'})
        jobs = Jobs(self.db, self.base, self.config, self.ask,
                    remote_service=self.fake)
        first = self.run_job(jobs=jobs)
        self.assertEqual(first['status'], 'failed')
        self.fake.outcomes = {}

        async def scenario():
            job = jobs.retry(first['id'])
            for _ in range(1000):
                row = jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('retry timed out')

        second = asyncio.run(scenario())
        self.assertEqual(second['status'], 'needs_review', second)
        self.assertNotEqual(first['id'], second['id'])
        remote_ids = {c['payload']['job_id'] for c in self.fake.calls}
        self.assertEqual(remote_ids,
                         {'las-' + first['id'], 'las-' + second['id']})

    def test_submit_rejections(self):
        # auto_promote との併用は抑止する（黙って正式反映しない）。
        with self.assertRaisesRegex(ValueError, 'auto_promote'):
            self.jobs.submit(self.request(auto_promote=True))
        # 任意コマンド・任意操作列は表現できない。
        with self.assertRaisesRegex(ValueError, 'Unknown remote field'):
            self.jobs.submit(self.request(remote={
                'method': 'ssh', 'target': 't', 'profile': 'default',
                'base_sha': BASE_SHA, 'command': 'rm -rf /'}))
        # GitHub方式は理由付きで拒否する。
        with self.assertRaisesRegex(ValueError, 'github_verify_sha'):
            self.jobs.submit(self.request(remote={
                'method': 'github', 'target': 'g', 'profile': 'default',
                'base_sha': BASE_SHA}))
        # 基準SHA未固定は拒否する。
        with self.assertRaisesRegex(ValueError, 'base_sha'):
            self.jobs.submit(self.request(remote={
                'method': 'ssh', 'target': 't', 'profile': 'default',
                'base_sha': 'main'}))
        # 設定無効・未登録は投入時点で明示エラー。
        self.fake.validate_error = 'SSH方式は無効です'
        with self.assertRaisesRegex(ValueError, '無効'):
            self.jobs.submit(self.request())

    def test_workflow_stage_remote_and_fallback_guard(self):
        self.config['development']['allow_supervisor_patch'] = True
        workflows = Workflows(self.jobs)
        stage = {'goal': 'valueを2に', 'files': ['src/a.py'],
                 'workspace': 'project', 'mode': 'patch',
                 'plan': '置換', 'acceptance': 'value=2',
                 'local_review': False,
                 'patches': {'src/a.py': {'edits': [
                     {'old': 'value = 1', 'new': 'value = 2'}]}},
                 'remote': {'method': 'ssh', 'target': 'target-pc',
                            'profile': 'default', 'base_sha': BASE_SHA}}
        # fallbackでremoteは変更できない。
        with self.assertRaisesRegex(ValueError, 'Fallback'):
            workflows.submit({'title': 'x', 'steps': [
                {**stage, 'fallback': {'remote': None}}]})

        async def scenario():
            submitted = workflows.submit({'title': 'remote stage',
                                          'steps': [stage]})
            for _ in range(1000):
                row = workflows.get(submitted['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('workflow timed out')

        row = asyncio.run(scenario())
        self.assertEqual(row['status'], 'completed', row)
        self.assertIn('run_checks',
                      [c['operation'] for c in self.fake.calls])

    def test_secret_path_refused_before_send(self):
        async def scenario():
            return await run_remote_verification(
                self.fake, 'job1',
                normalize_remote_spec({
                    'method': 'ssh', 'target': 't', 'profile': 'default',
                    'base_sha': BASE_SHA}),
                ['.env'], self.project, {'.env': None},
                {'files': []}, lambda kind, **kw: None)

        result = asyncio.run(scenario())
        self.assertEqual(result['status'], 'refused')
        self.assertEqual(self.fake.calls, [])


class RealRemoteServiceValidationTest(unittest.TestCase):
    def test_disabled_and_unknown_and_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = {'method': 'ssh', 'target': 'pc', 'profile': 'default',
                    'base_sha': BASE_SHA}
            svc = RemoteService(tmp, {'development': {'remote': {}}})
            with self.assertRaisesRegex(ValueError, '無効'):
                svc.validate_remote_job(spec)
            svc = RemoteService(tmp, {'development': {'remote': {
                'allow_ssh': True, 'ssh_targets': {}}}})
            with self.assertRaisesRegex(ValueError, '未登録'):
                svc.validate_remote_job(spec)
            target = {'host': '192.168.1.20', 'user': 'dev',
                      'key_path': '/tmp/key', 'remote_root': '/srv/project',
                      'allowed': True,
                      'test_profiles': {'unit': {
                          'commands': [['python3', '-m', 'unittest']],
                          'timeout_seconds': 60}}}
            svc = RemoteService(tmp, {'development': {'remote': {
                'allow_ssh': True, 'ssh_targets': {'pc': target}}}})
            with self.assertRaisesRegex(ValueError, '未登録'):
                svc.validate_remote_job(spec)  # default プロファイル無し
            ok = svc.validate_remote_job({**spec, 'profile': 'unit'})
            self.assertEqual(ok['profile_validation'], 'server_config')
            target['allowed'] = False
            svc = RemoteService(tmp, {'development': {'remote': {
                'allow_ssh': True, 'ssh_targets': {'pc': target}}}})
            with self.assertRaisesRegex(ValueError, 'allowed=false'):
                svc.validate_remote_job({**spec, 'profile': 'unit'})

    def test_agent_unknown_and_transport_idempotency_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            config = {'development': {'remote': {'agent': {
                'enabled': True, 'db_path': str(Path(tmp) / 'agent.sqlite3'),
                'lease_seconds': 30}}}}
            svc = RemoteService(tmp, config)
            spec = {'method': 'agent', 'target': 'agent-none',
                    'profile': 'default', 'base_sha': BASE_SHA}
            with self.assertRaisesRegex(ValueError, '未登録'):
                svc.validate_remote_job(spec)
            registered = svc.agent_register('target-pc')
            # Windowsでも一時ディレクトリ削除前にDB接続を確実に解放する。
            stack.callback(svc.agent_server().close)
            spec['target'] = registered['agent_id']
            self.assertEqual(svc.validate_remote_job(spec)
                             ['profile_validation'], 'client_side')

            async def scenario():
                task = asyncio.create_task(
                    svc.execute_remote_job_operation(
                        spec, 'las:job1:probe', 'probe',
                        {'job_id': 'las-job1', 'base_sha': BASE_SHA},
                        timeout_seconds=10))
                # クライアント役: pollして結果を返す。
                for _ in range(500):
                    job = svc.agent_server().next_job(
                        spec['target'], wait_seconds=0)
                    if job:
                        break
                    await asyncio.sleep(0.01)
                svc.agent_server().report_result(
                    spec['target'], job['job_id'],
                    {'operation': 'probe', 'ok': True,
                     'data': {'os': 'Linux'}, 'error': None},
                    lease_id=job['lease_id'])
                result = await task
                self.assertEqual(result['status'], 'succeeded')
                # 同一operation_id・同一内容は既存結果を返し再実行しない。
                again = await svc.execute_remote_job_operation(
                    spec, 'las:job1:probe', 'probe',
                    {'job_id': 'las-job1', 'base_sha': BASE_SHA},
                    timeout_seconds=10)
                self.assertEqual(again['status'], 'succeeded')
                self.assertEqual(len(svc.agent_jobs(spec['target'])), 1)
                # 応答が無い操作は timeout として明示する。
                timed = await svc.execute_remote_job_operation(
                    spec, 'las:job1:repo_state', 'repo_state',
                    {'job_id': 'las-job1', 'base_sha': BASE_SHA},
                    timeout_seconds=0.2)
                self.assertEqual(timed['status'], 'timeout')

            asyncio.run(scenario())

    def test_ssh_operation_translation(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = {'host': '192.168.1.20', 'user': 'dev',
                      'key_path': '/tmp/key', 'remote_root': '/srv/project',
                      'allowed': True,
                      'test_profiles': {'default': {
                          'commands': [['python3', '-m', 'unittest']],
                          'timeout_seconds': 60}}}
            svc = RemoteService(tmp, {'development': {'remote': {
                'allow_ssh': True, 'ssh_targets': {'pc': target}}}})
            seen = []

            class FakeExecutor:
                def execute(self, request):
                    seen.append(request)
                    from studio.remote_ops import OpResult
                    return OpResult(operation=request.operation,
                                    status='succeeded', exit_code=0,
                                    target_sha=BASE_SHA)

                def cancel(self):
                    return True

            svc._ssh['pc'] = FakeExecutor()
            spec = {'method': 'ssh', 'target': 'pc', 'profile': 'default',
                    'base_sha': BASE_SHA}
            result = asyncio.run(svc.execute_remote_job_operation(
                spec, 'las:job1:apply_files', 'apply_files',
                {'job_id': 'las-job1', 'base_sha': BASE_SHA, 'files': [
                    {'path': 'src/a.py', 'content': 'value = 2\n',
                     'sha256': sha('value = 2\n'),
                     'expected_sha256': sha('value = 1\n'),
                     'expect_absent': False}]},
                timeout_seconds=60))
            self.assertEqual(result['status'], 'succeeded')
            request = seen[0]
            self.assertEqual(request.job_id, 'las-job1')
            self.assertEqual(request.files[0].expected_sha256,
                             sha('value = 1\n'))


if __name__ == '__main__':
    unittest.main()
