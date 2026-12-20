# 正規操作レジストリ第一スライス（DESIGN_RECORD §55、D-01）の回帰テスト。
import unittest

from studio.capability_registry import (coverage, descriptors, lookup_alias,
                                        registry_summary)
from studio.mcp_tools import build_mcp_tools


class CapabilityRegistryTest(unittest.TestCase):
    def test_all_mcp_tools_registered(self):
        # 入口追加時にDescriptor登録を忘れるとここで落ちる。
        names = [tool['name'] for tool in build_mcp_tools()]
        cov = coverage(names)
        self.assertEqual(cov['unmapped'], [])
        self.assertEqual(cov['extra'], [])

    def test_alias_unique_and_operation_id_shape(self):
        rows = descriptors()
        self.assertEqual(len(rows), len({r['alias'] for r in rows}))
        for row in rows:
            self.assertIn('.', row['operation_id'])
            self.assertTrue(row['feature_id'])
            self.assertIn(row['effect_class'],
                          ('read', 'write', 'execute', 'external'))

    def test_unknown_alias_not_registered(self):
        result = lookup_alias('no_such_operation')
        self.assertFalse(result['registered'])
        self.assertTrue(result['reason'])

    def test_known_alias_lookup(self):
        result = lookup_alias('git_push')
        self.assertTrue(result['registered'])
        self.assertEqual(result['descriptor']['operation_id'], 'git.push')
        self.assertEqual(result['descriptor']['gates'],
                         ['development:allow_git_push'])

    def test_shadow_matches_permission_state(self):
        config = {'development': {'git_tools': True,
                                  'allow_git_push': True,
                                  'allow_source_read': False}}
        summary = registry_summary(
            config, [t['name'] for t in build_mcp_tools()])
        self.assertEqual(summary['coverage']['unmapped'], [])
        self.assertIn('git_push', summary['shadow']['gate_effective'])
        self.assertIn('read_workspace_source',
                      summary['shadow']['gate_ineffective'])
        # ゲートなし操作は隠さず一覧に出る。
        self.assertIn('delegate_review', summary['shadow']['ungated'])
        self.assertEqual(summary['operation_count'], len(descriptors()))

    def test_shadow_broken_config_does_not_crash(self):
        summary = registry_summary(None)
        self.assertTrue(summary['shadow']['ungated'])
        self.assertEqual(summary['shadow']['gate_effective'], [])


if __name__ == '__main__':
    unittest.main()
