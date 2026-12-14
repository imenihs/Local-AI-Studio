"""回帰選定とテスト用設定の安全境界。実環境の設定・資格は使用しない。"""
import json
import tempfile
import unittest
from pathlib import Path
from studio.test_runner import select_related_tests, snapshot_self


class RunnerContractTest(unittest.TestCase):
    def test_runner_is_application_module_not_test_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            (base/'tests').mkdir()
            (base/'tests'/'test_regression_scope.py').write_text(
                'from studio.test_runner import select_related_tests\n', encoding='utf-8')
            result=select_related_tests(base,['studio/test_runner.py'],explicit=True)
            self.assertEqual(result['selected_tests'],['test_regression_scope'])

    def test_missing_test_module_is_not_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            (base/'tests').mkdir()
            result=select_related_tests(base,['tests/test_missing.py'],explicit=True)
            self.assertEqual(result['selected_tests'],[])
            self.assertIn('未検証',result['selection_reason'])

    def test_snapshot_uses_only_builtin_workspace_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'src'
            root.mkdir()
            candidate=Path(tmp)/'candidate'
            candidate.mkdir()
            (root/'config.json').write_text(json.dumps({
                'ollama_servers':[], 'development':{'workspaces':{
                    'private':'/not-a-real-user-path'}}}),encoding='utf-8')
            snapshot_self(root,candidate,{'models':{},'development':{
                'workspaces':{'private':'/not-a-real-user-path'},
                'allow_host_test_execution':True}})
            dev=json.loads((candidate/'config.json').read_text(encoding='utf-8'))['development']
            self.assertEqual(dev['workspaces'],{'self':'.','project':'..'})
            self.assertFalse(dev['enabled'])
            self.assertFalse(dev['allow_host_test_execution'])
            self.assertFalse(dev['allow_source_read'])
