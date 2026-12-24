# -*- coding: utf-8 -*-
"""候補の共通の契約（実行能力設計 §95、設計ID H-02）。

本物の候補・HTTP・MCP・チャットの道具で、同じ候補が同じように見えることと、
表示した理由と実際に断る理由が同じことを確かめる。
"""
import json
import shutil
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from studio import candidate_contract as contract
from studio.capability_registry import _known_operations
from studio.chat_agent import ALL_TOOLS
from studio.mcp_tools import build_mcp_tools
from studio.ownership import Scope
from tests import test_v073 as v073

ROOT = Path(__file__).resolve().parents[1]


class ContractTest(unittest.TestCase):
    # 実DB・実候補フォルダ・HTTPで動かす土台だけを借りる（試験は引き継がない）。
    post = v073.TestIntegrated.post
    get = v073.TestIntegrated.get
    wait = v073.TestIntegrated.wait
    direct = v073.TestIntegrated.direct
    patch_request = v073.TestIntegrated.patch_request
    tearDown = v073.TestIntegrated.tearDown

    def setUp(self):
        v073.TestIntegrated.setUp(self)
        shutil.copy2(ROOT / 'release_guard.py', self.base)
        self.m.CONFIG['development']['allow_deterministic_patch'] = True
        self.live = self.base / 'sample.py'
        # 正式反映と復旧は、許可した範囲から直接来た要求だけが通る。
        self.near = TestClient(self.m.app, client=('127.0.0.1', 50000))
        self.near.headers.update(self.c.headers)

    def candidate(self, **kw):
        row = self.wait('jobs/' + self.post(
            'jobs', self.patch_request(**kw))['id'])
        self.assertEqual(row['status'], 'needs_review', row)
        return row

    def mcp(self, job_id):
        reply = self.c.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
                'name': 'get_development_job', 'arguments': {'id': job_id}}})
        return json.loads(reply.json()['result']['content'][0]['text'])

    def chat(self, job_id, tool='get_development_job'):
        return self.m.dev_jobs.chat_agent.execute(
            Scope('shared'), tool, {'id': job_id})

    @staticmethod
    def op(row, operation):
        return next(o for o in row['contract']['operations']
                    if o['operation'] == operation)

    def codes(self, row, operation):
        found = self.op(row, operation)
        self.assertEqual(found['possible'], not found['blockers'])
        return [b['code'] for b in found['blockers']]

    def act(self, job_id, action, **body):
        return self.near.post(f'/api/v1/dev/jobs/{job_id}/{action}',
                              json={'confirm': True, **body})

    def promote(self, row):
        return self.act(row['id'], 'promote',
                        diff_hash=row['result']['diff_hash'])

    def test_every_entry_describes_the_same_candidate(self):
        row = self.candidate()
        views = [row, self.mcp(row['id']), self.chat(row['id'])]
        for view in views:
            found = view['contract']
            self.assertEqual(found['target'], 'workspace:self')
            self.assertEqual(found['state'], 'awaiting_review')
            self.assertEqual(found['diff_hash'], row['result']['diff_hash'])
            change, = found['changes']
            self.assertEqual((change['path'], change['change']),
                             ('sample.py', 'update'))
            self.assertNotEqual(change['before'], change['after'])
            self.assertEqual(
                [(o['operation'], o['possible']) for o in found['operations']],
                [(o['operation'], o['possible'])
                 for o in row['contract']['operations']])
        # 前からある項目は、外のAIにも今までどおり返る。
        for key in ('status', 'stage', 'request', 'result', 'next_action',
                    'category', 'promotion', 'steps'):
            self.assertIn(key, views[1])

    def test_each_entry_is_told_its_own_tools(self):
        row = self.candidate()
        mcp, chat = self.mcp(row['id']), self.chat(row['id'])
        self.assertNotIn('tools', self.op(row, 'release.apply'))
        self.assertEqual(self.op(mcp, 'release.apply')['tools'], [])
        self.assertIn('/dev', self.op(mcp, 'release.apply')['place'])
        self.assertEqual(self.op(chat, 'release.apply')['tools'],
                         ['approve_candidate_job'])
        self.assertIn('利用者', mcp['next_action'])
        self.assertIn('parent_job_id', mcp['next_action'])

    def test_named_tools_and_operations_exist(self):
        mcp = {t['name'] for t in build_mcp_tools()}
        for operation, _label, tools in contract.OPERATIONS:
            self.assertIn(operation, _known_operations())
            self.assertLessEqual(set(tools.get(contract.MCP, ())), mcp)
            self.assertLessEqual(set(tools.get(contract.CHAT, ())),
                                 set(ALL_TOOLS))

    def test_untested_is_never_shown_as_passed(self):
        checked = self.candidate(
            verification_level='none')['contract']['verification']
        self.assertEqual((checked['tests'], checked['requested']),
                         ('not_run', 'none'))
        for status, shown in (('pass', 'passed'), ('fail', 'failed'),
                              ('timeout', 'failed'), ('error', 'failed'),
                              ('skipped', 'not_run'), (None, 'not_run')):
            found = contract._verification({'result': {'verification': {
                'status': 'partial', 'regressions': {'status': status}}}})
            self.assertEqual(found['tests'], shown)
        self.assertEqual(contract._verification({})['status'], 'not_run')

    def test_changed_source_is_told_before_and_when_pressing(self):
        row = self.candidate()
        self.live.write_text('def value():\n    return 9\n', encoding='utf-8')
        now = self.get('jobs/' + row['id'])
        for operation in ('release.apply', 'candidate.create'):
            self.assertEqual(self.codes(now, operation), ['SOURCE_CHANGED'])
        reason = self.op(now, 'release.apply')['blockers'][0]
        self.assertEqual(reason['files'], ['sample.py'])
        reply = self.promote(row)
        self.assertEqual(reply.status_code, 400)
        self.assertIn(reason['message'], reply.text)
        # チャットは、反映できない候補の承認カードを出さない。
        refused = self.chat(row['id'], 'approve_candidate_job')
        self.assertIn('sample.py', refused['error'])
        self.assertIn('return 9', self.live.read_text(encoding='utf-8'))

    def test_changed_rules_stop_applying_but_not_reworking(self):
        row = self.candidate()
        (self.base / 'CLAUDE.md').write_text('新しい規約', encoding='utf-8')
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.apply'), ['RULES_CHANGED'])
        self.assertEqual(self.codes(now, 'candidate.create'), [])
        self.assertIn('このままでは正式反映できません', now['next_action'])
        self.assertIn('CLAUDE.md', now['next_action'])
        self.assertIn('CLAUDE.md', self.promote(row).text)
        self.assertIn('CLAUDE.md', self.chat(
            row['id'], 'approve_candidate_job')['error'])

    def test_broken_or_missing_candidate(self):
        row = self.candidate()
        candidate = Path(row['result']['candidate'])
        (candidate / 'sample.py').write_text('bad', encoding='utf-8')
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.apply'),
                         ['CANDIDATE_CHANGED'])
        shutil.rmtree(candidate)
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.apply'),
                         ['CANDIDATE_MISSING'])
        self.assertEqual(self.codes(now, 'candidate.read'),
                         ['CANDIDATE_MISSING'])

    def test_missing_guard_does_not_break_the_status(self):
        row = self.candidate()
        (self.base / 'release_guard.py').unlink()
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.apply'), ['GUARD_MISSING'])
        self.assertEqual(self.promote(row).status_code, 400)

    def test_applied_candidate_can_be_undone_but_not_extended(self):
        row = self.candidate()
        self.assertEqual(self.codes(row, 'release.rollback'), ['NOT_APPLIED'])
        self.assertEqual(self.promote(row).status_code, 200)
        now = self.get('jobs/' + row['id'])
        for operation in ('release.apply', 'candidate.create', 'task.reject'):
            self.assertEqual(self.codes(now, operation), ['ALREADY_APPLIED'])
        self.assertEqual(self.codes(now, 'release.rollback'), [])
        # 継承できないという表示は、投入したときの結果と合っている。
        refused = self.c.post('/api/v1/dev/jobs', json=self.patch_request(
            'return 2', 'return 3', parent_job_id=row['id']))
        self.assertEqual(refused.status_code, 400)
        # 二重押しは、これまでどおり失敗にしない。
        self.assertTrue(self.promote(row).json()['already_promoted'])
        self.live.write_text('def value():\n    return 8\n', encoding='utf-8')
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.rollback'),
                         ['APPLIED_FILE_CHANGED'])
        # 反映済みの候補では普通のことなので、次の行動には足さない。
        self.assertNotIn('元に戻す', now['next_action'])
        self.assertIn('sample.py', self.act(row['id'], 'rollback').text)
        # 途中で止まった反映なら、押せないボタンではなく直す材料を示す。
        journal = self.base / '.localai-work' / row['id'] / 'promotion.json'
        journal.write_text(journal.read_text(encoding='utf-8').replace(
            '"promoted"', '"recovery_required"'), encoding='utf-8')
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.apply'),
                         ['RECOVERY_REQUIRED'])
        self.assertIn('元に戻すことはできません', now['next_action'])
        self.assertIn('backup', now['next_action'])
        self.assertIn('return 8', self.live.read_text(encoding='utf-8'))

    def test_undone_candidate_can_be_applied_again(self):
        row = self.candidate()
        self.promote(row)
        self.assertEqual(self.act(row['id'], 'rollback').status_code, 200)
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.apply'), [])
        self.assertEqual(self.codes(now, 'release.rollback'), ['NOT_APPLIED'])

    def test_rejected_candidate(self):
        row = self.candidate()
        self.act(row['id'], 'reject', reason='型が違う')
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'release.apply'), ['REJECTED'])
        self.assertEqual(self.codes(now, 'task.reject'), ['ALREADY_REJECTED'])
        self.assertEqual(self.codes(now, 'candidate.create'), [])

    def test_kinds_of_change(self):
        (self.base / 'old.py').write_text('KEEP = 1\n', encoding='utf-8')
        (self.base / 'gone.py').write_text('X = 1\n', encoding='utf-8')
        row = self.wait('jobs/' + self.post('jobs', {
            'goal': '整理', 'mode': 'deterministic_patch', 'workspace': 'self',
            'files': [], 'new_files': ['add.py', 'new.py'],
            'deleted_files': ['old.py', 'gone.py'],
            'verification_level': 'none',
            'patches': {'add.py': {'content': 'Y = 1\n'},
                        'new.py': {'from': 'old.py', 'edits': []}}})['id'])
        found = {c['path']: c for c in row['contract']['changes']}
        self.assertEqual({k: v['change'] for k, v in found.items()}, {
            'add.py': 'add', 'new.py': 'add',
            'old.py': 'delete', 'gone.py': 'delete'})
        self.assertEqual(found['new.py']['renamed_from'], 'old.py')
        self.assertEqual(found['new.py']['after'], found['old.py']['before'])
        self.assertNotIn('renamed_from', found['add.py'])

    def test_job_without_a_candidate(self):
        async def broken(role, prompt):
            raise RuntimeError('モデルが動かない')
        self.m.dev_jobs.ask = broken
        row = self.wait('jobs/' + self.post('jobs', self.direct())['id'])
        self.assertEqual(row['status'], 'failed', row)
        self.assertIsNone(row['contract']['changes'])  # 「変更なし」ではない
        self.assertEqual(self.codes(row, 'task.retry'), [])
        self.assertEqual(self.codes(row, 'task.cancel'), ['NOT_ACTIVE'])
        self.assertEqual(self.codes(row, 'release.apply'), ['NOT_READY'])

    def test_looking_changes_nothing(self):
        row = self.candidate()
        folder = self.base / '.localai-work' / row['id']

        def snapshot():
            return {str(p): p.read_bytes() for p in folder.rglob('*')
                    if p.is_file() and '.git' not in p.parts}
        before, live = snapshot(), self.live.read_bytes()
        self.get('jobs/' + row['id'])
        self.mcp(row['id'])
        self.assertEqual((snapshot(), self.live.read_bytes()), (before, live))


if __name__ == '__main__':
    unittest.main()
