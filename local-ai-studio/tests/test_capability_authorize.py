# 共通判定への切替（DESIGN_RECORD §56、設計ID D-01）の回帰テスト。
import unittest

from studio.capability_registry import authorize_alias, registry_summary


class CapabilityAuthorizeTest(unittest.TestCase):
    def test_all_gate_effective_allows(self):
        config = {'development': {'git_tools': True,
                                  'allow_git_push': True}}
        decision = authorize_alias(config, 'git_push')
        self.assertTrue(decision['registered'])
        self.assertTrue(decision['allowed'])
        self.assertEqual(decision['enforcement'], 'common')
        self.assertEqual(decision['blocked_gates'], [])

    def test_all_gate_ineffective_blocks_with_reason(self):
        config = {'development': {'git_tools': True,
                                  'allow_git_push': False}}
        decision = authorize_alias(config, 'git_push')
        self.assertFalse(decision['allowed'])
        self.assertEqual(decision['blocked_gates'],
                         ['development:allow_git_push'])
        self.assertTrue(decision['reasons'])

    def test_expired_permission_blocks(self):
        config = {'development': {
            'allow_source_read': True,
            'permission_until': {'allow_source_read':
                                 '2000-01-01T00:00:00+00:00'}}}
        decision = authorize_alias(config, 'read_workspace_source')
        self.assertFalse(decision['allowed'])
        self.assertTrue(any('期限切れ' in r for r in decision['reasons']))

    def test_conditional_entry_not_blocked_by_common(self):
        # submit_development_jobはmode依存。auto/directは決定的パッチ
        # 許可なしでも従来どおり通るため、共通判定で止めない。
        decision = authorize_alias({'development': {}},
                                   'submit_development_job')
        self.assertTrue(decision['allowed'])
        self.assertEqual(decision['gate_mode'], 'conditional')
        self.assertEqual(decision['enforcement'], 'legacy')

    def test_supervisor_patch_gate_is_deterministic_only(self):
        # 実ゲートは決定的パッチ許可のみ。監督パッチ許可が無効でも
        # 決定的パッチ許可が有効なら止めない（§56食い違い修正）。
        config = {'development': {'allow_deterministic_patch': True,
                                  'allow_supervisor_patch': False}}
        self.assertTrue(
            authorize_alias(config, 'submit_supervisor_patch')['allowed'])
        config['development']['allow_deterministic_patch'] = False
        self.assertFalse(
            authorize_alias(config, 'submit_supervisor_patch')['allowed'])

    def test_git_read_requires_git_tools(self):
        self.assertFalse(authorize_alias(
            {'development': {'git_tools': False}}, 'git_status')['allowed'])
        self.assertTrue(authorize_alias(
            {'development': {'git_tools': True}}, 'git_status')['allowed'])

    def test_agent_entry_requires_agent_enabled(self):
        self.assertFalse(authorize_alias(
            {'development': {'remote': {}}},
            'agent_submit_operation')['allowed'])
        config = {'development': {'remote': {'agent': {'enabled': True}}}}
        self.assertTrue(
            authorize_alias(config, 'agent_submit_operation')['allowed'])

    def test_unknown_alias_rejected(self):
        decision = authorize_alias({}, 'no_such_operation')
        self.assertFalse(decision['registered'])
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['reasons'])

    def test_ungated_entry_passes_as_none(self):
        decision = authorize_alias({}, 'delegate_review')
        self.assertTrue(decision['allowed'])
        self.assertEqual(decision['gate_mode'], 'none')

    def test_summary_shows_enforcement_scope(self):
        config = {'development': {'git_tools': True,
                                  'allow_git_push': True}}
        summary = registry_summary(config)
        self.assertIn('git_push', summary['shadow']['common_enforced'])
        self.assertIn('submit_development_job',
                      summary['shadow']['conditional'])
        self.assertIn('delegate_review', summary['shadow']['ungated'])
        self.assertNotIn('git_status', summary['shadow']['ungated'])


if __name__ == '__main__':
    unittest.main()
