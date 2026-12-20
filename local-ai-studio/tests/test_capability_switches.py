# 機能/操作スイッチ（DESIGN_RECORD §57、設計ID D-01）の回帰テスト。
import unittest

from studio.capability_registry import authorize_alias, registry_summary


class CapabilitySwitchTest(unittest.TestCase):
    def test_unset_switches_keep_existing_effective(self):
        # 未設定=有効。既存ゲートの実効は変えない（新規付与ではない）。
        config = {'development': {'git_tools': True,
                                  'allow_git_push': True}}
        decision = authorize_alias(config, 'git_push')
        self.assertTrue(decision['allowed'])
        self.assertFalse(decision['switch_blocked'])
        self.assertTrue(authorize_alias({}, 'delegate_review')['allowed'])

    def test_operation_switch_blocks_ungated_entry(self):
        config = {'development': {
            'capability_operations': {'model.delegate': False}}}
        decision = authorize_alias(config, 'delegate_review')
        self.assertFalse(decision['allowed'])
        self.assertTrue(decision['switch_blocked'])
        self.assertEqual(decision['enforcement'], 'common')
        self.assertTrue(any('model.delegate' in r
                            for r in decision['reasons']))

    def test_operation_switch_blocks_conditional_entry(self):
        config = {'development': {
            'capability_operations': {'candidate.create': False}}}
        decision = authorize_alias(config, 'submit_development_job')
        self.assertFalse(decision['allowed'])
        self.assertEqual(decision['gate_mode'], 'conditional')

    def test_feature_switch_blocks_only_that_feature(self):
        config = {'development': {
            'git_tools': True, 'allow_git_push': True,
            'capability_features': {'git': False}}}
        self.assertFalse(authorize_alias(config, 'git_push')['allowed'])
        self.assertTrue(authorize_alias(config, 'delegate_review')['allowed'])

    def test_explicit_true_keeps_allowed(self):
        config = {'development': {
            'capability_features': {'model': True},
            'capability_operations': {'model.delegate': True}}}
        self.assertTrue(authorize_alias(config, 'delegate_review')['allowed'])

    def test_invalid_value_disables_with_reason(self):
        config = {'development': {
            'capability_operations': {'model.delegate': 'off'}}}
        decision = authorize_alias(config, 'delegate_review')
        self.assertFalse(decision['allowed'])
        self.assertTrue(any('真偽でない' in r for r in decision['reasons']))

    def test_invalid_map_blocks_except_status_read(self):
        config = {'development': {'capability_features': 'git'}}
        self.assertFalse(authorize_alias(config, 'delegate_review')['allowed'])
        # 状態読取は誤設定の診断入口として締め出さない。
        self.assertTrue(
            authorize_alias(config, 'get_development_health')['allowed'])

    def test_status_read_exempt_from_switch(self):
        config = {'development': {
            'capability_features': {'service': False},
            'capability_operations': {'service.status': False}}}
        self.assertTrue(
            authorize_alias(config, 'get_development_health')['allowed'])
        # 同じservice機能でも再起動はスイッチで止まる。
        self.assertFalse(authorize_alias(config, 'studio_restart')['allowed'])

    def test_unknown_switch_keys_listed_not_applied(self):
        config = {'development': {
            'capability_features': {'no_such_feature': False},
            'capability_operations': {'no.such': False}}}
        self.assertTrue(authorize_alias(config, 'delegate_review')['allowed'])
        switches = registry_summary(config)['switches']
        self.assertEqual(switches['unknown_features'], ['no_such_feature'])
        self.assertEqual(switches['unknown_operations'], ['no.such'])

    def test_summary_shows_switch_disabled(self):
        config = {'development': {
            'capability_operations': {'model.delegate': False}}}
        summary = registry_summary(config)
        self.assertIn('delegate_review',
                      summary['shadow']['switch_disabled'])
        self.assertEqual(summary['switches']['disabled_operations'],
                         ['model.delegate'])
        self.assertIn('get_development_health',
                      summary['switches']['exempt_aliases'])


if __name__ == '__main__':
    unittest.main()
