"""保存の処理は1つで、使用中のファイルを少し待つ（全体共通 §128）。"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import local_config
import merge_config
import migrate_config_local
from agent import shared_files
from agent.shared_files import write_file
from agent.shared_text import is_secret_path
from studio import full_regression
from studio.remote_settings import RemoteSettingsStore

ROOT = Path(__file__).resolve().parents[1]


class SharedFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_waits_while_the_file_is_held(self):
        path = self.base / 'a.json'
        path.write_text('old', encoding='utf-8')
        handle = open(path, 'rb')
        timer = threading.Timer(0.2, handle.close)
        timer.start()
        self.addCleanup(timer.join)
        write_file(path, '新しい\n')
        self.assertEqual(path.read_bytes(), '新しい\n'.encode('utf-8'))
        self.assertEqual(os.listdir(self.base), ['a.json'])

    def test_keeps_the_old_file_when_it_stays_held(self):
        path = self.base / 'a.json'
        path.write_text('old', encoding='utf-8')
        with patch.object(shared_files.os, 'replace', side_effect=PermissionError), \
                self.assertRaises(PermissionError):
            write_file(path, 'new', seconds=0.02)
        self.assertEqual(path.read_text(encoding='utf-8'), 'old')
        self.assertEqual(os.listdir(self.base), ['a.json'])

    def test_half_written_settings_stay_secret(self):
        self.assertTrue(is_secret_path('config.local.json.ab12.tmp'))

    def test_busy_state_is_not_called_corrupt(self):
        full_regression._save_state(self.base, full_regression._default_state())
        real, left = Path.read_text, [2]

        def read(path, *args, **kwargs):
            if left[0]:
                left[0] -= 1
                raise PermissionError
            return real(path, *args, **kwargs)
        with patch.object(Path, 'read_text', read):
            self.assertFalse(full_regression.load_state(self.base)['corrupt'])

    def test_no_one_else_replaces_files(self):
        # ここに無い置き換えは、共通の処理を通らず、使用中だと失敗する。
        # SSH で送るものと復旧の道具は、単体で動く必要がある。
        allowed = {'agent/shared_files.py', 'studio/backup.py',
                   'studio/record_store.py', 'release_guard.py',
                   'agent/agent_common.py', 'agent/resident.py',
                   'agent/resident_runtime.py', 'studio/studio_control.py',
                   'studio/remote_agent/fragments/check_ops.py',
                   'studio/remote_agent/fragments/worktree_ops.py'}
        files = [*ROOT.glob('*.py'), *(ROOT / 'agent').rglob('*.py'),
                 *(ROOT / 'studio').rglob('*.py')]
        self.assertGreater(len(files), 100)
        found = {f.relative_to(ROOT).as_posix() for f in files
                 if 'os.replace(' in f.read_text(encoding='utf-8')}
        self.assertLessEqual(found, allowed)


class OneMerge(unittest.TestCase):
    def test_tools_use_the_same_function(self):
        self.assertIs(merge_config.merge, local_config.merge)
        self.assertIs(migrate_config_local.merge, local_config.merge)

    def test_saved_settings_read_back_like_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            group = {'a': {'host': 'x'}, 'b': {'host': 'y'}}
            (base / 'config.json').write_text(json.dumps({'development': {
                'remote': {'ssh_targets': group}}}), encoding='utf-8')
            (base / 'config.local.json').write_text(json.dumps({'development': {
                'remote': {'ssh_targets': {'a': None}}}}), encoding='utf-8')
            self.assertEqual(RemoteSettingsStore(base).load_merged_config(),
                             local_config.load(base))


if __name__ == '__main__':
    unittest.main()
