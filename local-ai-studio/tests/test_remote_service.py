# 統合サービス（A/C/B入口）のテスト。初期値無効と明示拒否を確認する。
import unittest
from studio07.remote_service import RemoteService

class RemoteServiceTest(unittest.TestCase):
    def test_status_defaults_disabled(self):
        s=RemoteService('.',{}).status()
        self.assertFalse(s['ssh_enabled']);self.assertFalse(s['agent_enabled'])
        self.assertFalse(s['github_enabled']);self.assertFalse(s['permissions_editable_via_api'])
    def test_disabled_methods_refused(self):
        svc=RemoteService('.',{'development':{'remote':{}}})
        with self.assertRaises(ValueError):svc.ssh_operation('x','probe')
        with self.assertRaises(ValueError):svc.agent_submit('a','probe')
        with self.assertRaises(ValueError):svc.github_verify('g','0'*40,'job-1')
    def test_unknown_targets_refused(self):
        svc=RemoteService('.',{'development':{'remote':{'allow_ssh':True,'allow_github_source':True}}})
        with self.assertRaises(ValueError):svc.ssh_operation('nope','probe')
        with self.assertRaises(ValueError):svc.github_verify('nope','0'*40,'job-1')

if __name__=='__main__':unittest.main()
