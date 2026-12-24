# -*- coding: utf-8 -*-
"""バックアップ管理API・定期実行の回帰テスト（担当Y）。

保存先未指定の明示エラー、状態表示（保持期限・keep_min保護）、
手動作成の二重実行防止、定期実行の起動・失敗時継続、認可分類を
一時ディレクトリで確認する。実機の保存先には一切書かない。
"""
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from studio import backup as backup_core
from studio import backup_api, user_auth
from studio.backup_api import (BackupConfigError, BackupRunningError,
                               BackupService, parse_backup_config,
                               save_backup_settings)
from studio.remote_settings import CONFIG_BACKUPS_KEPT


def _make_base(root):
    base = root / 'app'
    base.mkdir()
    with closing(sqlite3.connect(base / 'chats.sqlite3')) as conn:
        conn.execute('CREATE TABLE chats(id TEXT PRIMARY KEY)')
        conn.commit()
    (base / 'config.json').write_text('{}', encoding='utf-8')
    return base


class BackupConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base = _make_base(self.root)
        self.dest = self.root / 'backups'

    def tearDown(self):
        self.tmp.cleanup()

    def test_unconfigured_is_explicit_error_not_default_dest(self):
        for config in ({}, {'backup': {}}, {'backup': {'destination': '  '}}):
            with self.assertRaises(BackupConfigError) as ctx:
                parse_backup_config(config, self.base)
            self.assertEqual(ctx.exception.code, 'BACKUP_NOT_CONFIGURED')
            self.assertIn('config.local.json', str(ctx.exception))
        # 未指定のまま何も作られていないこと。
        self.assertFalse(self.dest.exists())

    def test_invalid_settings_are_explicit(self):
        cases = [
            {'backup': {'destinaton': str(self.dest)}},          # 打ち間違い
            {'backup': {'destination': 'relative/path'}},        # 相対パス
            {'backup': {'destination': str(self.base / 'bk')}},  # アプリ内
            {'backup': {'destination': str(self.dest),
                        'retention_days': True}},               # bool
            {'backup': {'destination': str(self.dest),
                        'keep_min': 0}},
            {'backup': {'destination': str(self.dest),
                        'schedule_interval_hours': -1}},
            {'backup': 'x'},
        ]
        for config in cases:
            with self.assertRaises(BackupConfigError, msg=str(config)):
                parse_backup_config(config, self.base)

    def test_defaults_and_explicit_values(self):
        settings = parse_backup_config(
            {'backup': {'destination': str(self.dest)}}, self.base)
        self.assertEqual(settings['retention_days'], 14)
        self.assertEqual(settings['keep_min'], 3)
        self.assertEqual(settings['schedule_interval_hours'], 24)
        settings = parse_backup_config(
            {'backup': {'destination': str(self.dest),
                        'schedule_interval_hours': 0}}, self.base)
        self.assertEqual(settings['schedule_interval_hours'], 0)

    def test_settings_are_saved_without_touching_others(self):
        local = self.base / 'config.local.json'
        local.write_text(json.dumps({'keep': {'me': 1}}), encoding='utf-8')
        save_backup_settings(self.base, {
            'destination': str(self.dest), 'max_total_gb': 5})
        data = json.loads(local.read_text(encoding='utf-8'))
        self.assertEqual(data['keep'], {'me': 1})
        settings = parse_backup_config(data, self.base)
        self.assertEqual((settings['max_total_gb'], settings['keep_min']),
                         (5, 3))
        # 一部だけ送っても、ほかの設定は残る。
        save_backup_settings(self.base, {'keep_min': 7})
        data = json.loads(local.read_text(encoding='utf-8'))
        self.assertEqual(data['backup'], {
            'destination': str(self.dest), 'max_total_gb': 5, 'keep_min': 7})

    def test_invalid_settings_are_not_saved(self):
        local = self.base / 'config.local.json'
        before = local.read_bytes() if local.exists() else None
        for payload in (None, [], {'destination': 'relative'},
                        {'destination': str(self.base / 'in')},
                        {'destination': str(self.dest), 'max_total_gb': 0},
                        {'destination': str(self.dest), 'unknown': 1}):
            with self.subTest(payload), self.assertRaises(BackupConfigError):
                save_backup_settings(self.base, payload)
        self.assertEqual(local.read_bytes() if local.exists() else None,
                         before)

    @unittest.skipUnless(os.name == 'nt', 'Windowsの共有フォルダの判定')
    def test_network_share_cannot_be_set_from_the_screen(self):
        share = '\\\\server\\share\\backup'
        with self.assertRaisesRegex(BackupConfigError, '共有フォルダ'):
            save_backup_settings(self.base, {'destination': share})
        # 手元の設定ファイルで指定済みなら、他の項目は画面から変えられる。
        (self.base / 'config.local.json').write_text(json.dumps(
            {'backup': {'destination': share}}), encoding='utf-8')
        for same in (share, share.replace('\\', '/')):
            save_backup_settings(self.base, {'destination': same,
                                             'max_total_gb': 9})

    def test_config_backups_are_limited(self):
        (self.base / 'config.local.json').write_text('{}', encoding='utf-8')
        other = self.base / 'config.local.json.bak-mine'
        other.write_text('x', encoding='utf-8')
        for keep in range(1, CONFIG_BACKUPS_KEPT + 4):
            save_backup_settings(self.base, {
                'destination': str(self.dest), 'keep_min': keep})
        kept = [p for p in self.base.glob('config.local.json.bak-*')
                if p != other]
        self.assertEqual(len(kept), CONFIG_BACKUPS_KEPT)
        # 残るのは新しい方。直前の値が必ず読める。
        values = {json.loads(p.read_text(encoding='utf-8')).get(
            'backup', {}).get('keep_min') for p in kept}
        self.assertIn(CONFIG_BACKUPS_KEPT + 2, values)
        self.assertNotIn(1, values)
        self.assertTrue(other.exists())

    def test_backup_routes_are_settings_category(self):
        # admin ユーザセッションで到達でき、operator/chat には開かない。
        for path in ('/api/v1/admin/backup/status',
                     '/api/v1/admin/backup/create',
                     '/api/v1/admin/backup/settings'):
            self.assertEqual(user_auth.required_category(path), 'settings')
            self.assertTrue(user_auth.role_allows('admin', path))
            self.assertFalse(user_auth.role_allows('operator', path))
            self.assertFalse(user_auth.role_allows('chat', path))
            principal = {'kind': 'user', 'role': 'admin', 'user_id': 'u1'}
            self.assertIsNone(
                user_auth.stage1_denial(principal, 'GET', path))


class BackupServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base = _make_base(self.root)
        self.dest = self.root / 'backups'
        self.config = {'backup': {'destination': str(self.dest),
                                  'retention_days': 14, 'keep_min': 2,
                                  'schedule_interval_hours': 24}}
        self.service = BackupService(self.base, lambda: self.config)

    def tearDown(self):
        self.service.stop()
        self.tmp.cleanup()

    def test_status_unconfigured_shows_reason_and_creates_nothing(self):
        service = BackupService(self.base, lambda: {})
        status = service.status()
        self.assertFalse(status['configured'])
        self.assertEqual(status['code'], 'BACKUP_NOT_CONFIGURED')
        self.assertIn('未指定', status['error'])
        with self.assertRaises(BackupConfigError):
            service.run_once('manual')
        self.assertFalse(self.dest.exists())

    def test_status_unreadable_destination_names_place_and_next_step(self):
        # 保存先が読めない場合は汎用エラーで落とさず、保存先・理由・
        # 次アクションを返し、未指定と取り違えない（タスクAW）。
        original = backup_core.list_backups
        backup_core.list_backups = lambda dest: (_ for _ in ()).throw(
            PermissionError('denied'))
        try:
            status = self.service.status()
        finally:
            backup_core.list_backups = original
        self.assertFalse(status['configured'])
        self.assertEqual(status['code'], 'BACKUP_DESTINATION_UNREADABLE')
        self.assertEqual(status['destination'], str(self.dest))
        self.assertIn(str(self.dest), status['error'])
        self.assertIn('読み取り権限を確認', status['error'])
        self.assertIn('状態を再読み込み', status['error'])
        self.assertEqual(status['backups'], [])

    def test_manual_create_and_status_with_retention(self):
        result = self.service.run_once('manual')
        self.assertTrue(Path(result['backup']).is_dir())
        status = self.service.status()
        self.assertTrue(status['configured'])
        self.assertEqual(status['destination'], str(self.dest))
        self.assertTrue(status['schedule_enabled'])
        self.assertIsNotNone(status['next_run_at'])
        self.assertTrue(status['last_run']['ok'])
        self.assertEqual(status['last_run']['trigger'], 'manual')
        self.assertEqual(len(status['backups']), 1)
        entry = status['backups'][0]
        created = datetime.fromisoformat(entry['created_at'])
        expires = datetime.fromisoformat(entry['expires_at'])
        self.assertEqual(expires - created, timedelta(days=14))
        self.assertTrue(entry['protected_by_keep_min'])
        self.assertGreater(entry['size_bytes'], 0)
        self.assertIsNone(entry['error'])

    def test_keep_min_protection_visible_in_status(self):
        now = datetime(2026, 12, 16, 12, 0, 0)
        for days_ago in (40, 30, 1):
            stamp = now - timedelta(days=days_ago)
            folder = self.dest / ('localai-backup-' +
                                  stamp.strftime('%Y%m%d-%H%M%S'))
            folder.mkdir(parents=True)
            (folder / 'manifest.json').write_text(
                '{"files": []}', encoding='utf-8')
        backups = self.service.status()['backups']
        self.assertEqual([b['protected_by_keep_min'] for b in backups],
                         [True, True, False])

    def test_concurrent_run_is_rejected(self):
        entered = threading.Event()
        release = threading.Event()
        original = backup_api.backup_core.create_backup

        def slow_create(*args, **kwargs):
            entered.set()
            release.wait(timeout=10)
            return original(*args, **kwargs)

        backup_api.backup_core.create_backup = slow_create
        try:
            worker = threading.Thread(
                target=lambda: self.service.run_once('manual'))
            worker.start()
            self.assertTrue(entered.wait(timeout=10))
            with self.assertRaises(BackupRunningError):
                self.service.run_once('schedule')
            self.assertTrue(self.service.status()['running'])
        finally:
            release.set()
            worker.join(timeout=10)
            backup_api.backup_core.create_backup = original

    def test_failure_is_recorded_and_next_run_advances(self):
        (self.base / 'config.local.json').write_text(
            '{broken', encoding='utf-8')
        with self.assertRaises(Exception):
            self.service.run_once('schedule')
        status = self.service.status()
        self.assertFalse(status['last_run']['ok'])
        self.assertTrue(status['last_run']['error'])
        self.assertIsNotNone(status['next_run_at'])

    def test_full_flow_create_list_prune_verify_restore(self):
        # 隔離環境での通し確認: 期限切れが残った状態で手動作成し、
        # 一覧・保持期限・prune・検証・復旧（dry-run→実行）まで通す。
        # 実機の保存先には書かない（dest は一時ディレクトリ）。
        now = datetime.now()
        for days_ago in (40, 30):
            stamp = now - timedelta(days=days_ago)
            folder = self.dest / ('localai-backup-' +
                                  stamp.strftime('%Y%m%d-%H%M%S'))
            folder.mkdir(parents=True)
            (folder / 'manifest.json').write_text(
                '{"files": []}', encoding='utf-8')
        result = self.service.run_once('manual')
        # keep_min=2 のため新しい順2件（今回・30日前）が残り、
        # 期限切れの40日前だけが作成時に削除される。
        self.assertEqual(len(result['pruned']), 1)
        status = self.service.status()
        self.assertEqual(len(status['backups']), 2)
        self.assertEqual(status['backups'][0]['name'],
                         Path(result['backup']).name)
        self.assertTrue(status['last_run']['ok'])
        # 作成物は manifest ハッシュ検証を通り、復旧は dry-run では
        # 何も変えず、confirm で退避コピー付きで置き換える。
        folder = Path(result['backup'])
        manifest = backup_core.verify_backup(folder)
        self.assertTrue(manifest['files'])
        (self.base / 'config.json').write_text('{"changed": true}',
                                               encoding='utf-8')
        plan = backup_core.restore_backup(folder, self.base)
        self.assertFalse(plan['executed'])
        self.assertIn('{"changed": true}',
                      (self.base / 'config.json').read_text(
                          encoding='utf-8'))
        done = backup_core.restore_backup(folder, self.base, confirm=True)
        self.assertTrue(done['executed'])
        self.assertEqual((self.base / 'config.json').read_text(
            encoding='utf-8'), '{}')
        safety = Path(done['safety_copy']) / 'config.json'
        self.assertIn('{"changed": true}',
                      safety.read_text(encoding='utf-8'))

    def test_scheduler_creates_when_no_backup_exists(self):
        service = BackupService(
            self.base, lambda: self.config,
            initial_delay_seconds=0, poll_seconds=0.05)
        try:
            service.start()
            deadline = time.time() + 15
            while time.time() < deadline:
                # 控えのフォルダは、結果の記録より先に見える。記録まで待つ。
                if service.status()['last_run']:
                    break
                time.sleep(0.05)
            status = service.status()
            self.assertEqual(len(status['backups']), 1)
            self.assertEqual(status['last_run']['trigger'], 'schedule')
            self.assertTrue(status['last_run']['ok'])
        finally:
            service.stop()

    def test_scheduler_waits_when_latest_is_fresh(self):
        self.service.run_once('manual')
        service = BackupService(
            self.base, lambda: self.config,
            initial_delay_seconds=0, poll_seconds=0.05)
        try:
            service.start()
            time.sleep(0.5)
            # 最新が間隔内なら定期では作り直さない。
            self.assertEqual(len(service.status()['backups']), 1)
            self.assertIsNotNone(service.status()['next_run_at'])
        finally:
            service.stop()

    def test_scheduler_disabled_with_zero_interval(self):
        config = {'backup': {'destination': str(self.dest),
                             'schedule_interval_hours': 0}}
        service = BackupService(
            self.base, lambda: config,
            initial_delay_seconds=0, poll_seconds=0.05)
        try:
            service.start()
            time.sleep(0.5)
            status = service.status()
            self.assertFalse(status['schedule_enabled'])
            self.assertIsNone(status['next_run_at'])
            self.assertEqual(status['backups'], [])
        finally:
            service.stop()


if __name__ == '__main__':
    unittest.main()
