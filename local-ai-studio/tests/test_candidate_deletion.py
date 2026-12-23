"""候補でのファイルの削除と改名（実行能力設計 §82、設計ID A-02）。

ジョブの投入から、候補・差分・継承・正式反映・復旧までを通して確かめる。
"""
import asyncio
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.capability_principals import use_principal_ids
from studio.jobs import Jobs
from studio.promotion import promote_candidate, rollback_candidate

ROOT = Path(__file__).resolve().parent.parent
EDIT = {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}


class DeletionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        top = Path(self.tmp.name).resolve()
        self.base, self.project = top / 'studio', top / 'project'
        self.base.mkdir()
        self.project.mkdir()
        shutil.copy2(ROOT / 'release_guard.py', self.base)
        self.write('a.py', b'VALUE = 1\r\nOTHER = 10\r\n')
        self.write('b.py', b'VALUE = 1\n')
        self.config = {'models': {}, 'development': {
            'enabled': True, 'allow_deterministic_patch': True,
            'allow_supervisor_patch': True, 'allow_source_read': True,
            'workspaces': {'self': str(self.base),
                           'project': str(self.project)}}}

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn

        async def ask(role, prompt):
            raise AssertionError('モデルは使わない')
        self.jobs = Jobs(db, self.base, self.config, ask)

    def write(self, name, data):
        (self.project / name).write_bytes(data)

    def live(self):
        return {p.name: p.read_bytes() for p in self.project.iterdir()}

    def request(self, deleted, files=(), new_files=(), patches=None, **kw):
        return {'goal': '整理', 'mode': 'deterministic_patch',
                'workspace': 'project', 'files': list(files),
                'new_files': list(new_files), 'deleted_files': deleted,
                'patches': patches or {}, **kw}

    def run_job(self, request):
        async def scenario():
            job = self.jobs.submit(request)
            for _ in range(2000):
                row = self.jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('job timed out')
        return asyncio.run(scenario())

    def reviewed(self, *args, **kw):
        row = self.run_job(self.request(*args, **kw))
        self.assertEqual(row['status'], 'needs_review', row)
        return row

    def refused(self, message, *args, **kw):
        with self.assertRaisesRegex(ValueError, message):
            self.jobs.submit(self.request(*args, **kw))

    def candidate(self, row):
        return Path(row['result']['candidate'])

    def promote(self, row):
        return promote_candidate(
            self.base, row['id'], row['result']['diff_hash'])

    def test_delete_stays_in_the_candidate_until_promotion(self):
        before = self.live()
        row = self.reviewed(['a.py'], files=['b.py'], patches={'b.py': EDIT})
        self.assertEqual(self.live(), before)
        self.assertFalse((self.candidate(row) / 'a.py').exists())
        self.assertEqual(row['result']['deleted_files'], ['a.py'])
        self.assertEqual(sorted(row['result']['files']), ['a.py', 'b.py'])
        diff = self.jobs.diff(row['id'])['text']
        self.assertIn('--- a/a.py\n+++ /dev/null\n', diff)
        self.assertIn('-OTHER = 10', diff)
        check = next(c for c in row['result']['verification']['checks']
                     if c['file'] == 'a.py')
        self.assertEqual(check['status'], 'not_applicable')
        with self.assertRaisesRegex(ValueError, '候補で消すファイル'):
            self.jobs.candidate_source(row['id'], 'a.py')

        self.assertEqual(sorted(self.promote(row)['changed']),
                         ['a.py', 'b.py'])
        self.assertEqual(self.live(), {'b.py': b'VALUE = 2\n'})
        rollback_candidate(self.base, row['id'])
        self.assertEqual(self.live(), before)

    def test_only_deletion_and_empty_file(self):
        self.write('empty.txt', b'')
        row = self.reviewed(['empty.txt'])
        self.assertIn('--- a/empty.txt\n+++ /dev/null\n',
                      self.jobs.diff(row['id'])['text'])
        self.promote(row)
        self.assertNotIn('empty.txt', self.live())

    def test_rename_keeps_every_byte(self):
        raw = b'\xef\xbb\xbfVALUE = 1\r\nLAST = 1'
        self.write('a.py', raw)
        row = self.reviewed(['a.py'], new_files=['c.py'], patches={
            'c.py': {'from': 'a.py', 'edits': []}})
        self.promote(row)
        self.assertEqual(self.live(), {'b.py': b'VALUE = 1\n', 'c.py': raw})

    def test_rename_with_edits_keeps_line_endings(self):
        row = self.reviewed(['a.py'], new_files=['c.py'], patches={
            'c.py': {'from': 'a.py', **EDIT}})
        self.assertEqual((self.candidate(row) / 'c.py').read_bytes(),
                         b'VALUE = 2\r\nOTHER = 10\r\n')

    def test_bad_requests_are_refused_before_a_job_exists(self):
        self.config['development']['allow_auto_promote'] = True
        self.refused('File not found', ['none.py'])
        self.refused('Duplicate', ['a.py'], files=['a.py'],
                     patches={'a.py': EDIT})
        self.refused('改名は', ['b.py'], new_files=['c.py'], patches={
            'c.py': {'from': 'a.py', 'edits': []}})
        self.refused('exactly once|Edit', ['a.py'], new_files=['c.py'],
                     patches={'c.py': {'from': 'a.py', 'edits': [
                         {'old': 'NONE', 'new': 'x'}]}})
        self.refused('not permitted|excluded', ['config.json'])
        self.refused('auto_promote にできません', ['a.py'],
                     auto_promote=True, verification_level='related')
        for mode in ('auto', 'direct'):
            self.refused('patch', ['a.py'], mode=mode, plan='p',
                         acceptance='a')
        self.write('bin.txt', b'\xff\xfe\x00')
        with self.assertRaises(ValueError):
            self.jobs.submit(self.request(['bin.txt']))
        self.assertEqual(self.jobs.list(), [])

    def test_switches_stop_deletion_only(self):
        for rules in ({'capability_operations': {
                'candidate.delete_path': False}},
                {'capability_resource_operations': {'workspace:project': {
                    'candidate.delete_path': False}}}):
            with self.subTest(rules=rules), \
                    patch.dict(self.config['development'], rules):
                self.refused('共通判定で停止', ['a.py'])
                self.assertEqual(self.run_job(self.request(
                    [], files=['b.py'], patches={'b.py': EDIT}))['status'],
                    'needs_review')

    def test_one_caller_can_be_stopped(self):
        self.config['development']['capability_principal_operations'] = {
            'service:mcp_key': {'candidate.delete_path': False}}
        with use_principal_ids(['service:mcp_key']):
            self.refused('共通判定で停止', ['a.py'])
        with use_principal_ids(['service:api_key']):
            self.reviewed(['a.py'])

    def test_existing_regression_test_needs_the_test_permission(self):
        (self.base / 'tests').mkdir()
        (self.base / 'tests' / 'test_x.py').write_text('X = 1\n')
        self.refused('regression tests protected', ['tests/test_x.py'],
                     workspace='self')

    def test_child_keeps_the_deletion_of_its_parent(self):
        parent = self.reviewed(['a.py'])
        child = self.reviewed([], files=['b.py'], patches={'b.py': EDIT},
                              parent_job_id=parent['id'])
        self.assertEqual(child['result']['deleted_files'], ['a.py'])
        self.promote(child)
        self.assertEqual(self.live(), {'b.py': b'VALUE = 2\n'})

    def test_child_can_delete_what_the_parent_created(self):
        parent = self.reviewed([], new_files=['c.py'], patches={
            'c.py': {'content': 'NEW = 1\n'}})
        child = self.reviewed(['c.py'], files=['b.py'],
                              patches={'b.py': EDIT},
                              parent_job_id=parent['id'])
        self.assertEqual(child['result']['files'], ['b.py'])
        self.promote(child)
        self.assertNotIn('c.py', self.live())

    def test_child_cannot_revive_or_reuse_a_deleted_file(self):
        parent = self.reviewed(['a.py'])['id']
        for kw in ({'deleted': ['a.py']},
                   {'deleted': [], 'files': ['a.py'],
                    'patches': {'a.py': EDIT}},
                   {'deleted': [], 'new_files': ['a.py'],
                    'patches': {'a.py': {'content': 'x = 1\n'}}}):
            self.refused('親候補で消した', parent_job_id=parent, **kw)

    def test_inherited_deletion_never_auto_promotes(self):
        self.config['development']['allow_auto_promote'] = True
        parent = self.reviewed(['a.py'])['id']
        self.refused('auto_promote にできません', [], files=['b.py'],
                     patches={'b.py': EDIT}, parent_job_id=parent,
                     auto_promote=True)

    def test_half_of_a_rename_is_never_inherited(self):
        parent = self.reviewed(['a.py'], new_files=['c.py'], patches={
            'c.py': {'from': 'a.py', 'edits': []}})['id']
        self.write('a.py', b'VALUE = 5\n')
        self.refused('元の場所で変わって', [], files=['b.py'],
                     patches={'b.py': EDIT}, parent_job_id=parent)

    def test_changed_source_is_not_deleted(self):
        row = self.reviewed(['a.py'])
        self.write('a.py', b'VALUE = 5\n')
        with self.assertRaisesRegex(RuntimeError, 'Source changed'):
            self.promote(row)
        self.assertEqual(self.live()['a.py'], b'VALUE = 5\n')

    def test_missing_candidate_file_is_not_read_as_deletion(self):
        row = self.reviewed([], files=['b.py'], patches={'b.py': EDIT})
        (self.candidate(row) / 'b.py').unlink()
        with self.assertRaisesRegex(RuntimeError, 'Candidate changed'):
            self.promote(row)
        self.assertEqual(self.live()['b.py'], b'VALUE = 1\n')

    def test_revived_candidate_file_is_not_promoted(self):
        row = self.reviewed(['a.py'])
        (self.candidate(row) / 'a.py').write_bytes(b'')
        with self.assertRaisesRegex(RuntimeError, 'Candidate changed'):
            self.promote(row)
        self.assertIn('a.py', self.live())

    def test_failed_delete_is_undone(self):
        row = self.reviewed(['a.py'], new_files=['c.py'], patches={
            'c.py': {'from': 'a.py', 'edits': []}})
        before, real = self.live(), Path.unlink

        def unlink(path, *args, **kw):
            if path == self.project / 'a.py':
                raise PermissionError('in use')
            return real(path, *args, **kw)
        with patch.object(Path, 'unlink', unlink), \
                self.assertRaisesRegex(RuntimeError, '元に戻しました.*in use'):
            self.promote(row)
        self.assertEqual(self.live(), before)

    def test_retry_repeats_the_deletion(self):
        row = self.reviewed(['a.py'])
        conn = sqlite3.connect(self.base / 'chats.sqlite3')
        conn.execute("UPDATE dev_jobs SET status='failed'")
        conn.commit()
        conn.close()
        submitted = []
        with patch.object(self.jobs, '_start',
                          lambda id, root, req: submitted.append(req)):
            self.jobs.retry(row['id'])
        self.assertEqual(submitted[0]['deleted_files'], ['a.py'])


if __name__ == '__main__':
    unittest.main()
