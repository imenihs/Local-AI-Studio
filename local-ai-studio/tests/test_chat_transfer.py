# -*- coding: utf-8 -*-
"""担当AR チャット書出/読込: 形式検証・API往復・所有者分離・UI導線。"""
import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from studio.chat_transfer import (TransferError, build_export,
                                  export_filename, parse_import,
                                  render_markdown)

ROOT = Path(__file__).resolve().parent.parent


class TransferFormatTest(unittest.TestCase):
    def test_round_trip_and_warnings(self):
        payload = build_export(
            '会議メモ', '仕事',
            [{'role': 'user', 'content': '質問',
              'attachments': [{'name': 'a.pdf', 'kind': 'pdf'}]},
             {'role': 'assistant', 'content': '回答', 'attachments': []}],
            '2026-12-17T01:00:00+09:00', '0.13.0')
        self.assertEqual(payload['format'], 'local-ai-studio/chat')
        parsed = parse_import(payload)
        self.assertEqual([m['role'] for m in parsed['messages']],
                         ['user', 'assistant'])
        # 添付未復元とプロジェクト未割当は警告で明示する。
        self.assertEqual(len(parsed['warnings']), 2)
        md = render_markdown(payload)
        self.assertIn('# 会議メモ', md)
        self.assertIn('添付: a.pdf', md)
        self.assertIn('実体は含まれていません', md)

    def test_rejects_unknown_format_version_role_and_overflow(self):
        base = build_export('t', None, [], 'now', '0.13.0')
        for mutate in (
                lambda p: p.update(format='other'),
                lambda p: p.update(version=2),
                lambda p: p.update(messages=[{'role': 'system',
                                              'content': 'x'}]),
                lambda p: p.update(messages=[{'role': 'user',
                                              'content': 3}]),
                lambda p: p.update(messages='x'),
                lambda p: p.update(messages=[{'role': 'user',
                                              'content': 'x'}] * 2001)):
            payload = json.loads(json.dumps(base))
            mutate(payload)
            with self.assertRaises(TransferError):
                parse_import(payload)
        with self.assertRaises(TransferError):
            parse_import(['not', 'dict'])

    def test_filename_sanitizes_header_and_path_characters(self):
        self.assertEqual(export_filename('a/b\\c:d*e?f"g<h>i|j', 'json'),
                         'a_b_c_d_e_f_g_h_i_j.json')
        self.assertEqual(export_filename('悪\r\n意', 'markdown'), '悪 意.md')
        self.assertEqual(export_filename('...', 'json'), 'chat.json')
        self.assertLessEqual(len(export_filename('あ' * 100, 'json')), 65)


class TransferApiTest(unittest.TestCase):
    def _client(self, tmp):
        base = Path(tmp)
        for name in ('app.py', 'config.json'):
            shutil.copy(ROOT / name, base / name)
        with closing(sqlite3.connect(base / 'chats.sqlite3')) as c:
            c.executescript(
                "CREATE TABLE chats(id TEXT PRIMARY KEY,title TEXT,"
                "updated TEXT DEFAULT CURRENT_TIMESTAMP);"
                "CREATE TABLE messages(id INTEGER PRIMARY KEY,"
                "chat_id TEXT,role TEXT,content TEXT);"
                "INSERT INTO chats(id,title) VALUES ('a','会議/メモ');"
                "INSERT INTO messages(chat_id,role,content) VALUES"
                " ('a','user','予算は?'),('a','assistant','100円');")
            c.commit()
        spec = importlib.util.spec_from_file_location(
            'studio_transfer_test', base / 'app.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        client = TestClient(module.app)
        client.headers.update(
            {'Authorization': 'Bearer ' + module.API_KEY})
        return client

    def test_export_import_round_trip_via_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._client(tmp) as client:
                r = client.get('/api/chats/a/export')
                self.assertEqual(r.status_code, 200)
                self.assertIn('attachment', r.headers['content-disposition'])
                self.assertIn("filename*=UTF-8''",
                              r.headers['content-disposition'])
                payload = r.json()
                self.assertEqual(payload['chat']['title'], '会議/メモ')
                self.assertEqual(len(payload['messages']), 2)
                md = client.get('/api/chats/a/export',
                                params={'format': 'markdown'})
                self.assertIn('# 会議/メモ', md.text)
                self.assertIn('## あなた', md.text)
                self.assertEqual(client.get(
                    '/api/chats/a/export',
                    params={'format': 'yaml'}).status_code, 400)
                self.assertEqual(client.get(
                    '/api/chats/none/export').status_code, 404)
                # 往復: 新規IDで取り込み、本文が一致する。
                imported = client.post('/api/chats/import', json=payload)
                self.assertEqual(imported.status_code, 200)
                new_id = imported.json()['id']
                self.assertNotEqual(new_id, 'a')
                self.assertEqual(imported.json()['messages'], 2)
                rows = client.get(f'/api/chats/{new_id}').json()
                self.assertEqual([x['content'] for x in rows],
                                 ['予算は?', '100円'])
                # 不正形式は400で、チャットは増えない。
                before = len(client.get('/api/chats').json())
                bad = client.post('/api/chats/import',
                                  json={'format': 'x', 'version': 1,
                                        'messages': []})
                self.assertEqual(bad.status_code, 400)
                self.assertEqual(len(client.get('/api/chats').json()),
                                 before)
                # 他人の/存在しないプロジェクトへの割当は404。
                payload['project_id'] = 'no-such-project'
                self.assertEqual(client.post(
                    '/api/chats/import', json=payload).status_code, 404)

    def test_ui_has_export_import_entry_points(self):
        html = (ROOT / 'static' / 'index.html').read_text(encoding='utf-8')
        js = (ROOT / 'static' / 'index-handlers.js').read_text(
            encoding='utf-8')
        self.assertIn('id="exportChat"', html)
        self.assertIn('id="importChat"', html)
        self.assertIn('id="importFile" type="file"', html)
        self.assertIn('/export?format=', js)
        self.assertIn("'/api/chats/import'", js)
        # 上限・parse失敗・警告を明示する導線。
        self.assertIn('4*1024*1024', js)
        self.assertIn('JSONとして読めませんでした', js)
        self.assertIn('warnings', js)


if __name__ == '__main__':
    unittest.main()
