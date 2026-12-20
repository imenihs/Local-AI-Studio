# confirm付与の既存等価部分（CAPABILITY_AUTH_DESIGN §10・§70、D-02）
# の回帰テスト。主体×操作の確認付き許可だけが対象になり、明示拒否が
# 最優先、チャット確認の明示同意でのみ一回実行できる。
import threading
import time
import unittest

from studio.capability_registry import (authorize_alias,
                                        authorize_operation,
                                        registry_summary)
from studio.chat_agent_confirmation import ConfirmationMixin
from studio.ownership import Scope

OPERATOR = Scope('user', owner_id='u1', username='family',
                 role='operator')


def _config(principal_operations=None, **dev):
    development = {'git_tools': True, 'allow_git_push': True,
                   'allow_source_read': True,
                   'workspaces': {'self': 'app', 'project': '.'}}
    development.update(dev)
    if principal_operations is not None:
        development['capability_principal_operations'] = \
            principal_operations
    return {'development': development}


def turn(turn_id, text):
    return {'turn_id': turn_id, 'chat_id': 'chat-1', 'user_text': text}


class Harness(ConfirmationMixin):
    def __init__(self):
        self._pending = {}
        self._pending_lock = threading.Lock()


class CapabilityConfirmGrantTest(unittest.TestCase):
    def test_confirm_blocks_only_that_principal_operation(self):
        config = _config({'user:u1': {'git.push': 'confirm'}})
        decision = authorize_alias(config, 'git_push',
                                   principal_ids=['user:u1'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['confirmation_required'])
        self.assertTrue(any('APPROVAL_REQUIRED' in r
                            for r in decision['reasons']))
        # 他主体・他操作は確認なしで継続する。
        self.assertTrue(authorize_alias(
            config, 'git_push',
            principal_ids=['service:mcp_key'])['allowed'])
        self.assertTrue(authorize_alias(
            config, 'git_status', principal_ids=['user:u1'])['allowed'])
        self.assertTrue(authorize_operation(
            config, 'git.push',
            principal_ids=['user:u1'])['confirmation_required'])

    def test_unset_keeps_existing_effective(self):
        decision = authorize_alias(_config(), 'git_push',
                                   principal_ids=['user:u1'])
        self.assertTrue(decision['allowed'])
        self.assertFalse(decision['confirmation_required'])

    def test_deny_takes_priority_over_confirm(self):
        # 同一主体×操作に拒否とconfirmは同居しないため、資源拒否と
        # スイッチ無効がconfirmより優先することを固定する。
        config = _config({'user:u1': {'git.push': 'confirm'}},
                         capability_operations={'git.push': False})
        decision = authorize_alias(config, 'git_push',
                                   principal_ids=['user:u1'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['switch_blocked'])
        self.assertFalse(decision['confirmation_required'])

    def test_expiry_active_expired_and_invalid(self):
        active = _config({'user:u1': {'git.push': {
            'effect': 'confirm',
            'until': '2999-01-01T00:00:00+09:00'}}})
        self.assertTrue(authorize_alias(
            active, 'git_push',
            principal_ids=['user:u1'])['confirmation_required'])
        expired = _config({'user:u1': {'git.push': {
            'effect': 'confirm',
            'until': '2000-01-01T00:00:00+09:00'}}})
        self.assertTrue(authorize_alias(
            expired, 'git_push', principal_ids=['user:u1'])['allowed'])
        summary = registry_summary(
            expired, extra_known_principals=['user:u1'])
        self.assertEqual(
            summary['principals']['confirm_expired'][0]['principal_id'],
            'user:u1')
        summary = registry_summary(
            active, extra_known_principals=['user:u1'])
        self.assertEqual(
            summary['principals']['confirm'][0]['operation_id'],
            'git.push')
        # 不正なeffect・余分なキーは当該操作だけ実効無効。
        invalid = _config({'user:u1': {'git.push': {
            'effect': 'confirm', 'until': 'not-a-date'}}})
        decision = authorize_alias(invalid, 'git_push',
                                   principal_ids=['user:u1'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['principal_blocked'])
        self.assertTrue(authorize_alias(
            invalid, 'git_status', principal_ids=['user:u1'])['allowed'])

    def test_status_read_is_exempt(self):
        config = _config({'user:u1': {'service.status': 'confirm'}})
        self.assertTrue(authorize_operation(
            config, 'service.status',
            principal_ids=['user:u1'])['allowed'])

    def test_chat_confirmation_flow_without_confirm_arg(self):
        tools = Harness()
        args = {'workspace': 'self'}
        result = tools._capability_confirmation(
            OPERATOR, turn('t1', '状態を見て'), 'git_status', args, False)
        self.assertEqual(result['status'], 'confirmation_required')
        # 同一ターンでは実行できない。
        result = tools._capability_confirmation(
            OPERATOR, turn('t1', 'はい'), 'git_status', dict(args), False)
        self.assertEqual(result['status'], 'confirmation_required')
        # 同意語なしでは実行できず、提示も更新されない。
        result = tools._capability_confirmation(
            OPERATOR, turn('t2', 'どうなってる？'), 'git_status',
            dict(args), False)
        self.assertEqual(result['status'], 'confirmation_required')
        # 引数が変われば同意があっても実行できない。
        result = tools._capability_confirmation(
            OPERATOR, turn('t2', 'はい、実行して'), 'git_status',
            {'workspace': 'project'}, False)
        self.assertEqual(result['status'], 'confirmation_required')
        # 次ターン明示同意＋同一引数で一回だけ実行できる。
        self.assertIsNone(tools._capability_confirmation(
            OPERATOR, turn('t2', 'はい、実行して'), 'git_status',
            dict(args), False))
        result = tools._capability_confirmation(
            OPERATOR, turn('t3', 'はい、実行して'), 'git_status',
            dict(args), False)
        self.assertEqual(result['status'], 'confirmation_required')

    def test_chat_confirmation_expiry(self):
        tools = Harness()
        args = {'workspace': 'self'}
        tools._capability_confirmation(
            OPERATOR, turn('t1', '見て'), 'git_status', args, False)
        for record in tools._pending.values():
            record['created'] = time.time() - 301
        result = tools._capability_confirmation(
            OPERATOR, turn('t2', 'はい、実行して'), 'git_status',
            dict(args), False)
        self.assertEqual(result['status'], 'confirmation_required')

    def test_existing_confirm_tool_handover_no_double_consume(self):
        tools = Harness()
        args = {'workspace': 'self'}
        result = tools._capability_confirmation(
            OPERATOR, turn('t1', 'pushして'), 'git_push', args, True)
        self.assertEqual(result['status'], 'confirmation_required')
        # 同意後はconfirmが引き継がれ、既存確認は同意語判定だけで
        # 通り、保留の二重消費にならない。
        agreed = turn('t2', 'はい、実行して')
        self.assertIsNone(tools._capability_confirmation(
            OPERATOR, agreed, 'git_push', args, True))
        self.assertTrue(args['confirm'])
        tools._require_confirmation(
            OPERATOR, agreed,
            tools._confirmation_key('git_push', args),
            tools._AGREE_WORDS)
        # 引き継ぎ印は一回で消費される。
        with self.assertRaisesRegex(ValueError, '提示記録がありません'):
            tools._require_confirmation(
                OPERATOR, agreed,
                tools._confirmation_key('git_push', args),
                tools._AGREE_WORDS)


if __name__ == '__main__':
    unittest.main()
