# -*- coding: utf-8 -*-
"""モデル更新確認・ワンクリック更新（担当F）の回帰テスト。

モック Ollama API（/api/tags・/api/ps・/api/pull・/api/generate）と
モックレジストリ（manifest digest）で、更新有無判定・進捗・失敗時の
旧モデル状態・使用中拒否・認可分類を確認する。実モデルへの pull は
一切行わない。
"""
import asyncio
import hashlib
import json
import unittest
from pathlib import Path

import httpx

from mcp_gateway import web_api_allowed
from studio import user_auth
from tests.static_text import read_static
from studio.model_updates import (ModelUpdateError, ModelUpdateService,
                                  parse_model_ref)
from studio.model_updates_api import parse_status_params, parse_update_body

OLD = 'a' * 64
NEW = 'b' * 64
CONFIG = {
    'models': {'qwen': 'qwen3.5:9b', 'gemma': 'gemma4:12b',
               'mellum': 'mellum-local:latest'},
    'thinking_models': ['qwen', 'gemma'],
    'development': {'remote': {'config_allowed_networks': ['localhost']}},
}
URLS = {'qwen': 'http://127.0.0.1:11435',
        'gemma': 'http://127.0.0.1:11434',
        'mellum': 'http://127.0.0.1:11434'}


class FakeServers:
    def url_for(self, alias):
        return URLS[alias]

    async def make_room(self, client, alias):
        return {'remaining': [], 'unload_request_errors': []}


class MockOllama:
    """状態を持つモック。pull で digest が OLD -> NEW へ変わる。"""

    def __init__(self):
        self.local = {  # canonical -> digest
            'qwen3.5:9b': OLD,
            'gemma4:12b': NEW,
            'mellum-local:latest': OLD,
        }
        self.loaded = ['qwen3.5:9b']
        self.registry = {'qwen3.5:9b': NEW, 'gemma4:12b': NEW}
        self.pull_error = None
        self.generate_error = None
        self.ollama_down = False
        self.calls = []
        self.gpu_lock = None
        self.locked_during_pull = None

    def handler(self, request):
        host = request.url.host
        path = request.url.path
        self.calls.append((host, request.method, path))
        if host == 'registry.ollama.ai':
            # /v2/library/<model>/manifests/<tag>
            parts = path.split('/')
            canonical = f'{parts[3]}:{parts[5]}'
            digest = self.registry.get(canonical)
            if digest is None:
                return httpx.Response(404, json={'errors': []})
            return httpx.Response(
                200, content=b'{}',
                headers={'docker-content-digest': 'sha256:' + digest})
        if self.ollama_down:
            raise httpx.ConnectError('down')
        if path == '/api/tags':
            return httpx.Response(200, json={'models': [
                {'name': name, 'model': name, 'digest': digest,
                 'size': 1234, 'modified_at': '2026-12-17T00:00:00Z',
                 'details': {'parameter_size': '9B',
                             'quantization_level': 'Q4_K_M'}}
                for name, digest in self.local.items()]})
        if path == '/api/ps':
            return httpx.Response(200, json={'models': [
                {'name': name} for name in self.loaded]})
        if path == '/api/pull':
            if self.gpu_lock is not None:
                self.locked_during_pull = self.gpu_lock.locked()
            body = json.loads(request.content)
            name = body['model']
            canonical = parse_model_ref(name)['canonical']
            if self.pull_error:
                frames = [{'status': 'pulling manifest'},
                          {'error': self.pull_error}]
            else:
                self.local[canonical] = NEW
                frames = [
                    {'status': 'pulling manifest'},
                    {'status': 'pulling abc', 'digest': 'sha256:' + 'c' * 64,
                     'total': 100, 'completed': 40},
                    {'status': 'pulling abc', 'digest': 'sha256:' + 'c' * 64,
                     'total': 100, 'completed': 100},
                    {'status': 'verifying sha256 digest'},
                    {'status': 'success'},
                ]
            return httpx.Response(
                200, content=''.join(json.dumps(f) + '\n' for f in frames),
                headers={'content-type': 'application/x-ndjson'})
        if path == '/api/generate':
            if self.generate_error:
                return httpx.Response(500, text=self.generate_error)
            return httpx.Response(200, json={
                'response': 'OK', 'done': True, 'done_reason': 'stop'})
        return httpx.Response(404)

    def service(self, gpu_lock=None, active_counts=None):
        mock = self
        return ModelUpdateService(
            CONFIG, FakeServers(), gpu_lock=gpu_lock,
            active_counts=active_counts,
            client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(mock.handler)))


def run(coro):
    return asyncio.run(coro)


async def collect(service, alias):
    service.reserve(alias)
    return [event async for event in service.run_update(alias)]


class ParseRefTests(unittest.TestCase):
    def test_valid_forms(self):
        self.assertEqual(parse_model_ref('qwen3.5:9b')['canonical'],
                         'qwen3.5:9b')
        self.assertEqual(parse_model_ref('model')['canonical'],
                         'model:latest')
        ref = parse_model_ref('user/model:v1')
        self.assertEqual((ref['namespace'], ref['canonical']),
                         ('user', 'user/model:v1'))

    def test_hugging_face_names_are_supported(self):
        # 配布 config の mellum は、最初からこの形の名前になっている。
        ref = parse_model_ref('hf.co/Org/Some-Model-GGUF:Q4_K_M')
        self.assertEqual(
            (ref['host'], ref['namespace'], ref['model'], ref['tag']),
            ('hf.co', 'Org', 'Some-Model-GGUF', 'Q4_K_M'))
        self.assertEqual(ref['canonical'], 'hf.co/Org/Some-Model-GGUF:Q4_K_M')
        config = json.loads((Path(__file__).parents[1] / 'config.json')
                            .read_text(encoding='utf-8-sig'))
        for name in config['models'].values():
            parse_model_ref(name)

    def test_unknown_source_says_what_is_unsupported(self):
        with self.assertRaisesRegex(ModelUpdateError,
                                    'registry.example.com の更新確認には対応'):
            parse_model_ref('registry.example.com/org/model:v1')

    def test_invalid_forms_rejected(self):
        for name in ('', 'a/b/c', 'host:11434/model', 'model@sha256:abc',
                     'https://example.com/model', '../model', 'mo del',
                     'model:tag:extra', '/model', 'model/'):
            with self.assertRaises(ModelUpdateError, msg=name):
                parse_model_ref(name)


class StatusTests(unittest.TestCase):
    def test_status_without_check_does_not_call_registry(self):
        mock = MockOllama()
        result = run(mock.service().status(check=False))
        self.assertFalse(result['checked'])
        qwen = result['models'][0]
        self.assertEqual(qwen['alias'], 'qwen')
        self.assertTrue(qwen['installed'])
        self.assertEqual(qwen['local_digest'], OLD)
        self.assertTrue(qwen['loaded'])
        self.assertIsNone(qwen['update_available'])
        self.assertFalse([c for c in mock.calls
                          if c[0] == 'registry.ollama.ai'])

    def test_status_check_detects_update_latest_and_missing_registry(self):
        mock = MockOllama()
        result = run(mock.service().status(check=True))
        by_alias = {m['alias']: m for m in result['models']}
        self.assertTrue(by_alias['qwen']['update_available'])
        self.assertEqual(by_alias['qwen']['registry_digest'], NEW)
        self.assertFalse(by_alias['gemma']['update_available'])
        # レジストリに無いローカルモデルは最新とも更新ありとも言わない。
        self.assertIsNone(by_alias['mellum']['update_available'])
        self.assertIn('レジストリにこのモデルがありません',
                      by_alias['mellum']['check_error'])

    def test_status_not_installed_is_update_available(self):
        mock = MockOllama()
        del mock.local['qwen3.5:9b']
        result = run(mock.service().status(check=True))
        qwen = result['models'][0]
        self.assertFalse(qwen['installed'])
        self.assertTrue(qwen['update_available'])

    def test_status_of_hugging_face_model_uses_manifest_hash(self):
        # Hugging Face は digest のヘッダを返さない。本文の sha256 が
        # Ollama のローカル digest と同じ値になる（実機で確認）。
        body = b'{"schemaVersion":2}'
        name = 'hf.co/Org/M-GGUF:Q4_K_M'
        mock = MockOllama()
        mock.local[name] = hashlib.sha256(body).hexdigest()
        original = mock.handler

        def handler(request):
            if request.url.host == 'hf.co':
                # 本物は転送だけを返す。ここへ問い合わせると確認失敗になる。
                return httpx.Response(307, headers={
                    'Location': 'https://huggingface.co' + request.url.path})
            if request.url.host == 'huggingface.co':
                self.assertEqual(request.url.path,
                                 '/v2/Org/M-GGUF/manifests/Q4_K_M')
                return httpx.Response(200, content=body)
            return original(request)
        mock.handler = handler
        service = mock.service()
        service.config = {**CONFIG, 'models': {'mellum': name}}
        entry = run(service.status(check=True))['models'][0]
        self.assertIsNone(entry['error'])
        self.assertIsNone(entry['check_error'])
        self.assertTrue(entry['installed'])
        self.assertIs(entry['update_available'], False)
        body = b'{"schemaVersion":2,"new":1}'
        entry = run(service.status(check=True))['models'][0]
        self.assertIs(entry['update_available'], True)

    def test_status_ollama_down_is_per_model_error_not_crash(self):
        mock = MockOllama()
        mock.ollama_down = True
        result = run(mock.service().status(check=True))
        for entry in result['models']:
            self.assertIsNone(entry['installed'])
            self.assertIn('モデル一覧取得', entry['error'])


class ReserveTests(unittest.TestCase):
    def test_unknown_alias_and_direct_model_name_rejected(self):
        service = MockOllama().service()
        with self.assertRaises(ModelUpdateError) as ctx:
            service.reserve('qwen3.5:9b')
        self.assertEqual(ctx.exception.status, 404)
        self.assertIn('定義されていない', str(ctx.exception))

    def test_gpu_busy_and_active_jobs_refuse_with_reason(self):
        async def go():
            lock = asyncio.Lock()
            await lock.acquire()
            service = MockOllama().service(gpu_lock=lock)
            with self.assertRaises(ModelUpdateError) as ctx:
                service.reserve('qwen')
            self.assertEqual(ctx.exception.status, 409)
            self.assertIn('実行中', str(ctx.exception))
            lock.release()
            service = MockOllama().service(
                active_counts=lambda: (2, 1))
            with self.assertRaises(ModelUpdateError) as ctx:
                service.reserve('qwen')
            self.assertIn('開発ジョブ 2 件', str(ctx.exception))
        run(go())

    def test_double_reserve_refused(self):
        service = MockOllama().service()
        service.reserve('qwen')
        with self.assertRaises(ModelUpdateError) as ctx:
            service.reserve('gemma')
        self.assertIn('更新中', str(ctx.exception))


class UpdateTests(unittest.TestCase):
    def test_update_progress_verify_and_gpu_lock_held(self):
        async def go():
            mock = MockOllama()
            lock = asyncio.Lock()
            mock.gpu_lock = lock
            service = mock.service(gpu_lock=lock)
            events = await collect(service, 'qwen')
            self.assertTrue(mock.locked_during_pull)
            self.assertFalse(lock.locked())
            return events
        events = run(go())
        progress = [e for e in events if e['type'] == 'progress']
        self.assertIn(40.0, [e['percent'] for e in progress])
        self.assertIn(100.0, [e['percent'] for e in progress])
        done = events[-1]
        self.assertEqual(done['type'], 'done')
        self.assertTrue(done['ok'])
        self.assertTrue(done['updated'])
        self.assertEqual(done['old_digest'], OLD)
        self.assertEqual(done['new_digest'], NEW)
        self.assertEqual(done['verify']['response'], 'OK')

    def test_pull_failure_reports_error_and_old_model_usable(self):
        mock = MockOllama()
        mock.pull_error = 'manifest unknown'
        events = run(collect(mock.service(), 'qwen'))
        last = events[-1]
        self.assertEqual(last['type'], 'error')
        self.assertIn('manifest unknown', last['error'])
        self.assertTrue(last['old_usable'])
        self.assertIn('旧モデルはそのまま使える', last['message'])
        self.assertEqual(mock.local['qwen3.5:9b'], OLD)

    def test_verify_failure_after_digest_change_old_not_usable(self):
        mock = MockOllama()
        mock.generate_error = 'model failed to load'
        events = run(collect(mock.service(), 'qwen'))
        done = events[-1]
        self.assertEqual(done['type'], 'done')
        self.assertFalse(done['ok'])
        self.assertIn('model failed to load', done['error'])
        self.assertFalse(done['old_usable'])
        self.assertIn('旧 digest のモデルはこのタグでは使えません',
                      done['message'])

    def test_update_refused_while_generation_running(self):
        async def go():
            lock = asyncio.Lock()
            await lock.acquire()
            service = MockOllama().service(gpu_lock=lock)
            # reserve 時点で拒否される（ストリーム開始前）。
            with self.assertRaises(ModelUpdateError):
                service.reserve('qwen')
            lock.release()
        run(go())


class ApiContractTests(unittest.TestCase):
    def test_body_requires_confirm_and_alias_only(self):
        self.assertEqual(
            parse_update_body({'alias': 'qwen', 'confirm': True}), 'qwen')
        for body in ({'alias': 'qwen'},
                     {'alias': 'qwen', 'confirm': False},
                     {'model': 'qwen3.5:9b', 'confirm': True},
                     {'alias': 'qwen', 'confirm': True, 'url': 'x'},
                     'qwen'):
            with self.assertRaises(ModelUpdateError, msg=str(body)):
                parse_update_body(body)

    def test_status_params(self):
        self.assertFalse(parse_status_params({}))
        self.assertTrue(parse_status_params({'check': '1'}))
        with self.assertRaises(ModelUpdateError):
            parse_status_params({'check': 'yes'})
        with self.assertRaises(ModelUpdateError):
            parse_status_params({'model': 'qwen'})

    def test_routes_are_settings_category_admin_only(self):
        for path in ('/api/v1/admin/models/status',
                     '/api/v1/admin/models/update'):
            self.assertEqual(user_auth.required_category(path), 'settings')
            self.assertTrue(user_auth.role_allows('admin', path))
            self.assertFalse(user_auth.role_allows('operator', path))
            self.assertFalse(user_auth.role_allows('chat', path))
            principal = {'kind': 'user', 'role': 'admin', 'user_id': 'u1'}
            self.assertIsNone(
                user_auth.stage1_denial(principal, 'POST', path))

    def test_remote_ui_panel_contract(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / 'static' / 'remote.html').read_text(encoding='utf-8')
        js = read_static('remote.js')
        self.assertIn('data-panel="models"', html)
        self.assertIn('id="models"', html)
        for element_id in ('models-reload', 'models-check', 'models-list',
                           'models-result', 'models-progress',
                           'models-progress-bar'):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn('/api/v1/admin/models/status', js)
        self.assertIn('/api/v1/admin/models/update', js)
        # モデル名・digest 等は必ずエスケープしてから innerHTML へ入れる。
        self.assertIn('htmlText(m.model)', js)
        # 一覧取得・更新確認の二重実行と古い応答の上書きを防ぎ、
        # 更新中は一覧を差し替えない。
        self.assertIn('let modelsLoadTicket = 0;', js)
        self.assertIn('if (modelsUpdating || modelsLoading) return null;', js)
        self.assertIn('if (ticket !== modelsLoadTicket) return null;', js)
        self.assertIn('aria-busy', js)
        # 要約（更新あり/最新/確認失敗/未確認）と表の見出し・caption。
        self.assertIn('function modelsSummary(models)', js)
        self.assertIn('更新確認が終わりました。', js)
        self.assertIn("scope='col'", js)
        self.assertIn('<caption>config定義済みモデルの更新状態</caption>', js)
        self.assertIn('aria-label="モデル更新の進捗"', html)
        # 更新後は先に更新中を解いてから再取得し、ボタンが無効のまま
        # 残らない。再取得失敗は握り潰さず結果へ追記する（タスクAA）。
        # 失敗時も理由なく止めたボタンは戻す。
        self.assertIn('modelsUpdating = false;\n    try {\n      await loadModels(true);', js)
        self.assertIn('モデル一覧を再読み込みできませんでした: ', js)
        self.assertIn('[data-model-update]:not([title])', js)
        # 壊れた進捗行は成否不明として digest 確認へ誘導し、動作確認
        # 応答が欠けても成功を失敗表示にしない（タスクBM）。
        self.assertIn('更新応答を読み取れませんでした。', js)
        self.assertIn('finalEvent.verify?.response', js)
        self.assertNotIn('finalEvent.verify.response', js)
        # 中継経由でも画面が使えるよう、ゲートウェイ許可リストへ
        # admin/models だけ狭く通す（admin配下全体は開けない）。
        self.assertTrue(web_api_allowed('/api/v1/admin/models/status'))
        self.assertFalse(web_api_allowed('/api/v1/admin/unlisted'))


if __name__ == '__main__':
    unittest.main()
