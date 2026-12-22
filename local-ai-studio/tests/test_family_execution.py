# -*- coding: utf-8 -*-
"""家族限定実行解禁（2026-12-16）の実判定と資源上限の試験。

経路層の開閉は test_stage1_fail_closed.py が固定する。ここでは
integration 側の実判定（割当なし404・他人の資源/ジョブ404・
confirmなし400・auto_promote/remote禁止403・本人一覧分離）と、
事故防止の資源上限（normalize_limits / execution_limits の範囲外
明示エラー、上限付き実プロセスが上限超過で合格にならないこと）を
固定する。共有保守資格（api_key）の従来経路が壊れていないことも
対照として確認する。
"""
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from agent import process_tree
from agent.process_tree import JobObjectError, normalize_limits
from studio.resource_grants import WorkspaceGrants
from studio.test_runner import _run_guarded, execution_limits


class NormalizeLimitsTest(unittest.TestCase):
    """資源上限の検証: 範囲外・型違い・未知キーは黙って無制限にしない。"""

    def test_none_and_empty_mean_no_limit(self):
        self.assertIsNone(normalize_limits(None))
        self.assertIsNone(normalize_limits({}))
        self.assertIsNone(normalize_limits({'job_memory_mb': None}))

    def test_boundaries_accepted(self):
        self.assertEqual(
            normalize_limits({'job_memory_mb': 128,
                              'active_processes': 1,
                              'cpu_seconds': 1}),
            {'job_memory_mb': 128, 'active_processes': 1,
             'cpu_seconds': 1})
        self.assertEqual(
            normalize_limits({'job_memory_mb': 65536,
                              'active_processes': 512,
                              'cpu_seconds': 86400}),
            {'job_memory_mb': 65536, 'active_processes': 512,
             'cpu_seconds': 86400})

    def test_out_of_range_rejected(self):
        for limits in ({'job_memory_mb': 127}, {'job_memory_mb': 65537},
                       {'job_memory_mb': 0}, {'job_memory_mb': -1},
                       {'active_processes': 0},
                       {'active_processes': 513},
                       {'cpu_seconds': 0}, {'cpu_seconds': 86401}):
            with self.assertRaises(JobObjectError, msg=str(limits)):
                normalize_limits(limits)

    def test_wrong_types_and_unknown_keys_rejected(self):
        # bool は int のサブクラスだが上限値として受けない。
        for limits in ({'cpu_seconds': True}, {'cpu_seconds': 1.5},
                       {'cpu_seconds': '60'}, {'unknown_limit': 1},
                       {'cpu_seconds': 60, 'bogus': 1}):
            with self.assertRaises(JobObjectError, msg=str(limits)):
                normalize_limits(limits)
        for limits in ('60', 60, [('cpu_seconds', 60)]):
            with self.assertRaises(JobObjectError, msg=repr(limits)):
                normalize_limits(limits)


class ExecutionLimitsConfigTest(unittest.TestCase):
    def test_default_limits(self):
        self.assertEqual(execution_limits({}),
                         {'job_memory_mb': 4096, 'active_processes': 64,
                          'cpu_seconds': 900})
        self.assertEqual(execution_limits({'development': {}}),
                         {'job_memory_mb': 4096, 'active_processes': 64,
                          'cpu_seconds': 900})

    def test_config_override(self):
        # 部分指定は残りを既定値で補完する（残りが無制限にならない）。
        config = {'development': {'execution_limits': {'cpu_seconds': 60}}}
        self.assertEqual(execution_limits(config),
                         {'job_memory_mb': 4096, 'active_processes': 64,
                          'cpu_seconds': 60})

    def test_empty_and_null_config_mean_defaults_not_unlimited(self):
        # 空dict・null は「上限なし」ではなく既定値。事故で空に
        # なった設定が無制限実行へ倒れる経路を塞ぐ。
        for raw in ({}, None):
            config = {'development': {'execution_limits': raw}}
            self.assertEqual(
                execution_limits(config),
                {'job_memory_mb': 4096, 'active_processes': 64,
                 'cpu_seconds': 900}, repr(raw))

    def test_null_value_is_explicit_error_not_unlimited(self):
        for raw in ({'cpu_seconds': None},
                    {'job_memory_mb': 4096, 'active_processes': None}):
            config = {'development': {'execution_limits': raw}}
            with self.assertRaises(JobObjectError, msg=repr(raw)):
                execution_limits(config)

    def test_invalid_config_is_explicit_error_not_unlimited(self):
        for raw in ({'job_memory_mb': 64}, {'cpu_seconds': 0},
                    {'active_processes': 9999}, {'bogus': 1}, 'none'):
            config = {'development': {'execution_limits': raw}}
            with self.assertRaises(JobObjectError, msg=repr(raw)):
                execution_limits(config)


class SpawnLimitsTest(unittest.TestCase):
    """上限が起動経路へ渡ること（POSIX rlimit / Windows Job Object）。"""

    def test_posix_spawn_attaches_rlimit_hook_only_with_limits(self):
        seen = {}

        def factory(argv, **kwargs):
            seen.update(kwargs)
            return _FakeProc(pid=os.getpid())

        limits = {'job_memory_mb': 512, 'cpu_seconds': 30}
        _, guard = process_tree.spawn_with_tree_guard(
            ['true'], {}, platform_name='posix', popen_factory=factory,
            limits=limits)
        self.assertIn('preexec_fn', seen)
        self.assertEqual(guard.info()['limits'], limits)
        guard.close()

        seen.clear()
        _, guard = process_tree.spawn_with_tree_guard(
            ['true'], {}, platform_name='posix', popen_factory=factory)
        self.assertNotIn('preexec_fn', seen)
        self.assertIsNone(guard.info()['limits'])
        guard.close()

    def test_windows_spawn_passes_limits_to_job_object(self):
        api = _FakeJobApi()
        limits = {'active_processes': 8, 'cpu_seconds': 30,
                  'job_memory_mb': 512}
        _, guard = process_tree.spawn_with_tree_guard(
            ['git', 'status'], {'cwd': '/tmp'}, platform_name='nt',
            job_api=api, popen_factory=lambda argv, **kw: _FakeProc(),
            limits=limits)
        self.assertEqual(api.created_with, [limits])
        self.assertEqual(guard.info()['limits'], limits)
        guard.close()

    def test_invalid_limits_rejected_before_spawn(self):
        called = []

        def factory(argv, **kwargs):
            called.append(argv)
            return _FakeProc()

        with self.assertRaises(JobObjectError):
            process_tree.spawn_with_tree_guard(
                ['true'], {}, platform_name='posix',
                popen_factory=factory, limits={'cpu_seconds': 0})
        self.assertEqual(called, [])


class GuardedRunLimitTest(unittest.TestCase):
    """上限付き実プロセス: 上限内は合格、上限超過は合格にならない。"""

    def _run(self, code, limits):
        with tempfile.TemporaryDirectory(
                ignore_cleanup_errors=True) as tmp:
            with tempfile.TemporaryFile() as output:
                started = time.monotonic()
                state, returncode = _run_guarded(
                    [sys.executable, '-c', code], Path(tmp),
                    dict(os.environ), 30, output, limits)
                return state, returncode, time.monotonic() - started

    def test_within_limits_passes(self):
        state, returncode, _ = self._run(
            'print("ok")', {'job_memory_mb': 1024,
                            'active_processes': 64, 'cpu_seconds': 60})
        self.assertEqual((state, returncode), ('pass', 0))

    def test_cpu_limit_stops_busy_loop(self):
        # CPU上限1秒。30秒回る処理が合格にも長時間化にもならない。
        state, _, elapsed = self._run(
            'import time\nend = time.time() + 30\n'
            'while time.time() < end:\n    pass\n',
            {'cpu_seconds': 1})
        self.assertNotEqual(state, 'pass')
        self.assertLess(elapsed, 25)

    def test_memory_limit_stops_huge_allocation(self):
        state, _, elapsed = self._run(
            'data = bytearray(1024 * 1024 * 1024)\n'
            'data[::4096] = b"x" * (len(data) // 4096)\n'
            'print(len(data))\n',
            {'job_memory_mb': 256})
        self.assertNotEqual(state, 'pass')
        self.assertLess(elapsed, 25)


class _FakeProc:
    def __init__(self, pid=4242):
        self.pid = pid
        self.returncode = None
        self.calls = []

    def poll(self):
        return self.returncode

    def terminate(self):
        self.calls.append('terminate')
        self.returncode = -15

    def kill(self):
        self.calls.append('kill')
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class _FakeJobApi:
    def __init__(self):
        self.created_with = []
        self.calls = []

    def create_job(self, limits=None):
        self.created_with.append(limits)
        return 1001

    def assign(self, job, proc_handle):
        self.calls.append(('assign', job, proc_handle))

    def terminate(self, job, exit_code=1):
        self.calls.append(('terminate', job))

    def close(self, handle):
        self.calls.append(('close', handle))

    def resume_process_threads(self, pid):
        self.calls.append(('resume', pid))
        return 1


@unittest.skipUnless(importlib.util.find_spec('fastapi'),
                     'fastapi not installed in this environment')
class FamilyExecutionApiTest(unittest.TestCase):
    """割当・所有者・実行前確認の実判定（REST入口）。"""

    def setUp(self):
        from fastapi import FastAPI, Request
        from fastapi.testclient import TestClient
        from studio.integration import install
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.base = root / 'studio' / 'local-ai-studio'
        (self.base / 'static').mkdir(parents=True)
        self.project = root / 'alice'
        self.project.mkdir()
        (self.project / 'a.py').write_text('VALUE = 1\n', encoding='utf-8')
        (self.project / 'CLAUDE.md').write_text('規約\n', encoding='utf-8')
        self.other = root / 'bob'
        self.other.mkdir()
        (self.other / 'b.py').write_text('VALUE = 2\n', encoding='utf-8')
        self.config = {'models': {'qwen': 'q', 'gemma': 'g', 'mellum': 'm'},
                       'thinking_models': ['qwen', 'gemma'],
                       'development': {
            'enabled': True, 'allow_deterministic_patch': True,
            'allow_source_read': True,
            # 全体では有効でも個別ユーザーは使えないことを固定する。
            'allow_auto_promote': True,
            'workspaces': {'self': str(self.base),
                           'project': str(self.base.parent),
                           'a': str(self.project),
                           'b': str(self.other)}}}
        (self.base / 'config.json').write_text(
            json.dumps(self.config), encoding='utf-8')

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3', timeout=10)
            conn.row_factory = sqlite3.Row
            return conn
        self.db = db

        async def ask(role, prompt, model=None, thinking=None):
            return 'answer'

        app = FastAPI()

        @app.middleware('http')
        async def inject(request: Request, call_next):
            principal = {
                'kind': request.headers.get('x-test-kind', 'user'),
                'role': request.headers.get('x-test-role', 'operator'),
                'username': 'x'}
            uid = request.headers.get('x-test-uid', 'alice-id')
            if uid != 'none':
                principal['user_id'] = uid
            request.state.principal = principal
            return await call_next(request)

        install(app, db, self.base, self.config, ask=ask,
                url='http://127.0.0.1:11434')
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        # alice=a、bob=b を割当。self/project は監督専用で割当不可。
        grants = WorkspaceGrants(db, self.base, self.config)
        grants.replace('alice-id', ['a'])
        grants.replace('bob-id', ['b'])
        self.alice_job = self._seed_job('alice-id')
        self.bob_job = self._seed_job('bob-id')
        self.unowned_job = self._seed_job(None)

    def _seed_job(self, owner_id, created=1.0):
        job_id = uuid.uuid4().hex
        request = {'goal': 'seed', 'files': ['a.py'],
                   'workspace': 'a'}
        if owner_id:
            request['owner_id'] = owner_id
        with closing(self.db()) as c:
            c.execute('INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)',
                      (job_id, 'needs_review', 'needs_review',
                       json.dumps(request), None, None,
                       created, created))
            c.commit()
        return job_id

    def _headers(self, uid='alice-id', kind='user', role='operator'):
        return {'x-test-uid': uid, 'x-test-kind': kind,
                'x-test-role': role}

    def _patch_payload(self, **kw):
        payload = {'goal': 'edit', 'mode': 'deterministic_patch',
                   'workspace': 'a', 'files': ['a.py'],
                   'patches': {'a.py': {'edits': [
                       {'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}}}
        payload.update(kw)
        return payload

    def _job_count(self):
        with closing(self.db()) as c:
            return c.execute('SELECT COUNT(*) FROM dev_jobs').fetchone()[0]

    # --- 割当なし・他人の資源は404（存在を漏らさない） ---

    def test_unassigned_and_others_workspace_files_404(self):
        r = self.client.get('/api/v1/dev/workspaces/a/files',
                            headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        for workspace in ('b', 'self', 'project', 'no-such-workspace'):
            r = self.client.get(
                f'/api/v1/dev/workspaces/{workspace}/files',
                headers=self._headers())
            self.assertEqual(r.status_code, 404, (workspace, r.text))
            self.assertIn('RESOURCE_NOT_AVAILABLE', r.text)
        # bob は自分の b だけ見え、alice の a は404。
        r = self.client.get('/api/v1/dev/workspaces/b/files',
                            headers=self._headers('bob-id'))
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.get('/api/v1/dev/workspaces/a/files',
                            headers=self._headers('bob-id'))
        self.assertEqual(r.status_code, 404, r.text)
        # 割当のない carol は何も見えない。
        r = self.client.get('/api/v1/dev/workspaces/a/files',
                            headers=self._headers('carol-id'))
        self.assertEqual(r.status_code, 404, r.text)

    def test_read_source_requires_grant(self):
        r = self.client.post('/api/v1/dev/read-source', headers=self._headers(),
                             json={'workspace': 'a', 'file': 'a.py'})
        self.assertEqual(r.status_code, 200, r.text)
        for workspace, name in (('b', 'b.py'), ('self', 'config.json')):
            r = self.client.post(
                '/api/v1/dev/read-source', headers=self._headers(),
                json={'workspace': workspace, 'file': name})
            self.assertEqual(r.status_code, 404, (workspace, r.text))

    def test_role_and_identity_required_for_grant(self):
        # chat ロール・user_id 無しは割当があっても403。
        for headers in (self._headers(role='chat'),
                        self._headers(uid='none')):
            r = self.client.get('/api/v1/dev/workspaces/a/files',
                                headers=headers)
            self.assertEqual(r.status_code, 403, r.text)
        # gateway_user（中継申告）も同じ判定。
        r = self.client.get('/api/v1/dev/workspaces/a/files',
                            headers=self._headers(kind='gateway_user'))
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.get('/api/v1/dev/workspaces/b/files',
                            headers=self._headers(kind='gateway_user'))
        self.assertEqual(r.status_code, 404, r.text)

    def test_delegate_requires_grant_for_workspace_and_files(self):
        r = self.client.post('/api/v1/delegate', headers=self._headers(),
                             json={'role': 'code', 'prompt': 'x',
                                   'workspace': 'b'})
        self.assertEqual(r.status_code, 404, r.text)
        # workspace 省略+files は self 割当が必要（alice は未割当）。
        r = self.client.post('/api/v1/delegate', headers=self._headers(),
                             json={'role': 'code', 'prompt': 'x',
                                   'files': ['a.py']})
        self.assertEqual(r.status_code, 404, r.text)
        # 割当済み workspace は割当判定を通過して実行できる。
        r = self.client.post('/api/v1/delegate', headers=self._headers(),
                             json={'role': 'code', 'prompt': 'x',
                                   'workspace': 'a'})
        self.assertEqual(r.status_code, 200, r.text)

    # --- 実行前確認・auto_promote/remote 禁止 ---

    def test_submit_without_confirm_400_and_no_job_created(self):
        before = self._job_count()
        for confirm in (None, False, 'true', 1, 'yes'):
            payload = self._patch_payload()
            if confirm is not None:
                payload['confirm'] = confirm
            r = self.client.post('/api/v1/dev/jobs',
                                 headers=self._headers(), json=payload)
            self.assertEqual(r.status_code, 400, (confirm, r.text))
            self.assertIn('confirm=true', r.text)
        self.assertEqual(self._job_count(), before)

    def test_submit_auto_promote_and_remote_forbidden(self):
        before = self._job_count()
        for extra in ({'auto_promote': True},
                      {'remote': {'method': 'ssh', 'target': 't',
                                  'profile': 'p', 'base_sha': 'a' * 40}}):
            r = self.client.post(
                '/api/v1/dev/jobs', headers=self._headers(),
                json=self._patch_payload(confirm=True, **extra))
            self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self._job_count(), before)

    def test_submit_unassigned_workspace_404(self):
        before = self._job_count()
        for workspace in ('b', 'self', 'project'):
            r = self.client.post(
                '/api/v1/dev/jobs', headers=self._headers(),
                json=self._patch_payload(confirm=True, workspace=workspace))
            self.assertEqual(r.status_code, 404, (workspace, r.text))
        self.assertEqual(self._job_count(), before)

    def test_submit_forged_owner_id_rejected(self):
        before = self._job_count()
        r = self.client.post(
            '/api/v1/dev/jobs', headers=self._headers(),
            json=self._patch_payload(confirm=True, owner_id='bob-id'))
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self._job_count(), before)

    def test_submit_with_confirm_binds_owner(self):
        r = self.client.post('/api/v1/dev/jobs', headers=self._headers(),
                             json=self._patch_payload(confirm=True))
        self.assertEqual(r.status_code, 202, r.text)
        job_id = r.json()['id']
        # 本人は参照でき、他人・割当なしユーザーは404。
        r = self.client.get(f'/api/v1/dev/jobs/{job_id}',
                            headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['request']['owner_id'], 'alice-id')
        self.assertNotIn('confirm', r.json()['request'])
        for uid in ('bob-id', 'carol-id'):
            r = self.client.get(f'/api/v1/dev/jobs/{job_id}',
                                headers=self._headers(uid))
            self.assertEqual(r.status_code, 404, (uid, r.text))
        self._wait_terminal(job_id)

    def _wait_terminal(self, job_id):
        for _ in range(600):
            r = self.client.get(f'/api/v1/dev/jobs/{job_id}',
                                headers=self._headers())
            if r.json()['status'] not in ('queued', 'running'):
                return r.json()
            time.sleep(0.05)
        self.fail('job did not finish: ' + job_id)

    # --- 他人のジョブは全経路404、本人のみ可 ---

    def test_others_job_404_on_all_routes(self):
        for job_id in (self.bob_job, self.unowned_job, 'f' * 32):
            routes = [
                ('GET', f'/api/v1/dev/jobs/{job_id}', None),
                ('GET', f'/api/v1/dev/jobs/{job_id}/events', None),
                ('GET', f'/api/v1/dev/jobs/{job_id}/diff', None),
                ('POST', f'/api/v1/dev/jobs/{job_id}/source',
                 {'file': 'a.py'}),
                ('POST', f'/api/v1/dev/jobs/{job_id}/retry',
                 {'confirm': True}),
                ('POST', f'/api/v1/dev/jobs/{job_id}/reject',
                 {'reason': 'x'}),
                ('DELETE', f'/api/v1/dev/jobs/{job_id}', None),
            ]
            for method, path, body in routes:
                r = self.client.request(method, path,
                                        headers=self._headers(), json=body)
                self.assertEqual(r.status_code, 404,
                                 (method, path, r.text))
        # 本人のジョブは参照できる。
        r = self.client.get(f'/api/v1/dev/jobs/{self.alice_job}',
                            headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)

    def test_retry_requires_confirm_and_forbids_auto_promote(self):
        path = f'/api/v1/dev/jobs/{self.alice_job}/retry'
        for body, expected in (({}, 400), ({'confirm': 'true'}, 400),
                               ({'confirm': True, 'auto_promote': True},
                                403),
                               ({'confirm': True, 'remote': {'x': 1}}, 403)):
            r = self.client.post(path, headers=self._headers(), json=body)
            self.assertEqual(r.status_code, expected, (body, r.text))

    def test_list_jobs_shows_only_own(self):
        r = self.client.get('/api/v1/dev/jobs', headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        ids = [row['id'] for row in r.json()]
        self.assertIn(self.alice_job, ids)
        self.assertNotIn(self.bob_job, ids)
        self.assertNotIn(self.unowned_job, ids)
        r = self.client.get('/api/v1/dev/jobs',
                            headers=self._headers('carol-id'))
        self.assertEqual(r.json(), [])

    def test_list_jobs_own_not_pushed_out_by_others(self):
        # 他人の新しいジョブが100件超あっても、本人の古いジョブが
        # 一覧から押し出されない（本人条件はLIMIT前に効く）。
        older_own = self._seed_job('alice-id', created=0.5)
        for i in range(105):
            self._seed_job('bob-id', created=100.0 + i)
        r = self.client.get('/api/v1/dev/jobs',
                            headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        ids = [row['id'] for row in r.json()]
        self.assertIn(self.alice_job, ids)
        self.assertIn(older_own, ids)
        self.assertNotIn(self.bob_job, ids)
        # offset も本人一覧の中で効く（新しい順の2件目）。
        r = self.client.get('/api/v1/dev/jobs?limit=1&offset=1',
                            headers=self._headers())
        self.assertEqual([row['id'] for row in r.json()], [older_own])

    # --- 共有保守資格は従来どおり（対照） ---

    def test_shared_credential_keeps_legacy_access(self):
        shared = self._headers(uid='none', kind='api_key', role='admin')
        r = self.client.get('/api/v1/dev/workspaces/b/files',
                            headers=shared)
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.get(f'/api/v1/dev/jobs/{self.bob_job}',
                            headers=shared)
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.get('/api/v1/dev/jobs', headers=shared)
        ids = [row['id'] for row in r.json()]
        self.assertIn(self.alice_job, ids)
        self.assertIn(self.bob_job, ids)


if __name__ == '__main__':
    unittest.main()
