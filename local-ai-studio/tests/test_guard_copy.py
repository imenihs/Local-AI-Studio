# -*- coding: utf-8 -*-
"""独立ガードの写しが本体と違うことを知らせ、押したときだけ写す（A-02）。"""
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from studio.guard_copy import guard_state, install_guard_copy


class GuardCopyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / 'app'
        self.base.mkdir()
        self.source = self.base / 'release_guard.py'
        self.copy = self.base.parent / 'localai-supervisor' / 'release_guard.py'
        self.source.write_bytes(b'A = 1\n')
        self.open, self.audited = True, []

        def gate(_request):
            if not self.open:
                raise HTTPException(403, 'no')
        app = FastAPI()
        install_guard_copy(app, self.base, gate, self.audited.append)
        self.client = TestClient(app)

    def press(self, **kw):
        return self.client.post('/api/v1/dev/release-guard/copy', json={
            'confirm': True, 'digest': guard_state(self.base)['digest'], **kw})

    def state(self):
        return self.client.get('/api/v1/dev/release-guard').json()['state']

    def test_missing_same_and_different(self):
        self.assertEqual(self.state(), 'missing')
        self.assertEqual(self.press().json()['state'], 'same')
        # 改行の違いだけでは知らせない。
        self.copy.write_bytes(b'A = 1\r\n')
        self.assertEqual(self.state(), 'same')
        self.source.write_bytes(b'A = 2\n')
        self.assertEqual(self.state(), 'different')
        # 見ただけでは写さない。
        self.assertEqual(self.copy.read_bytes(), b'A = 1\r\n')
        self.assertEqual(self.press().status_code, 200)
        self.assertEqual(self.copy.read_bytes(), b'A = 2\n')
        self.assertEqual(self.copy.with_name(
            'release_guard.previous.py').read_bytes(), b'A = 1\r\n')
        self.assertEqual(len(self.audited), 2)
        self.assertEqual(sorted(p.name for p in self.copy.parent.iterdir()),
                         ['release_guard.previous.py', 'release_guard.py'])

    def test_refusals_leave_the_copy_alone(self):
        self.press()
        before = self.copy.read_bytes()
        self.source.write_bytes(b'A = (\n')
        self.assertEqual(self.press().status_code, 409)
        self.source.write_bytes(b'A = 3\n')
        self.assertEqual(self.press(digest='old').status_code, 409)
        self.assertEqual(self.press(confirm=False).status_code, 400)
        self.open = False
        self.assertEqual(self.press().status_code, 403)
        self.assertEqual(self.client.get(
            '/api/v1/dev/release-guard').status_code, 403)
        self.assertEqual(self.copy.read_bytes(), before)
        self.assertEqual(len(self.audited), 1)

    def test_an_unreadable_source_is_not_called_the_same(self):
        self.press()
        self.source.unlink()
        self.assertEqual(self.state(), 'unreadable')


if __name__ == '__main__':
    unittest.main()
