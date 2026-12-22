# confirm付与の既存等価部分（CAPABILITY_AUTH_DESIGN §10・§70、D-02）
# の回帰テスト。主体×操作の確認付き許可だけが対象になり、明示拒否が
# 最優先、チャット確認の明示同意でのみ一回実行できる。
import unittest

from tests.approval_helpers import attach, run_approved
from studio.capability_registry import (authorize_alias,
                                        authorize_operation,
                                        registry_summary)
from tests.test_chat_agent_stage3 import ADMIN, make_tools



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

    def grant_tools(self, operation):
        tools, git, remote, audit = make_tools()
        # 共有のCONFIGを書き換えず、このテストだけの設定にする。
        tools.config = _config({'user:admin-id': {operation: 'confirm'}},
                               enabled=True)
        attach(tools)
        return tools, git

    def test_grant_applies_to_tool_without_own_confirmation(self):
        tools, _ = self.grant_tools('git.status')
        shown = tools.execute(ADMIN, 'git_status', {}, turn=turn('t1', '見て'))
        self.assertEqual(shown['status'], 'confirmation_required')
        again = tools.execute(ADMIN, 'git_status', {'confirm': True},
                              turn=turn('t2', 'はい、実行して'))
        self.assertEqual(again['status'], 'confirmation_required')
        result = run_approved(tools, ADMIN, 'git_status', {},
                              turn('t3', ''))
        self.assertIn('main', result['status'])

    def test_grant_and_own_confirmation_ask_only_once(self):
        tools, git = self.grant_tools('git.push')
        result = run_approved(tools, ADMIN, 'git_push', {}, turn('t1', ''))
        self.assertEqual(result['kind'], 'git_push')
        self.assertEqual(len(tools.approvals.list(ADMIN)), 1)

    def test_approval_status_stays_readable_when_status_needs_confirm(self):
        # 承認要求の照会まで承認待ちにすると、状態を確かめられなくなる。
        tools, _ = self.grant_tools('service.status')
        result = tools.execute(
            ADMIN, 'get_approval_request', {'approval_request_id': 'x'},
            turn=turn('t1', ''))
        self.assertIn('見つかりません', result['error'])


if __name__ == '__main__':
    unittest.main()
