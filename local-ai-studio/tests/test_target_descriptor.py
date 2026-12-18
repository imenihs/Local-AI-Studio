# 対象・環境の能力表示統一の単体テスト（設計ID E/V、DESIGN_RECORD §26）。
import unittest

from studio.target_descriptor import DESCRIPTOR_VERSION, build_target_descriptors


def _status(**over):
    base = {'ssh_enabled': True, 'ssh_targets': ['target-a'],
            'agent_enabled': True,
            'agents': [{'name': 'agent-a', 'online': False}],
            'github_enabled': False, 'github_sources': ['repo-a']}
    base.update(over)
    return base


class TargetDescriptorTest(unittest.TestCase):
    def test_unified_shape_and_reasons(self):
        targets = build_target_descriptors(_status(), workspaces=['self'])
        by_id = {t['resource_id']: t for t in targets}
        self.assertEqual(set(by_id), {'workspace:self', 'ssh:target-a',
                                      'agent:agent-a', 'github:repo-a'})
        for target in targets:
            self.assertIn('adapter_id', target)
            self.assertIn('capabilities', target)
            self.assertEqual([e['mode'] for e in target['environments']],
                             ['inspect', 'candidate', 'operational'])
            for cap in target['capabilities']:
                if not cap['available']:
                    self.assertTrue(cap['unavailable_reason'])
        # 未接続エージェントは理由付きで未提供、SSHは取得可能。
        agent_caps = {c['operation_id']: c
                      for c in by_id['agent:agent-a']['capabilities']}
        self.assertFalse(agent_caps['source.read']['available'])
        self.assertIn('未接続', agent_caps['source.read']['unavailable_reason'])
        ssh_caps = {c['operation_id']: c
                    for c in by_id['ssh:target-a']['capabilities']}
        self.assertTrue(ssh_caps['source.read']['available'])
        # 任意コマンド実行は実証まで未提供で理由が付く。
        self.assertFalse(ssh_caps['exec.inspect']['available'])
        self.assertIn('実証', ssh_caps['exec.inspect']['unavailable_reason'])
        # GitHubは実行環境ではない。
        gh_caps = {c['operation_id']: c
                   for c in by_id['github:repo-a']['capabilities']}
        self.assertIn('実行環境ではない',
                      gh_caps['exec.test']['unavailable_reason'])

    def test_disabled_method_reason_and_no_secrets(self):
        targets = build_target_descriptors(
            _status(ssh_enabled=False), workspaces=[])
        ssh = [t for t in targets if t['adapter_id'] == 'ssh'][0]
        caps = {c['operation_id']: c for c in ssh['capabilities']}
        self.assertFalse(caps['source.read']['available'])
        self.assertIn('無効', caps['source.read']['unavailable_reason'])
        self.assertEqual(DESCRIPTOR_VERSION, 1)
        # 識別名以外（アドレス・鍵パス等）を持たない。
        self.assertEqual(ssh['endpoint_identity'], 'ssh:target-a')


if __name__ == '__main__':
    unittest.main()
