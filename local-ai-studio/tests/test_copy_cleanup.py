# -*- coding: utf-8 -*-
"""判断の済んだ候補の写しの片づけ（自律作業設計 §5.2、I-03・U-01）。

本物の候補を作り、消してよいものだけが消えることと、消した後も差分・継承・
反映を元に戻す操作が使えることを確かめる。
"""
import json
import os
import subprocess
import threading
import time
import unittest
from contextlib import closing

from studio import copy_cleanup
from studio.remote_settings import SettingsError, validate_remote_settings
from tests import test_candidate_contract as base

DAY = 86400


class CopyCleanupTest(unittest.TestCase):
    for _name in ('post', 'get', 'wait', 'direct', 'patch_request', 'tearDown',
                  'setUp', 'candidate', 'mcp', 'chat', 'op', 'codes', 'act',
                  'promote'):
        locals()[_name] = base.ContractTest.__dict__[_name]
    del _name

    def make(self, **kw):
        """候補を1つ作り、テスト用の写しに見立てたファイルを足す。"""
        row = self.candidate(**kw)
        folder = self.base / '.localai-work' / row['id']
        extra = folder / 'candidate' / 'copied' / 'deep' / 'big.txt'
        extra.parent.mkdir(parents=True)
        extra.write_text('x' * 1000, encoding='utf-8')
        return row, folder, extra

    def cleaner(self, later=15, days=None):
        cleaner = copy_cleanup.CopyCleaner(
            self.base, self.m.dev_jobs,
            lambda: {'development': {'remote': {
                copy_cleanup.SETTING: days} if days else {}}},
            clock=lambda: time.time() + later * DAY)
        return cleaner

    def reject(self, row):
        self.act(row['id'], 'reject', reason='使わない').raise_for_status()

    def set_status(self, job_id, **fields):
        with closing(self.m.dev_jobs.db()) as c:
            for key, value in fields.items():
                c.execute('UPDATE dev_jobs SET %s=? WHERE id=?' % key,
                          (value, job_id))
            c.commit()

    def test_only_decided_candidates_are_cleaned(self):
        waiting = self.make()
        rejected = self.make()
        self.reject(rejected[0])
        failed, cancelled, interrupted = self.make(), self.make(), self.make()
        self.set_status(failed[0]['id'], status='failed')
        self.set_status(cancelled[0]['id'], status='cancelled')
        self.set_status(interrupted[0]['id'], status='interrupted')
        broken = self.make()
        (broken[1] / 'promotion.json').write_text('{', encoding='utf-8')
        applying = self.make()
        (applying[1] / 'promotion.json').write_text(json.dumps(
            {'status': 'applying', 'changed': ['sample.py']}),
            encoding='utf-8')
        applied = self.make()
        self.promote(applied[0]).raise_for_status()
        # 反映した後は、残りの候補が「古い候補」になる。どちらも残す。
        done = self.cleaner().run_once()
        self.assertEqual((done['candidates'], done['left'], done['failed']),
                         (3, 0, 0), done)
        self.assertGreaterEqual(done['bytes'], 3000)
        for made in (rejected, failed, applied):
            self.assertFalse(made[2].exists())
            self.assertFalse((made[1] / 'candidate' / 'copied').exists())
            self.assertTrue((made[1] / 'candidate' / 'sample.py').is_file())
            self.assertTrue((made[1] / 'changes.diff').is_file())
            self.assertTrue((made[1] / 'manifest.json').is_file())
        for made in (waiting, cancelled, interrupted, broken, applying):
            self.assertTrue(made[2].is_file())
        # 済んだものは、次の回に数えない。
        self.assertEqual(self.cleaner().run_once()['candidates'], 0)

    def test_days_count_from_the_decision(self):
        row, _folder, extra = self.make()
        self.set_status(row['id'], updated=time.time() - 100 * DAY)
        self.reject(row)
        self.assertEqual(self.cleaner(later=13).run_once()['candidates'], 0)
        self.assertTrue(extra.is_file())
        self.assertEqual(
            self.cleaner(later=13, days=12).run_once()['candidates'], 1)

    def test_everything_but_tests_still_works(self):
        row, folder, _extra = self.make()
        self.promote(row).raise_for_status()
        self.cleaner().run_once()
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'exec.test'), ['COPY_REMOVED'])
        self.assertEqual(self.codes(now, 'candidate.read'), [])
        self.assertIn('return 2',
                      self.get('jobs/' + row['id'] + '/diff')['text'])
        with self.assertRaisesRegex(ValueError, '片づけました'):
            self.m.dev_jobs.chat_agent._test_request({'id': row['id']})
        with self.assertRaisesRegex(ValueError, '片づけました'):
            self.m.dev_jobs.chat_agent.start_tests(
                self.m.dev_jobs.get(row['id']), None, None, 'self', None)
        self.act(row['id'], 'rollback').raise_for_status()
        self.assertIn('return 1', self.live.read_text(encoding='utf-8'))

    def test_failed_candidate_can_still_be_inherited(self):
        row, _folder, _extra = self.make()
        self.set_status(row['id'], status='failed')
        self.cleaner().run_once()
        plan = self.m.dev_jobs.parent_plan(
            row['id'], self.base, deterministic=True)
        self.assertEqual(plan['inherit'], ['sample.py'])

    def test_running_test_keeps_the_copy(self):
        row, folder, extra = self.make()
        self.reject(row)
        release, agent = threading.Event(), self.m.dev_jobs.chat_agent
        agent.test_executor = lambda *_: release.wait(10) and {
            'status': 'pass'}
        try:
            run = agent.start_tests(row, None, None, 'self', None)
            self.assertEqual(self.cleaner().run_once()['candidates'], 0)
            self.assertTrue(extra.is_file())
            self.assertFalse((folder / copy_cleanup.MARK).exists())
        finally:
            release.set()
        end = time.monotonic() + 10
        while agent._test_runs[run['test_run_id']]['status'] == 'running' \
                and time.monotonic() < end:
            time.sleep(.02)
        self.assertEqual(self.cleaner().run_once()['candidates'], 1)

    def test_unreadable_manifest_and_missing_manifest(self):
        bad, early, odd = self.make(), self.make(), self.make()
        for made in (bad, early, odd):
            self.set_status(made[0]['id'], status='failed')
        (bad[1] / 'manifest.json').write_text('{"files":', encoding='utf-8')
        (early[1] / 'manifest.json').unlink()
        (odd[1] / 'manifest.json').write_text('{"files":{}}',
                                              encoding='utf-8')
        self.assertEqual(self.cleaner().run_once()['candidates'], 1)
        # 何を変えたか分からないものは消さない。写している途中で失敗したもの
        # （manifest がまだ無い）は、全部が写し。
        self.assertTrue(bad[2].is_file() and odd[2].is_file())
        self.assertFalse(early[2].exists())

    def test_link_is_not_followed_and_locked_file_is_retried(self):
        row, folder, extra = self.make()
        self.reject(row)
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'keep.txt').write_text('keep', encoding='utf-8')
        link = folder / 'candidate' / 'copied' / 'link'
        if os.name == 'nt':
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(link),
                            str(outside)], check=True, capture_output=True)
        else:
            link.symlink_to(outside, target_is_directory=True)
        os.chmod(extra, 0o444)      # 読取専用は消す
        done = self.cleaner().run_once()
        self.assertEqual((done['candidates'], done['left']), (1, 1))
        self.assertFalse(extra.exists())
        self.assertTrue((outside / 'keep.txt').is_file())
        # 消し残しがある候補は、次の回にもう一度行う。
        os.rmdir(link) if os.name == 'nt' else link.unlink()
        done = self.cleaner().run_once()
        self.assertEqual((done['candidates'], done['left']), (1, 0))
        self.assertEqual(self.cleaner().run_once()['candidates'], 0)

    def test_bad_setting_removes_nothing(self):
        row, _folder, extra = self.make()
        self.reject(row)
        for days in (True, 'x', -1, 99999):
            cleaner = self.cleaner(days=days)
            with self.assertRaises(ValueError):
                cleaner.run_once()
            self.assertIn(copy_cleanup.SETTING, cleaner.status()['error'])
        self.assertTrue(extra.is_file())

    def test_runs_once_a_day_and_soon_after_shortening(self):
        now = [time.time()]
        setting = {copy_cleanup.SETTING: 14}
        cleaner = copy_cleanup.CopyCleaner(
            self.base, self.m.dev_jobs,
            lambda: {'development': {'remote': setting}},
            clock=lambda: now[0])
        self.make()
        self.assertFalse(cleaner.due())     # 起動の直後は待つ
        now[0] += 601
        self.assertTrue(cleaner.due())
        cleaner.run_once()
        self.assertFalse(cleaner.due())
        setting[copy_cleanup.SETTING] = 20
        self.assertFalse(cleaner.due())
        setting[copy_cleanup.SETTING] = 7
        self.assertTrue(cleaner.due())
        cleaner.run_once()
        self.assertFalse(cleaner.due())
        now[0] += DAY
        self.assertTrue(cleaner.due())

    def test_setting_and_status_reach_the_screen(self):
        remote = self.near.get('/api/v1/remote/settings').json()['remote']
        self.assertEqual(remote[copy_cleanup.SETTING], 14)
        remote[copy_cleanup.SETTING] = 30
        self.near.put('/api/v1/remote/settings', json={
            'remote': remote, 'confirm': True}).raise_for_status()
        state = self.near.get('/api/v1/remote/status').json()[
            'candidate_copies']
        self.assertEqual((state['retention_days'], state['last_run'],
                          state['error']), (30, None, None))
        self.assertTrue(state['next_run_at'])
        for bad in (0, '14', True, 3651):
            with self.assertRaises(SettingsError):
                validate_remote_settings({copy_cleanup.SETTING: bad})


if __name__ == '__main__':
    unittest.main()
