"""DNSリバインディング検出とジョブ冪等再開の検証。

- SSH: ホスト名は接続前に解決し、許可範囲（LAN/VPN）外・解決結果の
  変化・解決失敗を拒否する。IP直接指定は従来通り解決しない。
- SSHジョブ: 同一job_idの create/apply 再実行は二重実行にならず、
  部分適用・作成中断から安全に再開できる。記録と食い違う変更は
  明示拒否し、勝手に上書き・削除しない。
- 開発ジョブ: 状態遷移は原子的に行い、終端を後勝ちで上書きしない。
  client_request_id の競合・再送・再試行の再送は duplicate を返し、
  queued のまま残ったジョブは再送で再開する。
- ワークフロー: 再開は原子遷移でclaimし、二重起動しない。

実SSH・実DNSは使わない（resolver/transport差し替え、エージェントは
ローカル実走行）。
"""
import asyncio
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from studio.jobs import Jobs
from studio.jobs.paths import digest
from studio.remote_ops import (AuditLog, ErrorKind, FilePayload, OpStatus)
from studio.ssh_executor import (SshExecutor, SshTargetConfig,
                                 TransportResult, check_resolved_addresses)
from studio.workflows import Workflows

_KEY_DIR = tempfile.mkdtemp(prefix='las-test-key-')
KEY_PATH = str(Path(_KEY_DIR) / 'id_ed25519')
Path(KEY_PATH).write_text('dummy-not-a-real-key\n', encoding='utf-8')
os.chmod(KEY_PATH, 0o600)


def agent_reply(operation='probe'):
    body = {'operation': operation, 'status': 'succeeded', 'exit_code': 0,
            'duration_ms': 1, 'target_sha': None, 'file_hashes': {},
            'log': '', 'log_truncated': False, 'error_kind': None,
            'error_message': None, 'data': {}}
    return TransportResult(0, (json.dumps(body) + '\n').encode(), b'')


class FakeTransport:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, stdin_bytes, timeout):
        self.calls.append(argv)
        return agent_reply()


def make_executor(transport, resolver, **overrides):
    values = dict(name='target', host='my-pc', user='dev',
                  key_path=KEY_PATH, remote_root='/srv/app', allowed=True)
    values.update(overrides)
    return SshExecutor(SshTargetConfig(**values), transport=transport,
                       audit=AuditLog(), resolver=resolver)


class DnsRebindingTest(unittest.TestCase):
    def test_lan_resolution_pins_ssh_to_verified_address(self):
        transport = FakeTransport()
        seen = []

        def resolver(host):
            seen.append(host)
            return ['192.168.1.20', 'fd00::20']

        executor = make_executor(transport, resolver)
        self.assertTrue(executor.probe().succeeded)
        argv = transport.calls[0]
        # 検証済みIPへ固定し、ホスト鍵照合は元のホスト名に束縛する。
        self.assertIn('Hostname=192.168.1.20', argv)
        self.assertIn('HostKeyAlias=my-pc', argv)
        self.assertIn('CanonicalizeHostname=no', argv)
        self.assertIn('dev@my-pc', argv)
        self.assertEqual(executor.pinned_addresses,
                         frozenset({'192.168.1.20', 'fd00::20'}))
        # 順序だけ違う同じ集合は変化とみなさない。
        executor2 = make_executor(
            transport, lambda host: ['fd00::20', '192.168.1.20'])
        executor2._pinned_addresses = executor.pinned_addresses
        self.assertTrue(executor2.probe().succeeded)
        self.assertEqual(seen, ['my-pc'])

    def test_public_or_mixed_resolution_refused_before_connect(self):
        for addresses in (['203.0.113.10'],
                          ['192.168.1.20', '203.0.113.10'],
                          ['8.8.8.8', '10.8.0.2']):
            transport = FakeTransport()
            executor = make_executor(transport, lambda h: addresses)
            result = executor.probe()
            self.assertEqual(result.status, OpStatus.REFUSED, addresses)
            self.assertEqual(result.error_kind, ErrorKind.REFUSED)
            self.assertIn('outside the LAN/VPN', result.error_message)
            self.assertEqual(transport.calls, [])
            self.assertIsNone(executor.pinned_addresses)

    def test_resolution_change_refused(self):
        answers = iter([['192.168.1.20'], ['192.168.1.21']])
        transport = FakeTransport()
        executor = make_executor(transport, lambda h: next(answers))
        self.assertTrue(executor.probe().succeeded)
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertIn('resolution changed', result.error_message)
        self.assertEqual(len(transport.calls), 1)  # 2回目は接続しない
        # 拒否は監査に残る。
        self.assertEqual(executor.audit.entries[-1]['event'], 'refused')

    def test_resolution_failure_and_empty_refused(self):
        def failing(host):
            raise socket.gaierror('Name or service not known')

        transport = FakeTransport()
        result = make_executor(transport, failing).probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(result.error_kind, ErrorKind.UNREACHABLE)
        self.assertEqual(transport.calls, [])
        result = make_executor(transport, lambda h: []).probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertEqual(transport.calls, [])

    def test_ip_literal_skips_resolution(self):
        def forbidden(host):
            raise AssertionError('resolver must not be called for IPs')

        for host in ('192.168.1.20', '10.8.0.2', '::1'):
            transport = FakeTransport()
            executor = make_executor(transport, forbidden, host=host)
            self.assertTrue(executor.probe().succeeded, host)
            argv = transport.calls[0]
            self.assertFalse(any(a.startswith('Hostname=') for a in argv))
            self.assertIn('dev@' + host, argv)

    def test_allow_public_host_still_pins_and_detects_change(self):
        answers = iter([['203.0.113.10'], ['203.0.113.11']])
        transport = FakeTransport()
        executor = make_executor(transport, lambda h: next(answers),
                                 host='server.example.co.jp',
                                 allow_public_host=True)
        self.assertTrue(executor.probe().succeeded)
        self.assertIn('Hostname=203.0.113.10', transport.calls[0])
        result = executor.probe()
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertIn('resolution changed', result.error_message)

    def test_not_allowed_target_is_not_resolved(self):
        def forbidden(host):
            raise AssertionError('resolver must not be called')

        transport = FakeTransport()
        executor = make_executor(transport, forbidden, allowed=False)
        self.assertEqual(executor.probe().status, OpStatus.REFUSED)
        self.assertEqual(transport.calls, [])

    def test_allowed_range_includes_vpn_and_link_local(self):
        for address in ('10.8.0.2', '192.168.1.20', '172.16.0.9',
                        '127.0.0.1', '169.254.1.2', '::1', 'fd00::1',
                        'fe80::1%3'):
            self.assertIsNone(
                check_resolved_addresses('pc', [address]), address)
        for address in ('203.0.113.10', '198.51.100.1', '2001:db8::1',
                        'not-an-ip'):
            self.assertIsNotNone(
                check_resolved_addresses('pc', [address]), address)


# 対象PC（POSIX）の実走行模擬。remote_rootへローカル一時パスを渡すため、
# WindowsパスはPOSIXパス検証で拒否される。製品側の検証は緩めず、
# Windowsでは未実施として明示し、POSIX環境で実行する。
@unittest.skipUnless(os.name == 'posix',
                     'POSIX SSH target integration: must run separately '
                     'on Linux; not verified on Windows')
@unittest.skipUnless(shutil.which('git'), 'git not installed')
class SshJobIdempotentResumeTest(unittest.TestCase):
    """エージェント実走行で create/apply の再実行・再開を検証する。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'project'
        self.root.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Tester')
        self.git('config', 'user.email', 'tester@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        (self.root / 'a.py').write_text('print(1)\n', encoding='utf-8')
        (self.root / 'b.py').write_text('print(1)\n', encoding='utf-8')
        self.git('add', 'a.py', 'b.py')
        self.git('commit', '-qm', 'init')
        self.head = self.git('rev-parse', 'HEAD').strip()

        def local_transport(argv, stdin_bytes, timeout):
            proc = subprocess.run([sys.executable, '-'], input=stdin_bytes,
                                  capture_output=True, timeout=timeout)
            return TransportResult(proc.returncode, proc.stdout, proc.stderr)

        config = SshTargetConfig(
            name='local-test', host='127.0.0.1', user='tester',
            key_path=KEY_PATH, remote_root=str(self.root),
            worktree_root=str(self.base / 'worktrees'), allowed=True)
        self.executor = SshExecutor(config, transport=local_transport,
                                    audit=AuditLog())
        self.assertTrue(self.executor.repo_state(job_id='job1').succeeded)

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *args],
                              capture_output=True, text=True,
                              check=True).stdout

    def payload(self, name='a.py', new='print(2)\n'):
        before = hashlib.sha256(b'print(1)\n').hexdigest()
        return FilePayload(path=name, content=new, expected_sha256=before)

    def test_create_apply_replay_is_duplicate_not_double(self):
        ex = self.executor
        created = ex.create_worktree('job1')
        self.assertTrue(created.succeeded, created.error_message)
        self.assertFalse(created.data['duplicate'])
        again = ex.create_worktree('job1')
        self.assertTrue(again.succeeded, again.error_message)
        self.assertTrue(again.data['duplicate'])

        applied = ex.apply_files('job1', [self.payload()])
        self.assertTrue(applied.succeeded, applied.error_message)
        worktree = self.base / 'worktrees' / 'job1'
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(2)\n')
        # 適用後の create 再実行（再開列の先頭）も巻き戻さない。
        resumed = ex.create_worktree('job1')
        self.assertTrue(resumed.succeeded, resumed.error_message)
        self.assertTrue(resumed.data['duplicate'])
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(2)\n')
        # apply 再実行は適用済みとして成功し、二重に書かない。
        replay = ex.apply_files('job1', [self.payload()])
        self.assertTrue(replay.succeeded, replay.error_message)
        self.assertTrue(replay.data['duplicate'])
        self.assertEqual(replay.data['already_applied'], ['a.py'])
        state = json.loads((self.base / 'worktrees' / '.las-job-job1.json')
                           .read_text(encoding='utf-8'))
        self.assertEqual(state['phase'], 'applied')
        self.assertEqual(state['base_sha'], self.head)

    def test_check_artifacts_do_not_block_resume(self):
        ex = self.executor
        self.assertTrue(ex.create_worktree('job1').succeeded)
        self.assertTrue(ex.apply_files('job1', [self.payload()]).succeeded)
        worktree = self.base / 'worktrees' / 'job1'
        # 検査生成物と原子置換の一時残骸は未知の変更に数えない。
        cache = worktree / '__pycache__'
        cache.mkdir()
        (cache / 'a.cpython-312.pyc').write_bytes(b'bytecode')
        (worktree / '.las-tmp-leftover').write_text('x', encoding='utf-8')
        resumed = ex.create_worktree('job1')
        self.assertTrue(resumed.succeeded, resumed.error_message)
        self.assertTrue(resumed.data['duplicate'])

    def test_partial_apply_resumes_remaining_files(self):
        ex = self.executor
        self.assertTrue(ex.create_worktree('job1').succeeded)
        worktree = self.base / 'worktrees' / 'job1'
        # 中断で1件だけ適用済みになった状態を再現する。
        (worktree / 'a.py').write_text('print(2)\n', encoding='utf-8')
        applied = ex.apply_files(
            'job1', [self.payload('a.py'), self.payload('b.py')])
        self.assertTrue(applied.succeeded, applied.error_message)
        self.assertEqual(applied.data['already_applied'], ['a.py'])
        self.assertEqual((worktree / 'b.py').read_text(encoding='utf-8'),
                         'print(2)\n')

    def test_conflicting_replay_is_refused_and_preserved(self):
        ex = self.executor
        self.assertTrue(ex.create_worktree('job1').succeeded)
        self.assertTrue(ex.apply_files('job1', [self.payload()]).succeeded)
        # 別内容を旧い適用前ハッシュで再送しても上書きしない。
        conflict = ex.apply_files(
            'job1', [self.payload(new='print(3)\n')])
        self.assertEqual(conflict.status, OpStatus.REFUSED)
        self.assertEqual(conflict.error_kind, ErrorKind.BASE_MISMATCH)
        worktree = self.base / 'worktrees' / 'job1'
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print(2)\n')
        # 別基準SHAでの create 再実行も拒否する。
        other = ex.create_worktree('job1', base_sha='b' * 40)
        self.assertEqual(other.status, OpStatus.REFUSED)
        self.assertEqual(other.error_kind, ErrorKind.BASE_MISMATCH)

    def test_unknown_dirty_worktree_is_not_reused_or_discarded(self):
        ex = self.executor
        self.assertTrue(ex.create_worktree('job2').succeeded)
        worktree = self.base / 'worktrees' / 'job2'
        (worktree / 'a.py').write_text('print("manual")\n',
                                       encoding='utf-8')
        again = ex.create_worktree('job2')
        self.assertEqual(again.status, OpStatus.REFUSED)
        self.assertEqual((worktree / 'a.py').read_text(encoding='utf-8'),
                         'print("manual")\n')

    def test_interrupted_create_partial_is_rebuilt(self):
        # creating 記録＋部分残骸がある場合だけ掃除して作り直す。
        worktrees = self.base / 'worktrees'
        partial = worktrees / 'job3'
        partial.mkdir(parents=True)
        (partial / 'partial.txt').write_text('x', encoding='utf-8')
        (worktrees / '.las-job-job3.json').write_text(json.dumps({
            'job_id': 'job3', 'base_sha': self.head, 'phase': 'creating',
            'applied': {}, 'pending': {}}), encoding='utf-8')
        created = self.executor.create_worktree('job3')
        self.assertTrue(created.succeeded, created.error_message)
        self.assertFalse((partial / 'partial.txt').exists())
        self.assertEqual((partial / 'a.py').read_text(encoding='utf-8'),
                         'print(1)\n')

    def test_live_job_lock_refuses_concurrent_operation(self):
        worktrees = self.base / 'worktrees'
        worktrees.mkdir(parents=True, exist_ok=True)
        (worktrees / '.las-job-job4.lock').write_text(json.dumps({
            'pid': os.getpid(), 'start_time': None}), encoding='utf-8')
        result = self.executor.create_worktree('job4')
        self.assertEqual(result.status, OpStatus.REFUSED)
        self.assertIn('Another operation', result.error_message)
        self.assertFalse((worktrees / 'job4').exists())

    def test_stale_job_lock_is_reclaimed_on_resume(self):
        worktrees = self.base / 'worktrees'
        worktrees.mkdir(parents=True, exist_ok=True)
        # 存在しないPIDのロックは中断残骸として回収する。
        (worktrees / '.las-job-job5.lock').write_text(json.dumps({
            'pid': 99999999, 'start_time': None}), encoding='utf-8')
        created = self.executor.create_worktree('job5')
        self.assertTrue(created.succeeded, created.error_message)
        self.assertFalse((worktrees / '.las-job-job5.lock').exists())


class DevJobIdempotentResumeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / 'studio'
        self.base.mkdir()
        self.project = Path(self.tmp.name) / 'project'
        self.project.mkdir()
        (self.project / 'a.py').write_text('VALUE = 1\n', encoding='utf-8')
        self.config = {'models': {}, 'development': {
            'enabled': True, 'allow_deterministic_patch': True,
            'workspaces': {'self': str(self.base),
                           'project': str(self.project)},
            'test_profiles': {}}}

        async def forbidden_ask(role, prompt):
            raise AssertionError('local model must not be used')

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3', timeout=10)
            conn.row_factory = sqlite3.Row
            return conn

        self.db = db
        self.jobs = Jobs(db, self.base, self.config, forbidden_ask)

    def patch_request(self, new='VALUE = 2', **kw):
        request = {'goal': 'edit', 'mode': 'deterministic_patch',
                   'workspace': 'project', 'files': ['a.py'],
                   'patches': {'a.py': {'edits': [
                       {'old': 'VALUE = 1', 'new': new}]}}}
        request.update(kw)
        return request

    def wait_terminal(self, job_id):
        async def scenario():
            for _ in range(1000):
                row = self.jobs.get(job_id)
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('job timed out')
        return asyncio.run(scenario())

    def run_submit(self, request):
        async def scenario():
            job = self.jobs.submit(request)
            for _ in range(1000):
                row = self.jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return job, row
                await asyncio.sleep(0.01)
            self.fail('job timed out')
        return asyncio.run(scenario())

    def insert_job(self, status='queued', request=None):
        job_id = uuid.uuid4().hex
        with closing(self.db()) as c:
            c.execute('INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)',
                      (job_id, status, status,
                       json.dumps(request or {'goal': 'x', 'files': []}),
                       None, None, 1.0, 1.0))
            c.commit()
        return job_id

    def test_atomic_transition_claim_and_terminal_protection(self):
        job_id = self.insert_job()
        # queued→running のclaimは1回だけ成功する。
        self.assertTrue(self.jobs.update(
            job_id, from_statuses=('queued',), status='running'))
        self.assertFalse(self.jobs.update(
            job_id, from_statuses=('queued',), status='running'))
        self.assertTrue(self.jobs.update(job_id, status='needs_review'))
        # 終端は既定遷移では上書きできない。
        self.assertFalse(self.jobs.update(job_id, status='failed'))
        self.assertFalse(self.jobs.update(job_id, stage='verification'))
        self.assertEqual(self.jobs.get(job_id)['status'], 'needs_review')
        with self.assertRaises(ValueError):
            self.jobs.update(job_id, status='failed', bogus='x')

    def test_cancel_queued_without_task_prevents_execution(self):
        job_id = self.insert_job()
        row = self.jobs.cancel(job_id)
        self.assertEqual(row['status'], 'cancelled')
        self.assertFalse(self.jobs.update(
            job_id, from_statuses=('queued',), status='running'))

    def test_submit_race_returns_duplicate(self):
        # 先に確定した同一キーのジョブがある状態で、受付時の照会を
        # すり抜けた競合（検証中に相手が確定）を再現する。
        request = self.patch_request(client_request_id='race-key')
        fingerprint = digest(json.dumps(
            request, sort_keys=True, ensure_ascii=False).encode())
        existing = self.insert_job(status='needs_review')
        with closing(self.db()) as c:
            c.execute('INSERT INTO dev_request_ids VALUES (?,?,?)',
                      ('race-key', fingerprint, existing))
            c.commit()
        real_duplicate = self.jobs._duplicate_result
        calls = []

        def bypass_once(key, fp):
            calls.append(key)
            return None if len(calls) == 1 else real_duplicate(key, fp)

        self.jobs._duplicate_result = bypass_once
        try:
            result = self.jobs.submit(request)
        finally:
            self.jobs._duplicate_result = real_duplicate
        self.assertEqual(result['id'], existing)
        self.assertTrue(result['duplicate'])
        with closing(self.db()) as c:
            count = c.execute('SELECT COUNT(*) FROM dev_jobs').fetchone()[0]
        self.assertEqual(count, 1)  # 競合した自分の行は残らない

    def test_duplicate_resend_resumes_queued_job(self):
        job, row = self.run_submit(self.patch_request())
        self.assertEqual(row['status'], 'needs_review', row)
        # 投入直後に異常終了し queued のまま残った同内容ジョブを再現。
        clone = self.insert_job(
            request=self.jobs.raw_request(job['id']))
        request = self.patch_request(client_request_id='resume-key')
        fingerprint = digest(json.dumps(
            request, sort_keys=True, ensure_ascii=False).encode())
        with closing(self.db()) as c:
            c.execute('INSERT INTO dev_request_ids VALUES (?,?,?)',
                      ('resume-key', fingerprint, clone))
            c.commit()

        async def scenario():
            result = self.jobs.submit(request)
            self.assertEqual(result['id'], clone)
            self.assertTrue(result['duplicate'])
            for _ in range(1000):
                current = self.jobs.get(clone)
                if current['status'] not in ('queued', 'running'):
                    return current
                await asyncio.sleep(0.01)
            self.fail('resumed job timed out')

        resumed = asyncio.run(scenario())
        self.assertEqual(resumed['status'], 'needs_review', resumed)
        kinds = [e['kind'] for e in self.jobs.events(clone)['events']]
        self.assertIn('resumed_queued', kinds)

    def test_retry_resend_with_key_is_duplicate(self):
        job, row = self.run_submit(self.patch_request(new='def broken(:'))
        self.assertEqual(row['status'], 'failed', row)
        overrides = {'client_request_id': 'retry-key',
                     'patches': {'a.py': {'edits': [
                         {'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}}}

        async def scenario():
            first = self.jobs.retry(job['id'], dict(overrides))
            second = self.jobs.retry(job['id'], dict(overrides))
            self.assertEqual(first['id'], second['id'])
            self.assertTrue(second.get('duplicate'))
            for _ in range(1000):
                current = self.jobs.get(first['id'])
                if current['status'] not in ('queued', 'running'):
                    return current
                await asyncio.sleep(0.01)
            self.fail('retry job timed out')

        retried = asyncio.run(scenario())
        self.assertEqual(retried['status'], 'needs_review', retried)
        with closing(self.db()) as c:
            count = c.execute('SELECT COUNT(*) FROM dev_jobs').fetchone()[0]
        self.assertEqual(count, 2)  # 元ジョブ＋再試行1件だけ


class WorkflowResumeAtomicTest(unittest.TestCase):
    def test_resume_claims_once_and_terminal_is_not_overwritten(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        (base / 'a.py').write_text('VALUE = 1\n', encoding='utf-8')
        config = {'models': {}, 'development': {
            'enabled': True, 'workspaces': {'self': str(base)}}}

        def db():
            conn = sqlite3.connect(base / 'chats.sqlite3', timeout=10)
            conn.row_factory = sqlite3.Row
            return conn

        jobs = Jobs(db, base, config, None)
        workflows = Workflows(jobs)
        workflow_id = uuid.uuid4().hex
        request = {'title': 't', 'steps': [
            {'goal': 'g', 'files': ['a.py'], 'mode': 'direct',
             'plan': 'p', 'acceptance': 'a'}]}
        state = {'index': 0, 'parent_job_id': None,
                 'stages': [{'status': 'blocked', 'attempts': [],
                             'next_attempt': 1}]}
        with closing(db()) as c:
            c.execute('INSERT INTO dev_workflows VALUES (?,?,?,?,?,?,?,?)',
                      (workflow_id, 't', 'blocked', json.dumps(request),
                       json.dumps(state), 'boom', 1.0, 1.0))
            c.commit()
        launched = []
        workflows._launch = launched.append
        self.assertEqual(workflows.resume(workflow_id)['status'], 'queued')
        with self.assertRaises(ValueError):
            workflows.resume(workflow_id)  # 二重再開はclaimで弾く
        self.assertEqual(launched, [workflow_id])
        # キャンセル後の保存で running へ復活させない。
        workflows.cancel(workflow_id)
        self.assertFalse(workflows._save(workflow_id, state, 'running'))
        self.assertEqual(workflows.get(workflow_id)['status'], 'cancelled')


if __name__ == '__main__':
    unittest.main()
