"""Codex 指摘（認証まわり）の回帰テスト。

対象:
14. /assets/* の asset/media がクエリパラメータ化して任意ファイルを読める
6.  agent-token 認証が protect の Studio API キー要求に阻まれる
8.  /remote ダッシュボードがブラウザ認証に接続されていない
3.  外部ワークスペース .env の個別値が secret として扱われない
19. 空キュー polling で agent liveness (last_seen_at) が更新されない

fastapi が無い環境では HTTP 経由のテストだけ skip し、単体で検証できる
もの（.env 秘匿・liveness・ソース上の不変条件）はそのまま実行する。
"""
import ast
import importlib.util
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.static_text import read_static

SRC = Path(__file__).parents[1]

try:
    import fastapi  # noqa: F401
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


class EnvSecretTest(unittest.TestCase):
    """指摘3: .env の個別値が secret として秘匿・拒否対象になる。"""

    def _tools(self, env_text, extra_files=()):
        from studio.git_tools import GitTools
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env_file = root / '.env'
        env_file.write_text(env_text, encoding='utf-8')
        files = [env_file]
        for name, text in extra_files:
            p = root / name
            p.write_text(text, encoding='utf-8')
            files.append(p)
        return GitTools(root, {}, lambda: files)

    def test_individual_env_values_are_secrets(self):
        g = self._tools(
            '# comment\n'
            'API_KEY=alpha-secret-value-0123456789\n'
            'export DB_PASSWORD="bravo-secret-value-0123456789" # trailing\n'
            "TOKEN='charlie-secret-value-0123456789'\n"
            'PLAIN=delta-secret-value-0123456789 # comment\n'
            'SHORT=abc123\n'
            'EMPTY=\n')
        secrets = g.secrets()
        for value in ('alpha-secret-value-0123456789',
                      'bravo-secret-value-0123456789',
                      'charlie-secret-value-0123456789',
                      'delta-secret-value-0123456789'):
            self.assertIn(value, secrets)
            # 単独で現れても伏せられる（ファイル全体一致に依存しない）。
            self.assertEqual(g.redact('leak: ' + value), 'leak: <redacted>')
        # 短すぎる値・キー名そのものは通常文字列を壊すため対象外。
        self.assertNotIn('abc123', secrets)
        self.assertNotIn('API_KEY', secrets)

    def test_non_env_secret_file_still_whole_value(self):
        g = self._tools('A=alpha-secret-value-0123456789\n',
                        extra_files=[('api-key.txt',
                                      'echo-secret-value-0123456789\n')])
        self.assertIn('echo-secret-value-0123456789', g.secrets())
        self.assertIn('alpha-secret-value-0123456789', g.secrets())


class AgentLivenessTest(unittest.TestCase):
    """指摘19: 空キュー polling でも last_seen_at / online が更新される。"""

    def test_empty_poll_updates_liveness(self):
        from studio.agent_server import AgentServer
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        clock = [1_700_000_000.0]
        server = AgentServer(Path(tmp.name) / 'agents.sqlite3',
                             lease_seconds=60, now_fn=lambda: clock[0])
        self.addCleanup(server.close)
        reg = server.register_agent('poll-pc')
        listed = server.list_agents()[0]
        self.assertFalse(listed['online'])
        self.assertIsNone(listed['last_seen_at'])

        # ジョブが無い polling でも生存が記録される。
        self.assertIsNone(server.next_job(reg['agent_id'],
                                          agent_version='1.2.3'))
        listed = server.list_agents()[0]
        self.assertTrue(listed['online'])
        self.assertEqual(listed['last_seen_at'], clock[0])
        self.assertEqual(listed['agent_version'], '1.2.3')

        # online 閾値（lease の2倍）を超えても、次の polling で戻る。
        clock[0] += 1000
        self.assertFalse(server.list_agents()[0]['online'])
        self.assertIsNone(server.next_job(reg['agent_id']))
        listed = server.list_agents()[0]
        self.assertTrue(listed['online'])
        self.assertEqual(listed['last_seen_at'], clock[0])


class SourceInvariantTest(unittest.TestCase):
    """fastapi 不在でも守れる不変条件（指摘14/6/8 の形の確認）。"""

    def test_asset_handler_takes_no_parameters(self):
        # 引数があると FastAPI がクエリパラメータとして公開してしまう。
        tree = ast.parse((SRC / 'studio' / 'chats_api.py')
                         .read_text(encoding='utf-8'))
        serves = [n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == '_serve']
        self.assertEqual(len(serves), 1)
        self.assertEqual(serves[0].args.args, [])
        self.assertEqual(serves[0].args.kwonlyargs, [])

    def test_remote_js_attaches_stored_key_and_prompts_on_401(self):
        js = read_static('remote.js')
        self.assertIn('Authorization: "Bearer " + apiKey', js)
        self.assertIn('localai_key', js)
        self.assertIn('res.status === 401', js)
        # localhost 限定だと LAN/VPN 直接アクセスでキーが付かない。
        self.assertNotIn('location.hostname', js)


@unittest.skipUnless(HAS_FASTAPI, 'fastapi not installed')
class HttpAuthTest(unittest.TestCase):
    """指摘14/6/8/19 を実 HTTP 経路で確認する（app.py を一時領域で起動）。"""

    STUDIO_KEY = 'studio-key-for-test-0123456789'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        shutil.copy2(SRC / 'app.py', self.base / 'app.py')
        config = json.loads((SRC / 'config.json').read_text(encoding='utf-8'))
        remote = (config.setdefault('development', {})
                  .setdefault('remote', {}))
        remote['agent'] = {'enabled': True, 'lease_seconds': 60,
                           'db_path': str(self.base / 'agents.sqlite3')}
        (self.base / 'config.json').write_text(
            json.dumps(config), encoding='utf-8')
        (self.base / 'api-key.txt').write_text(self.STUDIO_KEY,
                                               encoding='utf-8')
        static = self.base / 'static'
        static.mkdir()
        for name in ('index.html', 'index.css', 'index-highlight.css',
                     'index-core.js', 'index-history.js', 'index-run.js',
                     'index-ui.js', 'index-render.js', 'index-handlers.js',
                     'tex-svg.js', 'dev.html', 'remote.html', 'remote.css',
                     'remote.js', 'remote-settings.js'):
            (static / name).write_text('shell:' + name, encoding='utf-8')
        spec = importlib.util.spec_from_file_location(
            'codex_auth_test_' + str(time.time_ns()), self.base / 'app.py')
        self.m = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.m
        spec.loader.exec_module(self.m)
        self.c = TestClient(self.m.app, client=('127.0.0.1', 12345),
                            raise_server_exceptions=False)
        self.c.__enter__()
        self.addCleanup(self.c.__exit__, None, None, None)
        self.auth = {'Authorization': 'Bearer ' + self.STUDIO_KEY}

    def test_asset_query_cannot_escape_static(self):
        # 指摘14: 無認証のクエリ上書きで api-key.txt を読めない。
        for query in ('?asset=../api-key.txt',
                      '?asset=../api-key.txt&media=text/plain',
                      '?media=text/plain'):
            r = self.c.get('/assets/index.css' + query)
            self.assertEqual(r.status_code, 200, query)
            self.assertEqual(r.text, 'shell:index.css', query)
            self.assertNotIn(self.STUDIO_KEY, r.text)

    def test_remote_shell_public_but_api_requires_key(self):
        # 指摘8: 殻は無認証で届き、API は Bearer キー必須のまま。
        for path in ('/remote', '/static/remote.css', '/static/remote.js',
                     '/static/remote-settings.js'):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
        self.assertEqual(self.c.get('/api/v1/remote/status').status_code,
                         401)
        r = self.c.get('/api/v1/remote/status', headers=self.auth)
        self.assertEqual(r.status_code, 200, r.text)

    def test_agent_token_polling_and_narrow_exemption(self):
        # 指摘6: agent token だけで polling 面を通り、他は免除されない。
        r = self.c.post('/api/v1/remote/agents', headers=self.auth,
                        json={'name': 'poll-pc', 'confirm': True})
        self.assertEqual(r.status_code, 201, r.text)
        agent_id, token = r.json()['agent_id'], r.json()['token']
        agent_auth = {'Authorization': 'Bearer ' + token,
                      'X-Agent-Id': agent_id}

        # 空キュー polling が agent token だけで成功する（指摘19も兼ねる）。
        r = self.c.post('/api/v1/agent/poll', headers=agent_auth,
                        json={'wait_seconds': 0, 'agent_version': '9.9.9'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()['job'])
        r = self.c.post('/api/v1/agent/heartbeat', headers=agent_auth,
                        json={})
        self.assertEqual(r.status_code, 200, r.text)

        # 誤った agent token はハンドラ側認証で 403（無認証にはならない）。
        bad = {'Authorization': 'Bearer wrong-token', 'X-Agent-Id': agent_id}
        r = self.c.post('/api/v1/agent/poll', headers=bad, json={})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.c.post('/api/v1/agent/poll',
                                     json={}).status_code, 403)

        # 免除は狭い: 管理面・派生経路・GET は Studio キー必須のまま。
        self.assertEqual(
            self.c.post('/api/v1/remote/agent/jobs', headers=agent_auth,
                        json={'agent_id': agent_id,
                              'operation': 'probe'}).status_code, 401)
        self.assertEqual(
            self.c.post('/api/v1/agent/poll/extra', headers=agent_auth,
                        json={}).status_code, 401)
        self.assertEqual(
            self.c.get('/api/v1/agent/poll',
                       headers=agent_auth).status_code, 401)

        # 空キュー polling 後は online として見える（指摘19）。
        r = self.c.get('/api/v1/remote/settings', headers=self.auth)
        self.assertEqual(r.status_code, 200, r.text)
        agents = {a['agent_id']: a for a in r.json()['agents']}
        self.assertTrue(agents[agent_id]['online'])
        self.assertEqual(agents[agent_id]['agent_version'], '9.9.9')


if __name__ == '__main__':
    unittest.main()
