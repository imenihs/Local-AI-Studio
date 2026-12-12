"""Deterministic supervisor patch path.

The supervisor AI specifies exact edits; the local model must not be
consulted, the candidate must stop at needs_review, and the relaxed limits
(file count, failed-parent inheritance, baseline-drift reconciliation) apply
only to this opt-in path.
"""
import asyncio
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from studio.jobs import Jobs


class DeterministicPatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / 'studio'
        self.base.mkdir()
        self.project = Path(self.tmp.name) / 'project'
        self.project.mkdir()
        (self.project / 'a.py').write_text('VALUE = 1\nOTHER = 10\n', encoding='utf-8')
        (self.project / 'b.py').write_text('VALUE = 1\n', encoding='utf-8')
        self.config = {'models': {}, 'development': {
            'enabled': True,
            'allow_deterministic_patch': True,
            'workspaces': {'self': str(self.base), 'project': str(self.project)},
            'test_profiles': {},
        }}
        self.model_calls = []

        async def forbidden_ask(role, prompt):
            self.model_calls.append(role)
            raise AssertionError('local model must not be used: ' + role)

        def db():
            conn = sqlite3.connect(self.base / 'chats.sqlite3')
            conn.row_factory = sqlite3.Row
            return conn

        self.jobs = Jobs(db, self.base, self.config, forbidden_ask)

    def run_job(self, request):
        async def scenario():
            job = self.jobs.submit(request)
            for _ in range(1000):
                row = self.jobs.get(job['id'])
                if row['status'] not in ('queued', 'running'):
                    return row
                await asyncio.sleep(0.01)
            self.fail('job timed out')
        return asyncio.run(scenario())

    def patch(self, patches, files=None, new_files=None, **kw):
        request = {'goal': 'deterministic edit', 'mode': 'deterministic_patch',
                   'workspace': 'project', 'files': files or [],
                   'patches': patches}
        if new_files:
            request['new_files'] = new_files
        request.update(kw)
        return request

    def candidate_text(self, row, name):
        return (Path(row['result']['candidate']) / name).read_text(encoding='utf-8')

    def test_opt_in_required(self):
        self.config['development']['allow_deterministic_patch'] = False
        with self.assertRaisesRegex(ValueError, 'allow_deterministic_patch'):
            self.jobs.submit(self.patch(
                {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}},
                files=['a.py']))

    def test_deterministic_apply_without_model(self):
        row = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]},
             'c.py': {'content': 'VALUE = 3\n'}},
            files=['a.py'], new_files=['c.py']))
        self.assertEqual(row['status'], 'needs_review', row)
        self.assertEqual(self.model_calls, [])
        self.assertFalse(row['result']['model_used'])
        self.assertTrue(row['result']['deterministic'])
        self.assertIn('VALUE = 2', self.candidate_text(row, 'a.py'))
        self.assertIn('VALUE = 3', self.candidate_text(row, 'c.py'))
        # Live source is never promoted by the job itself.
        self.assertIn('VALUE = 1', (self.project / 'a.py').read_text(encoding='utf-8'))
        self.assertFalse((self.project / 'c.py').exists())

    def test_verification_level_none_and_invalid(self):
        row = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}},
            files=['a.py'], verification_level='none'))
        self.assertEqual(row['status'], 'needs_review', row)
        reg = row['result']['verification']['regressions']
        self.assertEqual(reg['test_scope'], 'none')
        self.assertEqual(reg['status'], 'not_applicable')
        self.assertEqual(row['request']['verification_level'], 'none')
        with self.assertRaisesRegex(ValueError, 'verification_level'):
            self.jobs.submit(self.patch(
                {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}},
                files=['a.py'], verification_level='everything'))

    def test_local_review_rejected(self):
        with self.assertRaisesRegex(ValueError, 'never uses the local model'):
            self.jobs.submit(self.patch(
                {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}},
                files=['a.py'], local_review=True))

    def test_file_limit_raised_and_configurable(self):
        names = []
        patches = {}
        for i in range(12):
            name = f'f{i}.py'
            (self.project / name).write_text('VALUE = 1\n', encoding='utf-8')
            names.append(name)
            patches[name] = {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}
        row = self.run_job(self.patch(patches, files=names))
        self.assertEqual(row['status'], 'needs_review', row)
        self.assertEqual(len(row['result']['files']), 12)
        # The same request exceeds a locally lowered limit.
        self.config['development']['supervisor_patch_max_files'] = 4
        with self.assertRaisesRegex(ValueError, '1–4 explicit files'):
            self.jobs.submit(self.patch(patches, files=names))
        # Non-deterministic modes keep the 8-file limit.
        self.config['development']['supervisor_patch_max_files'] = 32
        with self.assertRaisesRegex(ValueError, '1–8 explicit files'):
            self.jobs.submit({'goal': 'x', 'workspace': 'project',
                              'files': names, 'mode': 'auto'})

    def test_failed_parent_inheritance(self):
        # Syntax-broken deterministic patch: verification fails, candidate stays.
        failed = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = ('}]},
             'b.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 5'}]}},
            files=['b.py', 'a.py']))
        self.assertEqual(failed['status'], 'failed', failed)
        # Fix only a.py in the child; b.py change is inherited from the failure.
        row = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'VALUE = (', 'new': 'VALUE = 2'}]}},
            files=['a.py'], parent_job_id=failed['id']))
        self.assertEqual(row['status'], 'needs_review', row)
        self.assertIn('VALUE = 2', self.candidate_text(row, 'a.py'))
        self.assertIn('VALUE = 5', self.candidate_text(row, 'b.py'))
        self.assertEqual(self.model_calls, [])

    def test_failed_parent_without_candidate_is_explicit_error(self):
        failed = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = ('}]}},
            files=['a.py']))
        self.assertEqual(failed['status'], 'failed', failed)
        shutil.rmtree(self.base / '.localai-work' / failed['id'] / 'candidate')
        with self.assertRaisesRegex(ValueError, 'not retained'):
            self.jobs.submit(self.patch(
                {'a.py': {'edits': [{'old': 'VALUE = (', 'new': 'VALUE = 2'}]}},
                files=['a.py'], parent_job_id=failed['id']))

    def test_baseline_drift_unique_anchor_applies_to_live(self):
        parent = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]},
             'b.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 5'}]}},
            files=['a.py', 'b.py']))
        self.assertEqual(parent['status'], 'needs_review', parent)
        # Live source moves on (e.g. a pull): a.py gains a line, b.py changes.
        (self.project / 'a.py').write_text('VALUE = 1\nOTHER = 10\nNEW = 99\n',
                                           encoding='utf-8')
        (self.project / 'b.py').write_text('VALUE = 7\n', encoding='utf-8')
        row = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'OTHER = 10', 'new': 'OTHER = 11'}]}},
            files=['a.py'], parent_job_id=parent['id']))
        self.assertEqual(row['status'], 'needs_review', row)
        text = self.candidate_text(row, 'a.py')
        self.assertIn('OTHER = 11', text)
        self.assertIn('NEW = 99', text)  # live change not rolled back
        self.assertEqual(row['result']['parent_reconciliation'],
                         {'superseded': ['a.py'], 'dropped': ['b.py']})
        # Drifted, unedited b.py inheritance is dropped from scope entirely.
        self.assertNotIn('b.py', row['result']['candidate_hashes'])

    def test_baseline_drift_anchor_mismatch_rejected(self):
        parent = self.run_job(self.patch(
            {'a.py': {'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 2'}]}},
            files=['a.py']))
        self.assertEqual(parent['status'], 'needs_review', parent)
        (self.project / 'a.py').write_text('VALUE = 100\nOTHER = 10\n',
                                           encoding='utf-8')
        # Anchor exists only in the stale parent candidate, not in live source.
        with self.assertRaisesRegex(ValueError, 'does not match current live source'):
            self.jobs.submit(self.patch(
                {'a.py': {'edits': [{'old': 'VALUE = 2', 'new': 'VALUE = 3'}]}},
                files=['a.py'], parent_job_id=parent['id']))


if __name__ == '__main__':
    unittest.main()
