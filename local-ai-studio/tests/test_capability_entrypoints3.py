# データ操作の共通判定（DESIGN_RECORD §60、設計ID D-01）の回帰テスト。
import unittest
from pathlib import Path

from fastapi import HTTPException

from studio.capability_registry import (authorize_operation,
                                        registry_summary,
                                        require_operation_switch)

ROOT = Path(__file__).resolve().parents[1]
DATA_OPERATIONS = (
    'data.chat_read', 'data.chat_write', 'data.chat_delete',
    'data.chat_import', 'data.export', 'data.document_read',
    'data.document_write', 'data.document_delete', 'data.memory_read',
    'data.memory_write', 'data.project_read', 'data.project_write',
    'data.project_delete')


def _config(operation):
    return {'development': {'capability_operations': {operation: False}}}


class CapabilityDataEntrypointTest(unittest.TestCase):
    def test_data_operations_are_known_switches(self):
        # §60で登録したdata系操作は未知キー扱いにならない。
        for operation in DATA_OPERATIONS:
            decision = authorize_operation(_config(operation), operation)
            self.assertTrue(decision['registered'], operation)
            self.assertFalse(decision['allowed'], operation)
            self.assertEqual(decision['feature_id'], 'data', operation)
            switches = registry_summary(_config(operation))['switches']
            self.assertEqual(switches['disabled_operations'], [operation])
            self.assertEqual(switches['unknown_operations'], [])

    def test_unset_keeps_allowed_and_delete_is_separate(self):
        # 未設定時は既存実効不変。削除だけ止めても読み書きは継続する。
        for operation in DATA_OPERATIONS:
            require_operation_switch({}, operation)
        config = _config('data.chat_delete')
        self.assertTrue(
            authorize_operation(config, 'data.chat_read')['allowed'])
        self.assertTrue(
            authorize_operation(config, 'data.chat_write')['allowed'])
        with self.assertRaises(HTTPException) as caught:
            require_operation_switch(config, 'data.chat_delete')
        self.assertEqual(caught.exception.status_code, 403)
        self.assertIn('data.chat_delete', str(caught.exception.detail))

    def test_feature_switch_blocks_data_operations_only(self):
        config = {'development': {'capability_features': {'data': False}}}
        for operation in DATA_OPERATIONS:
            self.assertFalse(
                authorize_operation(config, operation)['allowed'], operation)
        self.assertTrue(
            authorize_operation(config, 'model.infer')['allowed'])

    def test_entrypoints_use_common_decision(self):
        # 入口対応の棚卸し固定（§60）。対応を外す変更はここで検出される。
        expected = {
            'studio/chats_api.py': (
                "'data.chat_read'", "'data.chat_write'",
                "'data.chat_delete'", "'data.chat_import'",
                "'data.export'", "'task.read'"),
            'studio/chats_projects_api.py': (
                "'data.project_read'", "'data.project_write'",
                "'data.project_delete'", "'data.chat_read'",
                "'data.chat_write'"),
            'studio/attachments_api.py': (
                "'data.document_read'", "'data.document_write'",
                "'data.document_delete'"),
            'studio/memory.py': (
                "'data.memory_read'", "'data.memory_write'",
                "'model.infer'"),
            'studio/ide_api.py': ("'data.chat_read'", "'data.chat_write'"),
        }
        for path, operations in expected.items():
            text = (ROOT / path).read_text(encoding='utf-8')
            self.assertIn('require_operation_switch', text, path)
            for operation in operations:
                self.assertIn(operation, text, path + ' ' + operation)

    def test_recovery_entrypoints_stay_exempt(self):
        # 状態読取・全体ルール設定保存は対象外（診断・復旧を締め出さない）。
        chats = (ROOT / 'studio/chats_api.py').read_text(encoding='utf-8')
        status_body = chats.split("async def status():", 1)[1]
        self.assertNotIn('require_operation_switch',
                         status_body.split('@S.app', 1)[0])
        projects = (ROOT / 'studio/chats_projects_api.py').read_text(
            encoding='utf-8')
        rules_body = projects.split('def set_rules(p: Rules):', 1)[1]
        self.assertNotIn('require_operation_switch', rules_body)


if __name__ == '__main__':
    unittest.main()
