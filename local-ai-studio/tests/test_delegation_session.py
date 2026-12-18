# -*- coding: utf-8 -*-
"""設計ID T第1段階: 委任セッション・予算・文脈・訂正ループの単体試験。"""
import tempfile
import unittest
from pathlib import Path

from studio.delegation_session import (
    BUDGET_CLASSES, MEANING_JUDGMENT_INVENTORY, SessionStore,
    build_file_context, evidence_refs, parse_fetch_requests, resolve_budget,
    validate_answer)


class BudgetTest(unittest.TestCase):
    def test_budget_classes_and_custom(self):
        self.assertEqual(resolve_budget(), (300, 'standard'))
        self.assertEqual(resolve_budget('quick'), (120, 'quick'))
        self.assertEqual(resolve_budget('deep'), (600, 'deep'))
        self.assertEqual(resolve_budget(budget_seconds=42), (42, 'custom'))
        self.assertEqual(BUDGET_CLASSES,
                         {'quick': 120, 'standard': 300, 'deep': 600})

    def test_unknown_budget_is_explicit_error(self):
        with self.assertRaises(ValueError):
            resolve_budget('huge')
        with self.assertRaises(ValueError):
            resolve_budget(budget_seconds=601)


class ManifestTest(unittest.TestCase):
    def test_files_supplied_with_truncation_explicit(self):
        data = {'a.py': 'x' * 100, 'b.py': 'y' * 100}
        manifest, section = build_file_context(
            lambda p: {'text': data[p], 'total_lines': 1},
            ['a.py', 'b.py', 'missing.py'], 150)
        self.assertIn('x' * 100, section)
        self.assertTrue(manifest[1]['truncated'])
        self.assertEqual(manifest[1]['chars_supplied'], 50)
        self.assertIn('how_to_get', manifest[1])
        self.assertFalse(manifest[2]['supplied'])
        self.assertTrue(all('sha256' in m for m in manifest[:2]))


class CorrectionTest(unittest.TestCase):
    def test_json_and_evidence_validation(self):
        self.assertIsNone(validate_answer('{"a":1}', 'json', set()))
        self.assertIsNotNone(validate_answer('not json', 'json', set()))
        self.assertIsNone(validate_answer('散文 [根拠: a.py]', 'prose', {'a.py'}))
        problem = validate_answer('散文 [根拠: z.py]', 'prose', {'a.py'})
        self.assertIn('z.py', problem[0])
        # 訂正指示には引用可能パスを明示し、モデルが推測で直さないようにする。
        self.assertIn('a.py', problem[1])
        self.assertIsNone(validate_answer('散文 [根拠: CLAUDE.md]', 'prose',
                                          {'CLAUDE.md'}))
        self.assertEqual(evidence_refs('[根拠: a.py] と [根拠: b.py]'),
                         ['a.py', 'b.py'])

    def test_fetch_requests_parsed(self):
        reqs = parse_fetch_requests(
            '{"fetch_requests":[{"path":"a.py","start":1,"end":10,'
            '"reason":"必要"}]}')
        self.assertEqual(reqs[0]['path'], 'a.py')
        self.assertEqual(parse_fetch_requests('通常の回答'), [])


class SessionStoreTest(unittest.TestCase):
    def test_create_reject_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp) / 'sessions.json')
            rec = store.create({'role': 'review', 'status': 'complete'})
            sid = rec['session_id']
            rejected = store.add_rejection(sid, '根拠不足', '参照が無い')
            self.assertEqual(rejected['status'], 'rejected')
            again = SessionStore(Path(tmp) / 'sessions.json').get(sid)
            self.assertEqual(again['rejections'][0]['text'], '参照が無い')
            self.assertIsNone(store.get('unknown'))


class InventoryTest(unittest.TestCase):
    def test_inventory_covers_delegate_path(self):
        places = ' '.join(x['place'] for x in MEANING_JUDGMENT_INVENTORY)
        for key in ('deadline', 'files', 'temperature', 'parse_object',
                    'instruction_conflicts'):
            self.assertIn(key, places)
        self.assertTrue(all(x['class'] in ('残す', '撤去', '置換')
                            for x in MEANING_JUDGMENT_INVENTORY))


if __name__ == '__main__':
    unittest.main()
