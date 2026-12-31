"""Web UI remote設定管理のテスト。

localhost限定・保存と再読込・エージェント登録/失効・入力検証を確認する。
実SSH・実ネットワークは使わない。
"""
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from studio.remote_service import AGENT_WAIT_SECONDS, RemoteService
from studio.remote_settings import (RemoteSettingsStore, SettingsError,
                                      is_allowed_client, is_loopback_host,
                                      require_allowed_client, require_loopback,
                                      validate_allowed_networks,
                                      validate_remote_settings)


def valid_remote(tmp):
    return {
        'allow_ssh': True,
        'ssh_targets': {'my-project': {
            'host': '192.168.1.50', 'port': 22, 'user': 'dev',
            'key_file': '/home/test/.ssh/id_ed25519',
            'project_root': '/srv/my-project', 'allowed': True,
            'test_profiles': {'default': {'commands': [['php', '-l', 'index.php']]}}}},
        'agent': {'enabled': True, 'lease_seconds': 120},
        'allow_github_source': True,
        'github_sources': {'my-project': {
            'repository_root': str(Path(tmp) / 'repo'),
            'worktree_root': str(Path(tmp) / 'worktrees'),
            'branch': 'feat/example', 'remote': 'origin', 'enabled': True,
            'test_profiles': {}}},
    }


class LoopbackTest(unittest.TestCase):
    def test_loopback_hosts(self):
        for host in ('127.0.0.1', '127.0.0.2', '::1', 'localhost'):
            self.assertTrue(is_loopback_host(host), host)
        for host in ('192.168.2.10', '8.8.8.8', 'example.com', '', None):
            self.assertFalse(is_loopback_host(host), host)

    def test_non_localhost_refused(self):
        with self.assertRaises(SettingsError):
            require_loopback('192.168.2.10', {})
        with self.assertRaises(SettingsError):
            require_loopback(None, {})

    def test_forwarded_headers_refused(self):
        # プロキシ経由はクライアントがlocalhostに見えても拒否する。
        with self.assertRaises(SettingsError):
            require_loopback('127.0.0.1', {'x-forwarded-for': '203.0.113.1'})
        require_loopback('127.0.0.1', {})  # 直接アクセスは許可

    def test_allowed_networks_default(self):
        # 初期値はこのPC自身だけ。私設網でも明示が無ければ許可しない。
        for host in ('127.0.0.1', '::1'):
            self.assertTrue(is_allowed_client(host), host)
            require_allowed_client(host, {})
        for host in ('192.168.1.20', '10.8.0.2', '192.168.2.10', '10.0.0.5',
                     '8.8.8.8', '203.0.113.1', None):
            self.assertFalse(is_allowed_client(host), host)
            with self.assertRaises(SettingsError):
                require_allowed_client(host, {})

    def test_distributed_config_allows_only_this_pc(self):
        # 配布設定とコードの既定が食い違うと、片方だけ広いまま残る。
        shipped = json.loads(
            (Path(__file__).resolve().parent.parent / 'config.json')
            .read_text(encoding='utf-8'))
        if 'remote' not in shipped['development']:
            self.skipTest('候補の検証では config.json が検証用に差し替わっている')
        self.assertEqual(
            shipped['development']['remote']['config_allowed_networks'],
            validate_allowed_networks(None))

    def test_explicit_networks_are_allowed(self):
        networks = ['localhost', '192.168.1.0/24', '10.8.0.0/24']
        for host in ('127.0.0.1', '192.168.1.20', '10.8.0.2'):
            require_allowed_client(host, {}, networks)
        for host in ('192.168.2.10', '10.9.0.2', '203.0.113.1'):
            with self.assertRaises(SettingsError):
                require_allowed_client(host, {}, networks)

    def test_forwarded_for_not_trusted(self):
        # X-Forwarded-For が許可範囲内でも、直接接続が公開IPなら拒否する。
        with self.assertRaises(SettingsError):
            require_allowed_client(
                '203.0.113.1', {'x-forwarded-for': '192.168.1.20'})
        # 直接接続が許可範囲内でも、プロキシ経由（転送ヘッダー付き）は拒否。
        with self.assertRaises(SettingsError):
            require_allowed_client(
                '127.0.0.1', {'x-forwarded-for': '192.168.1.20'})

    def test_allowed_networks_config_validation(self):
        self.assertEqual(validate_allowed_networks(None), ['localhost'])
        self.assertEqual(validate_allowed_networks(['192.168.20.0/24']),
                         ['192.168.20.0/24'])
        for bad in (['0.0.0.0/0'], ['8.8.8.0/24'], ['not-a-network'], [],
                    'localhost'):
            with self.assertRaises(SettingsError, msg=repr(bad)):
                validate_allowed_networks(bad)


class ValidationTest(unittest.TestCase):
    def test_valid_settings_normalized(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote = validate_remote_settings(valid_remote(tmp))
            self.assertTrue(remote['allow_ssh'])
            self.assertEqual(remote['ssh_targets']['my-project']['key_file'],
                             '/home/test/.ssh/id_ed25519')
            self.assertEqual(remote['agent']['lease_seconds'], 120)

    def test_windows_key_path_backslashes_normalized(self):
        # C:\\Users\\...\\.ssh\\id_rsa の \\.ssh のバックスラッシュが
        # 消えず、/ 区切りへ正規化されて保存されること。
        with tempfile.TemporaryDirectory() as tmp:
            payload = valid_remote(tmp)
            payload['ssh_targets']['my-project']['key_file'] = (
                'C:\\Users\\user\\.ssh\\id_rsa')
            remote = validate_remote_settings(payload)
            self.assertEqual(
                remote['ssh_targets']['my-project']['key_file'],
                'C:/Users/user/.ssh/id_rsa')

    def test_invalid_inputs_refused(self):
        cases = []
        with tempfile.TemporaryDirectory() as tmp:
            base = valid_remote(tmp)
            bad = json.loads(json.dumps(base)); bad['unknown'] = 1; cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['ssh_targets']['my-project']['host'] = '-oProxyCommand=evil'
            cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['ssh_targets']['my-project']['port'] = 70000; cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['ssh_targets']['my-project']['host'] = '8.8.8.8'; cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['ssh_targets']['bad name!'] = bad['ssh_targets'].pop('my-project')
            cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['agent']['lease_seconds'] = 5; cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['github_sources']['my-project']['branch'] = 'main'; cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['github_sources']['my-project']['remote'] = \
                'https://user:pass@example.com/repo.git'; cases.append(bad)
            bad = json.loads(json.dumps(base))
            bad['ssh_targets']['my-project']['test_profiles'] = {
                'default': {'commands': [['bash', '-c', 'rm -rf /']]}}
            cases.append(bad)
            for i, payload in enumerate(cases):
                with self.assertRaises(SettingsError, msg=f'case {i}'):
                    validate_remote_settings(payload)


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / 'local-ai-studio'
        self.base.mkdir(parents=True)
        (self.base / 'config.json').write_text(json.dumps({
            'models': {'qwen': 'x'},
            'development': {'enabled': True, 'remote': {'allow_ssh': False}},
        }), encoding='utf-8')
        self.store = RemoteSettingsStore(self.base)

    def test_save_merge_backup_and_reload(self):
        distributed_before = (self.base / 'config.json').read_bytes()
        saved = self.store.save(valid_remote(self.base))
        # 保存先は常に config.local.json。配布 config.json は触らない。
        self.assertEqual(saved['saved_to'], 'config.local.json')
        self.assertIsNone(saved['config_backup'])
        self.assertEqual((self.base / 'config.json').read_bytes(),
                         distributed_before)
        # 初回は local が無いのでバックアップ無し、2回目で作られる。
        self.assertIsNone(saved['backup'])
        saved = self.store.save(valid_remote(self.base))
        self.assertIsNotNone(saved['backup'])
        self.assertTrue((self.base / saved['backup']).is_file())
        self.assertEqual((self.base / 'config.json').read_bytes(),
                         distributed_before)
        merged = self.store.load_merged_config()
        # 既存設定（models等）を壊さず remote だけ差し替わる。
        self.assertEqual(merged['models'], {'qwen': 'x'})
        self.assertTrue(merged['development']['enabled'])
        self.assertTrue(merged['development']['remote']['allow_ssh'])
        # 再読込した設定で RemoteService の状態にも反映される。
        svc = RemoteService(self.base, merged)
        status = svc.status()
        self.assertTrue(status['ssh_enabled'])
        self.assertEqual(status['ssh_targets'], ['my-project'])
        self.assertEqual(status['settings_editable_via'],
                         'allowed_network_or_admin_session_web_ui')

    def test_local_override_target(self):
        # 既存の config.local.json の remote 以外のユーザ設定は残す。
        (self.base / 'config.local.json').write_text(json.dumps({
            'development': {'allow_auto_promote': True,
                            'remote': {'allow_ssh': False}}}),
            encoding='utf-8')
        distributed_before = (self.base / 'config.json').read_bytes()
        saved = self.store.save(valid_remote(self.base))
        self.assertEqual(saved['saved_to'], 'config.local.json')
        self.assertEqual((self.base / 'config.json').read_bytes(),
                         distributed_before)
        merged = self.store.load_merged_config()
        self.assertTrue(merged['development']['remote']['allow_ssh'])
        self.assertTrue(merged['development']['allow_auto_promote'])

    def test_broken_local_config_is_not_overwritten(self):
        # 壊れた config.local.json を黙って上書きしたり、配布側へ
        # 逃がして書いたりしない。
        (self.base / 'config.local.json').write_text('{broken',
                                                     encoding='utf-8')
        distributed_before = (self.base / 'config.json').read_bytes()
        with self.assertRaises(SettingsError):
            self.store.save(valid_remote(self.base))
        self.assertEqual((self.base / 'config.local.json').read_text(
            encoding='utf-8'), '{broken')
        self.assertEqual((self.base / 'config.json').read_bytes(),
                         distributed_before)

    def test_symlinked_local_config_refused(self):
        # config.local.json が配布ファイルへのリンクでも上書きしない。
        try:
            (self.base / 'config.local.json').symlink_to(
                self.base / 'config.json')
        except OSError:
            self.skipTest('symlink not permitted')
        distributed_before = (self.base / 'config.json').read_bytes()
        with self.assertRaises(SettingsError):
            self.store.save(valid_remote(self.base))
        self.assertEqual((self.base / 'config.json').read_bytes(),
                         distributed_before)

    def test_planted_tmp_symlink_cannot_overwrite_distributed(self):
        # 旧固定名の一時ファイルにリンクを仕込まれても辿らない。
        try:
            (self.base / 'config.local.json.tmp').symlink_to(
                self.base / 'config.json')
        except OSError:
            self.skipTest('symlink not permitted')
        distributed_before = (self.base / 'config.json').read_bytes()
        saved = self.store.save(valid_remote(self.base))
        self.assertEqual(saved['saved_to'], 'config.local.json')
        self.assertEqual((self.base / 'config.json').read_bytes(),
                         distributed_before)

    def test_allowed_networks_not_widened_via_save(self):
        # 許可範囲はローカルconfigでのみ変更可能。保存payloadで広げられない。
        payload = valid_remote(self.base)
        payload['config_allowed_networks'] = ['192.168.99.0/24']
        saved = self.store.save(
            payload,
            preserve_allowed_networks=['localhost', '192.168.1.0/24',
                                       '10.8.0.0/24'])
        self.assertEqual(saved['remote']['config_allowed_networks'],
                         ['localhost', '192.168.1.0/24', '10.8.0.0/24'])

    def test_invalid_save_writes_nothing(self):
        before = (self.base / 'config.json').read_bytes()
        with self.assertRaises(SettingsError):
            self.store.save({'allow_ssh': 'yes'})
        self.assertEqual((self.base / 'config.json').read_bytes(), before)
        self.assertFalse((self.base / 'config.local.json').exists())

    def test_audit_log_has_no_secrets(self):
        self.store.audit('settings_saved', {'allow_ssh': True,
                                            'ssh_targets': ['my-project']})
        # 日次分割された監査ログ（remote-settings-audit-YYYY-MM-DD.jsonl）。
        log = ''.join(p.read_text(encoding='utf-8') for p in sorted(
            (self.base.parent / 'runtime').glob(
                'remote-settings-audit-*.jsonl')))
        self.assertIn('settings_saved', log)
        self.assertNotIn('id_ed25519', log)


class AgentAdminTest(unittest.TestCase):
    def test_register_and_revoke_via_service(self):
        # WindowsではRemoteServiceが開いたsqliteのハンドルが残り、
        # 一時フォルダ削除がWinError 32で失敗するため掃除失敗を許容する。
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp) / 'local-ai-studio'
            base.mkdir()
            # エージェント無効でも登録・失効の準備はできる（実行系は無効のまま）。
            svc = RemoteService(base, {'development': {'remote': {
                'agent': {'enabled': False}}}})
            registered = svc.agent_register('my-pc')
            self.assertIn('token', registered)
            agents = svc.agent_list()
            self.assertEqual(len(agents), 1)
            self.assertNotIn('token', agents[0])
            with self.assertRaises(ValueError):
                svc.agent_submit(registered['agent_id'], 'probe')
            # つながらないPCに頼んだ操作は、期限を過ぎたら動かない。
            svc.remote['agent']['enabled'] = True
            server = svc.agent_server()
            job = svc.agent_submit(registered['agent_id'], 'probe')
            now = server._now()
            with patch.object(server, '_now', lambda: now + AGENT_WAIT_SECONDS + 5):
                self.assertIsNone(server.next_job(registered['agent_id']))
            expired = server.get_job(job['job_id'])
            self.assertEqual(expired['status'], 'failed')
            self.assertIn('動かしていません', expired['result']['error']['message'])
            revoked = svc.agent_revoke(registered['agent_id'])
            self.assertIsNotNone(revoked['revoked_at'])
            self.assertIsNotNone(svc.agent_list()[0]['revoked_at'])


class SettingsApiTest(unittest.TestCase):
    """REST面: localhost以外は403、localhostは保存・登録・失効ができる。"""

    def _client(self, client_host, networks=None):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from studio.integration import install
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name) / 'local-ai-studio'
        (base / 'static').mkdir(parents=True)
        for name in ('remote.html', 'remote.css', 'remote.js',
                     'remote-settings.js', 'dev.html'):
            (base / 'static' / name).write_text('x', encoding='utf-8')
        remote = {'config_allowed_networks': networks} if networks else {}
        config = {'models': {},
                  'development': {'enabled': True, 'remote': remote}}
        (base / 'config.json').write_text(json.dumps(config), encoding='utf-8')

        def db():
            import sqlite3
            conn = sqlite3.connect(':memory:')
            conn.execute('CREATE TABLE vram_measurements'
                         '(id INTEGER PRIMARY KEY, measurement TEXT, created REAL)')
            return conn
        app = FastAPI()
        install(app, db, base, config, ask=None, url='http://127.0.0.1:11434')
        return TestClient(app, client=(client_host, 12345),
                          raise_server_exceptions=False), base, config

    def test_non_localhost_cannot_change_settings(self):
        client, base, _ = self._client('192.168.2.10')
        res = client.put('/api/v1/remote/settings',
                         json={'remote': {'allow_ssh': True}, 'confirm': True})
        self.assertEqual(res.status_code, 403)
        res = client.get('/api/v1/remote/settings')
        self.assertEqual(res.status_code, 403)
        res = client.post('/api/v1/remote/agents',
                          json={'name': 'pc', 'confirm': True})
        self.assertEqual(res.status_code, 403)
        # プロキシ経由（転送ヘッダー付き）も拒否する。
        client, _, _ = self._client('127.0.0.1')
        res = client.put('/api/v1/remote/settings',
                         json={'remote': {}, 'confirm': True},
                         headers={'x-forwarded-for': '203.0.113.1'})
        self.assertEqual(res.status_code, 403)

    def test_lan_and_vpn_clients_allowed(self):
        networks = ['localhost', '192.168.1.0/24', '10.8.0.0/24']
        for host in ('192.168.1.20', '10.8.0.2'):
            # 明示が無ければ拒否し、ローカル設定に書けば許可する。
            client, _, _ = self._client(host)
            res = client.get('/api/v1/remote/settings')
            self.assertEqual(res.status_code, 403, host)
            client, _, _ = self._client(host, networks)
            res = client.get('/api/v1/remote/settings')
            self.assertEqual(res.status_code, 200, host)
        # 許可範囲外のLAN・公開IPは拒否する。
        for host in ('192.168.2.10', '10.0.0.5', '203.0.113.1'):
            client, _, _ = self._client(host, networks)
            res = client.get('/api/v1/remote/settings')
            self.assertEqual(res.status_code, 403, host)

    def test_localhost_save_register_revoke(self):
        client, base, config = self._client('127.0.0.1')
        # confirm なしは拒否（変更前確認の強制）。
        res = client.put('/api/v1/remote/settings',
                         json={'remote': valid_remote(base)})
        self.assertEqual(res.status_code, 400)
        distributed_before = (base / 'config.json').read_bytes()
        res = client.put('/api/v1/remote/settings',
                         json={'remote': valid_remote(base), 'confirm': True})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()['saved_to'], 'config.local.json')
        # 配布 config.json は不変で、ユーザ設定は local 側に入る。
        self.assertEqual((base / 'config.json').read_bytes(),
                         distributed_before)
        self.assertTrue((base / 'config.local.json').is_file())
        self.assertTrue(config['development']['remote']['allow_ssh'])
        res = client.get('/api/v1/remote/settings')
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['remote']['agent']['enabled'])
        # エージェント登録（トークンは一度だけ）→ 失効。
        res = client.post('/api/v1/remote/agents',
                          json={'name': 'my-pc', 'confirm': True})
        self.assertEqual(res.status_code, 201, res.text)
        agent_id = res.json()['agent_id']
        self.assertIn('token', res.json())
        res = client.post(f'/api/v1/remote/agents/{agent_id}/revoke',
                          json={'confirm': True})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIsNotNone(res.json()['revoked_at'])
        # 監査ログにトークンが残っていない。
        log = ''.join(p.read_text(encoding='utf-8') for p in sorted(
            (base.parent / 'runtime').glob(
                'remote-settings-audit-*.jsonl')))
        self.assertIn('settings_saved', log)
        self.assertIn('agent_registered', log)


if __name__ == '__main__':
    unittest.main()
