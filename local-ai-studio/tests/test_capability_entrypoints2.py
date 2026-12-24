# IDE入口・推論入口・Web UI管理面の共通判定（機能別認可設計 §59、
# 設計ID D-01）の回帰テスト。
import unittest
from pathlib import Path

from fastapi import HTTPException

from studio.capability_registry import (authorize_operation,
                                        registry_summary,
                                        require_operation_switch)

ROOT = Path(__file__).resolve().parents[1]


def _config(operation):
    return {'development': {'capability_operations': {operation: False}}}


class CapabilityEntrypoint2Test(unittest.TestCase):
    def test_new_operations_are_known_switches(self):
        # §59で登録した正規操作は未知キー扱いにならない。
        for operation in ('model.infer', 'model.update', 'service.backup',
                          'service.agent_register', 'service.agent_revoke',
                          'admin.user_manage', 'admin.resource_assign',
                          'admin.audit_read'):
            decision = authorize_operation(_config(operation), operation)
            self.assertTrue(decision['registered'], operation)
            self.assertFalse(decision['allowed'], operation)
            switches = registry_summary(_config(operation))['switches']
            self.assertEqual(switches['disabled_operations'], [operation])
            self.assertEqual(switches['unknown_operations'], [])

    def test_unset_keeps_allowed_and_helper_raises_with_reason(self):
        # 未設定時は既存実効不変。明示無効だけ理由付き403で止まる。
        require_operation_switch({}, 'model.infer')
        require_operation_switch(None, 'admin.user_manage')
        with self.assertRaises(HTTPException) as caught:
            require_operation_switch(_config('model.infer'), 'model.infer')
        self.assertEqual(caught.exception.status_code, 403)
        self.assertIn('model.infer', str(caught.exception.detail))

    def test_feature_switch_blocks_new_operations(self):
        config = {'development': {'capability_features': {'admin': False}}}
        self.assertFalse(
            authorize_operation(config, 'admin.audit_read')['allowed'])
        self.assertTrue(
            authorize_operation(config, 'model.infer')['allowed'])

    def test_entrypoints_use_common_decision(self):
        # 入口対応の棚卸し固定（§59）。対応を外す変更はここで検出される。
        expected = {
            'studio/ide_api.py': ("'model.diagnostics'", "'model.infer'"),
            'studio/openai_api.py': ("'model.diagnostics'", "'model.infer'"),
            'studio/chats_api.py': ("'model.infer'",),
            'studio/backup_api.py': ("'service.backup'",),
            'studio/audit_api.py': ("'admin.audit_read'",),
            'studio/model_updates_api.py': ("'model.update'",),
            'studio/resource_grants_api.py': ("'admin.resource_assign'",),
            'studio/users_api.py': ("'admin.user_manage'",),
            'studio/invite_accept.py': ("'admin.user_manage'",),
            'studio/integration.py': ("'release.apply'",
                                      "'service.agent_register'",
                                      "'service.agent_revoke'"),
        }
        for path, operations in expected.items():
            source = (ROOT / path).read_text(encoding='utf-8')
            for operation in operations:
                self.assertIn(operation, source, path)
            self.assertTrue(
                'require_operation_switch' in source
                or '_require_operation' in source, path)

    def test_recovery_entrypoints_stay_exempt(self):
        # 状態読取・認証・設定保存へ配線していないことの固定（§59）。
        # 診断・復旧を締め出さないための対象外であり、ここへ
        # スイッチを足す変更は設計改訂なしに通らない。
        integration = (ROOT / 'studio' / 'integration.py').read_text(
            encoding='utf-8')
        settings_put = integration.split(
            "def remote_settings_put", 1)[1].split("def ", 1)[0]
        self.assertNotIn('_require_operation', settings_put)
        self.assertNotIn('_require_capability', settings_put)
        user_auth = (ROOT / 'studio' / 'user_auth.py').read_text(
            encoding='utf-8')
        users_api = (ROOT / 'studio' / 'users_api.py').read_text(
            encoding='utf-8')
        for source, handler in ((user_auth, 'def login'),
                                (user_auth, 'def logout'),
                                (user_auth, 'def me'),
                                (user_auth, 'def change_password'),
                                (users_api, 'def users_list')):
            body = source.split(handler, 1)[1].split(
                '@S.app.', 1)[0]
            self.assertNotIn('require_operation_switch', body, handler)


if __name__ == '__main__':
    unittest.main()
