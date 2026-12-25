"""アカウントUIのDOM契約と既存認可の利用を検査。実ブラウザ試験とは別。"""
import re
import unittest
from pathlib import Path

from tests.static_text import read_static

ROOT = Path(__file__).resolve().parents[1] / 'static'


class AccountUITest(unittest.TestCase):
    def test_account_controls_and_dom_contract(self):
        html = (ROOT / 'index.html').read_text(encoding='utf-8')
        js = read_static('index.js')
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn('accountHeader', ids)
        self.assertIn('<details id="accountMenu"><summary>', html)
        for name in ('accountArea', 'accountMenu', 'accountName', 'accountKind',
                     'accountPermissions', 'accountSettings', 'accountUsers',
                     'accountLogout', 'login'):
            self.assertIn(name, ids)
            if name not in ('accountArea', 'accountMenu'):
                self.assertIn("$('" + name + "')", js)
        self.assertIn("api('/api/auth/me')", js)
        self.assertIn("location.reload()", js)
        self.assertIn("me.kind!=='user'", js)
        self.assertIn("confirm:true", js)
        self.assertIn("api('/api/auth/password'", js)
        self.assertIn("api('/api/auth/users'", js)
        self.assertIn("accountIndividual(me)", js)
        self.assertIn('session_expires_at', js)
        self.assertIn('主体表示の取得失敗', js)
