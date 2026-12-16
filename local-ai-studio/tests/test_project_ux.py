# -*- coding: utf-8 -*-
"""担当AU プロジェクト管理UX: 名前検証・件数表示・切替復元・削除導線。

作成（空白のみ・同名重複の明示拒否）、切替（選択の sessionStorage 保持と
チャット件数表示）、削除（未分類時の無効化・対象名と件数の確認・失敗表示）
を API 往復と画面契約の両方で固定する。
"""
import importlib.util
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing

from fastapi.testclient import TestClient

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ProjectApiUxTest(unittest.TestCase):
    def _client(self, tmp):
        base = pathlib.Path(tmp)
        for name in ('app.py', 'config.json'):
            shutil.copy(ROOT / name, base / name)
        # 既存の同名プロジェクト（旧仕様で作られた重複）を再現する。
        with closing(sqlite3.connect(base / 'chats.sqlite3')) as c:
            c.executescript(
                "CREATE TABLE chats(id TEXT PRIMARY KEY,title TEXT,"
                "updated TEXT DEFAULT CURRENT_TIMESTAMP);"
                "CREATE TABLE messages(id INTEGER PRIMARY KEY,"
                "chat_id TEXT,role TEXT,content TEXT);"
                "CREATE TABLE projects(id TEXT PRIMARY KEY,name TEXT,"
                "rules TEXT);"
                "INSERT INTO projects(id,name,rules) VALUES"
                " ('legacy1','旧同名',''),('legacy2','旧同名','');")
            c.commit()
        spec = importlib.util.spec_from_file_location(
            'studio_project_ux_test', base / 'app.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        client = TestClient(module.app)
        client.headers.update(
            {'Authorization': 'Bearer ' + module.API_KEY})
        return client

    def test_create_trims_and_rejects_blank_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._client(tmp) as client:
                created = client.post(
                    '/api/projects', json={'name': '  仕事  ', 'rules': ''})
                self.assertEqual(created.status_code, 200)
                rows = client.get('/api/projects').json()
                work = [r for r in rows if r['id'] == created.json()['id']]
                self.assertEqual(work[0]['name'], '仕事')
                self.assertEqual(work[0]['chat_count'], 0)
                # 空白のみは400で、プロジェクトは増えない。
                blank = client.post(
                    '/api/projects', json={'name': '   ', 'rules': ''})
                self.assertEqual(blank.status_code, 400)
                self.assertIn('空白のみ', blank.json()['detail'])
                # 同名（前後空白・大文字小文字違い含む）は409。
                for name in ('仕事', ' 仕事 ', '旧同名'):
                    dup = client.post(
                        '/api/projects', json={'name': name, 'rules': ''})
                    self.assertEqual(dup.status_code, 409, name)
                    self.assertIn('同じ名前', dup.json()['detail'])
                client.post('/api/projects',
                            json={'name': 'Work', 'rules': ''})
                self.assertEqual(client.post(
                    '/api/projects',
                    json={'name': 'work', 'rules': ''}).status_code, 409)

    def test_edit_rename_rules_and_legacy_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._client(tmp) as client:
                a = client.post('/api/projects',
                                json={'name': '甲', 'rules': ''}).json()['id']
                client.post('/api/projects', json={'name': '乙', 'rules': ''})
                # 既存名への改名は409、空白のみは400。
                self.assertEqual(client.put(
                    f'/api/projects/{a}',
                    json={'name': '乙', 'rules': ''}).status_code, 409)
                self.assertEqual(client.put(
                    f'/api/projects/{a}',
                    json={'name': '  ', 'rules': ''}).status_code, 400)
                # 名前不変のルール編集と、前後空白付き改名は通る。
                self.assertEqual(client.put(
                    f'/api/projects/{a}',
                    json={'name': '甲', 'rules': '丁寧に'}).status_code, 200)
                self.assertEqual(client.put(
                    f'/api/projects/{a}',
                    json={'name': ' 丙 ', 'rules': ''}).status_code, 200)
                names = [r['name']
                         for r in client.get('/api/projects').json()]
                self.assertIn('丙', names)
                # 旧仕様の同名データでも、名前不変ならルール編集できる。
                self.assertEqual(client.put(
                    '/api/projects/legacy1',
                    json={'name': '旧同名', 'rules': 'x'}).status_code, 200)

    def test_chat_count_reflects_project_chats(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._client(tmp) as client:
                pid = client.post(
                    '/api/projects',
                    json={'name': '件数', 'rules': ''}).json()['id']
                client.post('/api/chats', json={'project_id': pid})
                client.post('/api/chats', json={'project_id': pid})
                client.post('/api/chats', json={})
                rows = {r['id']: r
                        for r in client.get('/api/projects').json()}
                self.assertEqual(rows[pid]['chat_count'], 2)
                self.assertEqual(rows['legacy1']['chat_count'], 0)


class ProjectUiUxTest(unittest.TestCase):
    def setUp(self):
        self.js = (ROOT / 'static' / 'index-ui.js').read_text(
            encoding='utf-8')

    def test_selection_restored_from_session_storage_only(self):
        # 再読込で復元するが、共有PCへ残さないため localStorage は使わない。
        self.assertIn("const projectSlot='localai_project'", self.js)
        self.assertIn('sessionStorage.setItem(projectSlot,projectId)',
                      self.js)
        self.assertIn('sessionStorage.getItem(projectSlot)', self.js)
        self.assertIn('sessionStorage.removeItem(projectSlot)', self.js)
        self.assertNotIn('localStorage.setItem(projectSlot', self.js)
        # 一覧に無い選択（削除済み・別アカウント）は未分類へ戻す。
        self.assertIn(
            "if(!projects.some(p=>p.id===projectId))projectId=''", self.js)
        # 切替・作成・削除・チャット移動の全経路で選択を同期する。
        self.assertGreaterEqual(self.js.count('rememberProject()'), 5)

    def test_list_shows_chat_count_and_buttons_disabled_for_unfiled(self):
        self.assertIn("'（チャット'+(p.chat_count??0)+'件）'", self.js)
        self.assertIn('function syncProjectButtons()', self.js)
        self.assertIn('button.disabled=!selected', self.js)
        self.assertIn('未分類は', self.js)
        self.assertIn('できません。プロジェクトを選んでください', self.js)

    def test_dialog_and_delete_explain_impact_and_errors(self):
        self.assertIn('プロジェクト名（100文字まで）', self.js)
        self.assertIn('n.maxLength=100', self.js)
        self.assertIn('ルールはこのプロジェクトのチャットに毎回適用されます',
                      self.js)
        self.assertIn('空白のみは使えません', self.js)
        # 削除確認は対象名・移動件数・解除範囲を示し、失敗理由を出す。
        self.assertIn("プロジェクト「'+p.name+'」を削除しますか？", self.js)
        self.assertIn("(p.chat_count??0)+'件は未分類へ移動し", self.js)
        self.assertIn('チャット自体は削除されません', self.js)
        self.assertIn("プロジェクト「'+p.name+'」を削除できませんでした: '"
                      "+err.message+'。プロジェクトとチャットはそのままです。'",
                      self.js)


if __name__ == '__main__':
    unittest.main()
