# -*- coding: utf-8 -*-
"""Web UI承認経由の正式反映: 差分ハッシュ照合・反映・再反映防止。"""
import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

from studio.promotion import promote_candidate, promotion_status

ROOT = Path(__file__).resolve().parent.parent


class PromotionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        shutil.copy2(ROOT / 'release_guard.py', self.base / 'release_guard.py')
        # 候補ファイルはnewline='\n'で固定する。Windowsのwrite_text既定では
        # CRLF化し、LF前提で計算した期待ハッシュと一致しなくなるため。
        (self.base / 'sample.py').write_text('VALUE = 1\n', encoding='utf-8', newline='\n')
        self.job_id = 'a' * 32
        folder = self.base / '.localai-work' / self.job_id
        candidate = folder / 'candidate'
        candidate.mkdir(parents=True)
        (candidate / 'sample.py').write_text('VALUE = 2\n', encoding='utf-8', newline='\n')
        (candidate / 'CLAUDE.md').write_text('# rules\n', encoding='utf-8', newline='\n')
        diff = '--- a/sample.py\n+++ b/sample.py\n-VALUE = 1\n+VALUE = 2\n'
        (folder / 'changes.diff').write_text(diff, encoding='utf-8', newline='\n')
        self.diff_hash = hashlib.sha256(diff.encode('utf-8')).hexdigest()
        old = hashlib.sha256(b'VALUE = 1\n').hexdigest()
        (folder / 'manifest.json').write_text(json.dumps({
            'root': str(self.base),
            'files': {'sample.py': old, 'CLAUDE.md': None}}), encoding='utf-8', newline='\n')
        result = {
            'verification': {'status': 'partial'},
            'diff_hash': self.diff_hash,
            'candidate_hashes': {
                'sample.py': hashlib.sha256(b'VALUE = 2\n').hexdigest(),
                'CLAUDE.md': hashlib.sha256(b'# rules\n').hexdigest()}}
        conn = sqlite3.connect(self.base / 'chats.sqlite3')
        conn.execute('CREATE TABLE dev_jobs(id TEXT PRIMARY KEY,status TEXT,result TEXT)')
        conn.execute('INSERT INTO dev_jobs VALUES (?,?,?)',
                     (self.job_id, 'needs_review', json.dumps(result)))
        conn.commit(); conn.close()

    def test_promote_after_diff_confirmation(self):
        result = promote_candidate(self.base, self.job_id, self.diff_hash)
        self.assertTrue(result['promoted'])
        self.assertFalse(result['already_promoted'])
        self.assertTrue(result['restart_required'])
        self.assertEqual((self.base / 'sample.py').read_text(), 'VALUE = 2\n')
        self.assertTrue((self.base / 'CLAUDE.md').exists())
        self.assertEqual(promotion_status(self.base, self.job_id)['status'],
                         'promoted')
        # 再反映は二重適用せず、反映済みとして返す。
        again = promote_candidate(self.base, self.job_id, self.diff_hash)
        self.assertTrue(again['already_promoted'])

    def test_diff_hash_mismatch_refused(self):
        with self.assertRaises(RuntimeError):
            promote_candidate(self.base, self.job_id, '0' * 64)
        self.assertEqual((self.base / 'sample.py').read_text(), 'VALUE = 1\n')

    def test_missing_diff_hash_refused(self):
        with self.assertRaises(ValueError):
            promote_candidate(self.base, self.job_id, None)

    def test_approve_with_cp932_console_and_non_cp932_diff(self):
        # cp932コンソールでen-dash等を含む差分を表示しても、承認が
        # UnicodeEncodeErrorで落ちないこと（表示だけ置換される）。
        folder = self.base / '.localai-work' / self.job_id
        diff = '--- a/sample.py\n+++ b/sample.py\n-VALUE = 1\n+VALUE = 2  # range 1\u20132 \u2713\n'
        (folder / 'changes.diff').write_text(diff, encoding='utf-8', newline='\n')
        result = {
            'verification': {'status': 'partial', 'note': '1\u20132 \u2713'},
            'diff_hash': hashlib.sha256(diff.encode('utf-8')).hexdigest(),
            'candidate_hashes': {
                'sample.py': hashlib.sha256(b'VALUE = 2\n').hexdigest(),
                'CLAUDE.md': hashlib.sha256(b'# rules\n').hexdigest()}}
        conn = sqlite3.connect(self.base / 'chats.sqlite3')
        conn.execute('UPDATE dev_jobs SET result=? WHERE id=?',
                     (json.dumps(result), self.job_id))
        conn.commit(); conn.close()
        spec = importlib.util.spec_from_file_location(
            'release_guard_cp932', ROOT / 'release_guard.py')
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding='cp932', errors='strict')
        old_stdout = sys.stdout
        sys.stdout = console
        try:
            guard.approve(self.base, self.job_id, confirmed=True)
            console.flush()
        finally:
            sys.stdout = old_stdout
            console.detach()
        self.assertTrue((folder / 'approved-result.json').exists())
        shown = raw.getvalue().decode('cp932')
        self.assertIn('VALUE = 2', shown)
        self.assertNotIn('\u2013', shown)


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(importlib.util.find_spec('fastapi'), 'fastapi not installed in this environment')
class PromoteApiTest(unittest.TestCase):
    """REST面: 許可ネットワーク外・プロキシ経由は403、LAN直接は反映できる。"""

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
            (base / 'static' / name).write_text('x', encoding='utf-8', newline='\n')
        shutil.copy2(ROOT / 'release_guard.py', base / 'release_guard.py')
        remote = {'config_allowed_networks': networks} if networks else {}
        config = {'models': {},
                  'development': {'enabled': True, 'remote': remote}}
        (base / 'config.json').write_text(json.dumps(config), encoding='utf-8', newline='\n')

        def db():
            conn = sqlite3.connect(base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn
        app = FastAPI()
        install(app, db, base, config, ask=None, url='http://127.0.0.1:11434')
        # needs_review 候補を1件仕込む。
        (base / 'sample.py').write_text('VALUE = 1\n', encoding='utf-8', newline='\n')
        job_id = 'b' * 32
        folder = base / '.localai-work' / job_id
        (folder / 'candidate').mkdir(parents=True)
        (folder / 'candidate' / 'sample.py').write_text(
            'VALUE = 2\n', encoding='utf-8', newline='\n')
        diff = '--- a/sample.py\n+++ b/sample.py\n-VALUE = 1\n+VALUE = 2\n'
        (folder / 'changes.diff').write_text(diff, encoding='utf-8', newline='\n')
        diff_hash = hashlib.sha256(diff.encode('utf-8')).hexdigest()
        (folder / 'manifest.json').write_text(json.dumps({
            'root': str(base), 'files': {
                'sample.py': hashlib.sha256(b'VALUE = 1\n').hexdigest()}}),
            encoding='utf-8', newline='\n')
        result = {'verification': {'status': 'partial'},
                  'diff_hash': diff_hash,
                  'candidate_hashes': {'sample.py': hashlib.sha256(
                      b'VALUE = 2\n').hexdigest()}}
        conn = db()
        conn.execute(
            'INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)',
            (job_id, 'needs_review', 'awaiting local review', '{}',
             json.dumps(result), None, 0, 0))
        conn.commit(); conn.close()
        client = TestClient(app, client=(client_host, 12345),
                            raise_server_exceptions=False)
        return client, base, job_id, diff_hash

    def test_promote_gate_and_success(self):
        payload = lambda h: {'confirm': True, 'diff_hash': h}
        # 許可範囲外は403。
        client, base, job_id, diff_hash = self._client('203.0.113.1')
        res = client.post(f'/api/v1/dev/jobs/{job_id}/promote',
                          json=payload(diff_hash))
        self.assertEqual(res.status_code, 403, res.text)
        # プロキシ経由（転送ヘッダー付き）はlocalhostに見えても403。
        client, base, job_id, diff_hash = self._client('127.0.0.1')
        res = client.post(f'/api/v1/dev/jobs/{job_id}/promote',
                          json=payload(diff_hash),
                          headers={'x-forwarded-for': '192.168.1.20'})
        self.assertEqual(res.status_code, 403, res.text)
        # confirm なしは400。
        res = client.post(f'/api/v1/dev/jobs/{job_id}/promote',
                          json={'diff_hash': diff_hash})
        self.assertEqual(res.status_code, 400, res.text)
        # LAN直接アクセスは、ローカル設定で許可したときだけ反映できる。
        client, base, job_id, diff_hash = self._client('192.168.1.20')
        res = client.post(f'/api/v1/dev/jobs/{job_id}/promote',
                          json=payload(diff_hash))
        self.assertEqual(res.status_code, 403, res.text)
        client, base, job_id, diff_hash = self._client(
            '192.168.1.20', ['localhost', '192.168.1.0/24'])
        res = client.post(f'/api/v1/dev/jobs/{job_id}/promote',
                          json=payload(diff_hash))
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()['promoted'])
        self.assertEqual((base / 'sample.py').read_text(), 'VALUE = 2\n')
