# -*- coding: utf-8 -*-
"""監査ログ検索の管理API・画面表示の回帰テスト（担当AN）。

admin ゲート（個別admin・中継admin・許可ネットワーク直接のみ）、
検索条件の明示エラー、許可リスト＋再マスク、壊れ行・切捨ての明示、
経路分類、/remote 画面の入口とエスケープ表示を一時ディレクトリで
確認する。実機の監査ログには一切触れない。
"""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException

from mcp_gateway import web_api_allowed
from studio import user_auth
from tests.static_text import read_static
from studio.audit_api import (AuditSearchError, install_audit,
                              parse_search_params, require_audit_admin,
                              search_audit)

CONFIG = {'development': {'remote': {'audit_retention_days': 90}}}


def _request(principal, host='127.0.0.1', headers=None):
    return SimpleNamespace(
        state=SimpleNamespace(principal=principal),
        client=SimpleNamespace(host=host) if host else None,
        headers=headers or {})


class AuditApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base = self.root / 'local-ai-studio'
        self.base.mkdir()
        runtime = self.root / 'runtime'
        runtime.mkdir()
        today = date.today().isoformat()
        self.log = runtime / f'remote-audit-{today}.jsonl'
        rows = [
            {'ts': '2026-12-17T00:00:01+0900', 'event': 'started',
             'operation': 'probe', 'job_id': 'job-1', 'target': 'my-project',
             'status': None, 'duration_ms': None, 'target_sha': 'a' * 40,
             'detail': None},
            {'ts': '2026-12-17T00:00:02+0900', 'event': 'finished',
             'operation': 'probe', 'job_id': 'job-1', 'target': 'my-project',
             'status': 'succeeded', 'duration_ms': 12,
             'target_sha': 'a' * 40,
             'detail': 'ok token=should-not-leak <script>x</script>',
             'secret_extra': 'must-not-appear'},
            {'ts': '2026-12-17T00:00:03+0900', 'event': 'refused',
             'operation': 'apply_files', 'job_id': 'job-2',
             'target': 'other', 'status': 'refused', 'duration_ms': None,
             'target_sha': None, 'detail': '許可されていません'},
        ]
        lines = [json.dumps(r, ensure_ascii=False) for r in rows]
        lines.insert(1, '{broken json')
        self.log.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_search_newest_first_filters_and_corrupt(self):
        result = search_audit(self.base, CONFIG, {})
        self.assertEqual(result['total'], 3)
        self.assertEqual(result['skipped_corrupt'], 1)
        self.assertFalse(result['truncated'])
        self.assertEqual([e['event'] for e in result['entries']],
                         ['refused', 'finished', 'started'])
        result = search_audit(self.base, CONFIG,
                              {'q': 'my-project probe',
                               'event': 'finished', 'limit': '10'})
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['status'], 'succeeded')
        # offset が total を超えても空で、total は正しく残る。
        result = search_audit(self.base, CONFIG, {'offset': '99'})
        self.assertEqual((result['entries'], result['total']), ([], 3))

    def test_entries_are_whitelisted_and_detail_remasked(self):
        result = search_audit(self.base, CONFIG, {'event': 'finished'})
        entry = result['entries'][0]
        self.assertNotIn('secret_extra', entry)
        self.assertNotIn('should-not-leak', json.dumps(result))
        self.assertIn('<redacted>', entry['detail'])

    def test_invalid_params_are_explicit_errors(self):
        for params in ({'limit': '0'}, {'limit': '501'},
                       {'limit': 'abc'}, {'limit': '1.5'},
                       {'offset': '-1'}, {'q': 'x' * 201},
                       {'q': 'a b c d e f g h i'}, {'limt': '10'}):
            with self.assertRaises(AuditSearchError, msg=str(params)):
                search_audit(self.base, CONFIG, params)
        # 空文字は未指定（画面の未選択）と一致させる。
        self.assertEqual(
            parse_search_params({'q': '', 'event': ''})['q'], None)

    def test_invalid_retention_config_is_explicit(self):
        config = {'development': {'remote': {'audit_retention_days': 0}}}
        with self.assertRaises(AuditSearchError) as ctx:
            search_audit(self.base, config, {})
        self.assertEqual(ctx.exception.code, 'AUDIT_CONFIG_INVALID')

    def test_missing_log_is_empty_not_error(self):
        self.log.unlink()
        result = search_audit(self.base, CONFIG, {})
        self.assertEqual((result['total'], result['entries']), (0, []))

    def test_admin_gate(self):
        # 個別admin直接・中継admin申告は通る。
        for principal in (
                {'kind': 'user', 'role': 'admin', 'user_id': 'u1'},
                {'kind': 'gateway_user', 'role': 'admin', 'user_id': 'u1'}):
            require_audit_admin(_request(principal, host='203.0.113.9'),
                                CONFIG)
        # 許可ネットワーク直接（APIキー等の共有資格含む）は従来どおり。
        require_audit_admin(
            _request({'kind': 'api_key', 'role': 'admin'}), CONFIG)
        # 中継キー・中継operator/chat は localhost に見えても拒否。
        for principal in (
                {'kind': 'gateway_key', 'role': 'admin'},
                {'kind': 'gateway_user', 'role': 'operator',
                 'user_id': 'u2'},
                {'kind': 'gateway_user', 'role': 'chat', 'user_id': 'u3'}):
            with self.assertRaises(HTTPException) as ctx:
                require_audit_admin(_request(principal), CONFIG)
            self.assertEqual(ctx.exception.status_code, 403)
        # 許可ネットワーク外の直接アクセスと転送ヘッダ付きは拒否。
        with self.assertRaises(HTTPException):
            require_audit_admin(
                _request({'kind': 'api_key', 'role': 'admin'},
                         host='203.0.113.9'), CONFIG)
        with self.assertRaises(HTTPException):
            require_audit_admin(
                _request({'kind': 'api_key', 'role': 'admin'},
                         headers={'x-forwarded-for': '127.0.0.1'}), CONFIG)

    def test_route_category_is_settings(self):
        path = '/api/v1/admin/audit/search'
        self.assertEqual(user_auth.required_category(path), 'settings')
        self.assertTrue(user_auth.role_allows('admin', path))
        self.assertFalse(user_auth.role_allows('operator', path))
        self.assertFalse(user_auth.role_allows('chat', path))
        principal = {'kind': 'user', 'role': 'admin', 'user_id': 'u1'}
        self.assertIsNone(user_auth.stage1_denial(principal, 'GET', path))

    def test_install_registers_route_and_handler(self):
        routes = {}

        class FakeApp:
            def get(self, path):
                def register(fn):
                    routes[path] = fn
                    return fn
                return register

        handler = install_audit(FakeApp(), self.base, CONFIG)
        self.assertIs(routes['/api/v1/admin/audit/search'], handler)
        request = _request({'kind': 'user', 'role': 'admin',
                            'user_id': 'u1'}, host='203.0.113.9')
        request.query_params = {'event': 'refused'}
        result = handler(request)
        self.assertEqual(result['total'], 1)
        request.query_params = {'limit': '0'}
        response = handler(request)
        self.assertEqual(response.status_code, 400)

    def test_remote_ui_panel_contract(self):
        static = Path(__file__).resolve().parent.parent / 'static'
        html = (static / 'remote.html').read_text(encoding='utf-8')
        js = read_static('remote.js')
        self.assertIn('data-panel="audit"', html)
        self.assertIn('id="audit"', html)
        for element_id in ('audit-q', 'audit-event', 'audit-status',
                           'audit-operation', 'audit-search',
                           'audit-prev', 'audit-next', 'audit-result',
                           'audit-entries'):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn('/api/v1/admin/audit/search', js)
        # 監査本文は必ずエスケープしてから innerHTML へ入れる。
        # 詳細がオブジェクトの場合は文字列化済みの値を出す
        # （タスクBZ。元の値だと [object Object] になる）。
        self.assertIn('htmlText(detail)', js)
        self.assertNotIn('htmlText(e.detail)', js)
        # 空欄は — にそろえ、長い詳細は折りたたんで表を押し広げ
        # ない（タスクBM）。
        self.assertIn('function auditCell(value)', js)
        self.assertIn('function auditDetailCell(e)', js)
        self.assertIn('auditDetailCell(e)', js)
        self.assertIn('skipped_corrupt', js)
        self.assertIn('truncated', js)
        # 中継経由でも画面が使えるよう、ゲートウェイ許可リストへ
        # admin/audit だけ狭く通す（admin配下全体は開けない）。
        # 中継は、画面が使う管理資源だけを通す。載せていない経路は閉じたまま。
        self.assertTrue(web_api_allowed('/api/v1/admin/audit'))
        self.assertFalse(web_api_allowed('/api/v1/admin/unlisted'))
        self.assertFalse(web_api_allowed('/api/v1/admin'))


if __name__ == '__main__':
    unittest.main()
