# -*- coding: utf-8 -*-
"""AIが自分で選んだ、候補の確認（実行能力設計 §96、設計ID C-02・AK-01・H-02）。

候補は本物のジョブで作り、MCP・チャットの入口から動かす。渡すものと断り方は
偽の実行役で、候補の中身が本当に動くことは本物の WSL で確かめる。
"""
import io
import json
import shutil
import tarfile
import unittest
import unittest.mock
from contextlib import closing
from pathlib import Path

from studio.isolated_exec import WslRunner
from studio.ownership import Scope
from tests import test_candidate_contract as contract_test
from tests.test_isolated_exec import FakeRunner, _isolation_missing

TOOL = 'run_isolated_command'


class CopyRunner(FakeRunner):
    """渡された写しの中身も覚える。"""

    files = None

    def launch(self, payload, seconds):
        rest = payload[8 + int(payload[:8]):]
        archive = rest[8 + int(rest[:8]):]
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            files = {n: tar.extractfile(n).read().decode(
                'utf-8', 'replace').replace('\r\n', '\n')
                for n in tar.getnames()}
        result = super().launch(payload, seconds)
        if 'refused' not in result and 'sample.txt' not in files:
            self.files = files
        return result


class CandidateBase(unittest.TestCase):
    # 本物の候補・HTTP・MCPの土台だけを借りる（試験は引き継がない）。
    post = contract_test.ContractTest.post
    get = contract_test.ContractTest.get
    wait = contract_test.ContractTest.wait
    direct = contract_test.ContractTest.direct
    patch_request = contract_test.ContractTest.patch_request
    candidate = contract_test.ContractTest.candidate
    act = contract_test.ContractTest.act
    promote = contract_test.ContractTest.promote
    op = staticmethod(contract_test.ContractTest.op)
    codes = contract_test.ContractTest.codes
    tearDown = contract_test.ContractTest.tearDown

    def setUp(self):
        contract_test.ContractTest.setUp(self)
        self.dev = self.m.CONFIG['development']
        self.dev['remote'] = {**(self.dev.get('remote') or {}),
                              'allow_isolated_exec': True}
        self.jobs = self.m.dev_jobs
        self.runner = self.jobs.isolated.runner = self.make_runner()

    def make_runner(self):
        return CopyRunner()

    def mcp(self, tool=TOOL, **args):
        reply = self.c.post('/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': tool, 'arguments': args}}).json()['result']
        return reply['isError'], json.loads(reply['content'][0]['text'])

    def chat(self, scope=None, connection=None, **args):
        turn = {'chat_id': 'c', 'turn_id': 't', 'user_text': '確かめて'}
        if connection:
            turn['development_connection'] = connection
        return self.jobs.chat_agent.execute(
            scope or Scope('shared'), TOOL, args, turn)

    def many(self):
        """変更・追加・削除・改名が1つずつ入った候補。"""
        for name, text in (('old.py', 'KEEP = 1\n'), ('gone.py', 'X = 1\n'),
                           ('other.py', 'O = 1\n')):
            (self.base / name).write_text(text, encoding='utf-8')
        row = self.post('jobs', {
            'goal': '整理', 'mode': 'deterministic_patch', 'workspace': 'self',
            'files': ['sample.py'], 'new_files': ['add.py', 'new.py'],
            'deleted_files': ['old.py', 'gone.py'],
            'verification_level': 'none', 'patches': {
                'sample.py': {'edits': [
                    {'old': 'return 1', 'new': 'return 2'}]},
                'add.py': {'content': 'Y = 1\n'},
                'new.py': {'from': 'old.py', 'edits': []}}})
        # 並行で全件を回すと、削除と改名のある候補は10秒を超えることがある。
        return self.wait('jobs/' + row['id'], timeout=60)


class OverlayTest(CandidateBase):
    """何を写すか。"""

    def test_candidate_is_laid_over_the_current_source(self):
        row = self.many()
        # 候補を作った後に、関係のないファイルが変わっても、今の中身で確かめる。
        (self.base / 'other.py').write_text('O = 2\n', encoding='utf-8')
        error, value = self.mcp(command='ls', candidate_id=row['id'])
        self.assertFalse(error, value)
        files = self.runner.files
        self.assertIn('return 2', files['sample.py'])
        self.assertEqual((files['add.py'], files['new.py'], files['other.py']),
                         ('Y = 1\n', 'KEEP = 1\n', 'O = 2\n'))
        for name in ('old.py', 'gone.py'):
            self.assertNotIn(name, files)
        found = value['candidate']
        self.assertEqual(found['id'], row['id'])
        self.assertEqual(found['diff_hash'], row['result']['diff_hash'])
        self.assertEqual(found['changed_files'], [
            'add.py', 'gone.py', 'new.py', 'old.py', 'sample.py'])
        self.assertTrue(found['verified_content'])
        self.assertEqual(found['left_out'], [])
        self.assertNotIn('source_changed', found)
        # 元のファイルは変わらない。候補を付けなければ、これまでどおり元の写し。
        self.assertIn('return 1', self.live.read_text(encoding='utf-8'))
        self.assertNotIn('candidate', self.mcp(command='ls')[1])
        self.assertIn('return 1', self.runner.files['sample.py'])
        self.assertIn('old.py', self.runner.files)

    def test_snapshot_only_files_of_the_candidate_folder_are_not_used(self):
        # 候補のフォルダには、テスト用に作り替えた設定なども入る。
        row = self.candidate()
        folder = Path(row['result']['candidate'])
        (folder / 'only_in_snapshot.py').write_text('Z = 1\n',
                                                    encoding='utf-8')
        self.mcp(command='ls', candidate_id=row['id'])
        self.assertNotIn('only_in_snapshot.py', self.runner.files)
        self.assertNotIn('config.json', self.runner.files)

    def test_narrowed_copy_tells_what_is_missing(self):
        row = self.many()
        value = self.mcp(command='ls', candidate_id=row['id'],
                         paths=['other.py', 'add.py'])[1]
        self.assertEqual(sorted(self.runner.files), ['add.py', 'other.py'])
        self.assertEqual(value['candidate']['left_out'],
                         ['new.py', 'sample.py'])
        self.assertIn('sample.py', value['note'])
        # 候補で消えるファイルは、元に残っていても渡さない。
        error, value = self.mcp(command='ls', candidate_id=row['id'],
                                paths=['gone.py'])
        self.assertTrue(error, value)

    def test_unreadable_change_is_not_replaced_by_the_old_content(self):
        row = self.candidate()
        (self.base / 'other.py').write_text('O=1', encoding='utf-8')
        with unittest.mock.patch('studio.jobs.paths.MAX_FILE', 5):
            value = self.mcp(command='ls', candidate_id=row['id'])[1]
        self.assertIn('other.py', self.runner.files, value)
        self.assertNotIn('sample.py', self.runner.files)
        self.assertEqual(value['candidate']['left_out'], ['sample.py'])
        self.assertIn('sample.py', value['note'])

    def test_changed_source_is_reported(self):
        row = self.candidate()
        self.live.write_text('def value():\n    return 9\n', encoding='utf-8')
        value = self.mcp(command='ls', candidate_id=row['id'])[1]
        self.assertIn('return 2', self.runner.files['sample.py'])
        self.assertEqual(value['candidate']['source_changed'], ['sample.py'])
        self.assertIn('正式反映できない', value['note'])

    def test_candidate_that_failed_halfway_is_marked(self):
        row = self.candidate()
        with closing(
                self.jobs.db()) as c:
            c.execute("UPDATE dev_jobs SET status='failed',result=NULL"
                      ' WHERE id=?', (row['id'],))
            c.commit()
        value = self.mcp(command='ls', candidate_id=row['id'])[1]
        self.assertFalse(value['candidate']['verified_content'], value)
        self.assertIn('途中で失敗', value['note'])


class RefusalTest(CandidateBase):
    """動かさない条件。どれも、始める前に理由を返す。"""

    def refused(self, text, **args):
        error, value = self.mcp(command='ls', **args)
        self.assertTrue(error, value)
        self.assertIn(text, json.dumps(value, ensure_ascii=False))
        self.assertEqual(self.runner.runs, [])

    def test_content_that_no_longer_matches_the_record(self):
        row = self.candidate()
        path = Path(row['result']['candidate']) / 'sample.py'
        path.write_text('bad', encoding='utf-8')
        self.refused('sample.py', candidate_id=row['id'])
        path.unlink()
        self.refused('sample.py', candidate_id=row['id'])
        (path.parent.parent / 'manifest.json').unlink()
        self.refused('残っていません', candidate_id=row['id'])

    def test_wrong_target_unknown_and_unfinished(self):
        row = self.candidate()
        self.refused('別の workspace', candidate_id=row['id'],
                     workspace='project')
        self.refused('Unknown job', candidate_id='0' * 32)
        self.refused('candidate_id', candidate_id='')
        with closing(
                self.jobs.db()) as c:
            c.execute("UPDATE dev_jobs SET status='running' WHERE id=?",
                      (row['id'],))
            c.commit()
        self.refused('作っている途中', candidate_id=row['id'])
        # 文だけでなく状態も返す。待てることが、呼び出し側に分かる（§98）。
        for failed, value in (self.mcp(command='ls', candidate_id=row['id']),
                              (True, self.chat(command='ls',
                                               candidate_id=row['id']))):
            self.assertTrue(failed)
            self.assertEqual((value['id'], value['status']),
                             (row['id'], self.jobs.get(row['id'])['status']))

    def test_moved_workspace(self):
        row = self.candidate()
        folder = self.base / '.localai-work' / row['id'] / 'manifest.json'
        data = json.loads(folder.read_text(encoding='utf-8'))
        folder.write_text(json.dumps({**data, 'root': str(self.base / 'x')}),
                          encoding='utf-8')
        self.refused('場所が変わりました', candidate_id=row['id'])

    def test_both_permissions_are_needed(self):
        row = self.candidate()
        for denied in ('candidate.read', 'exec.inspect'):
            with self.subTest(denied):
                self.dev['capability_resource_operations'] = {
                    'workspace:self': {denied: False}}
                self.refused('共通判定', candidate_id=row['id'])
                self.assertIn('error', self.chat(
                    command='ls', candidate_id=row['id']))
                self.assertEqual(self.runner.runs, [])
        # 候補の読取を止めても、候補を使わない調査は続けられる。
        self.dev['capability_resource_operations'] = {
            'workspace:self': {'candidate.read': False}}
        self.assertFalse(self.mcp(command='ls')[0])

    def test_confirmation_covers_the_candidate(self):
        row = self.candidate()
        self.dev['capability_resource_operations'] = {
            'workspace:self': {'candidate.read': 'confirm'}}
        for value in (self.mcp(command='ls', candidate_id=row['id'])[1],
                      self.chat(command='ls', candidate_id=row['id'])):
            self.assertEqual(value.get('status'), 'confirmation_required',
                             value)
        self.assertEqual(self.runner.runs, [])

    def test_only_the_owner_can_use_a_candidate_in_chat(self):
        row = self.candidate()
        member = Scope('user', owner_id='op', username='m', role='operator')
        self.jobs.chat_agent.grants = unittest.mock.Mock()
        self.jobs.chat_agent.grants.list_for.return_value = ['self']
        refused = self.chat(member, command='ls', candidate_id=row['id'])
        self.assertEqual(refused.get('error'), 'Unknown job')
        self.assertEqual(self.runner.runs, [])
        self.assertEqual(self.chat(member, command='ls')['status'],
                         'completed')

    def test_selected_project_limits_the_candidate(self):
        row = self.candidate()
        here = {'method': 'local', 'target': 'self'}
        self.assertEqual(self.chat(connection=here, command='ls',
                                   candidate_id=row['id'])['status'],
                         'completed')
        self.runner.runs.clear()
        with unittest.mock.patch.object(
                self.jobs, 'raw_request',
                return_value={'workspace': 'project'}):
            refused = self.chat(connection=here, command='ls',
                                candidate_id=row['id'])
        self.assertIn('選択中', refused['error'])
        self.assertEqual(self.runner.runs, [])


class EvidenceTest(CandidateBase):
    """結果の残り方。承認する人が、何を確かめたかを見られる。"""

    def test_check_is_recorded_but_is_not_a_test_result(self):
        row = self.candidate(verification_level='none')
        self.assertEqual(row['contract']['checks'], [])
        self.runner.reply = {**self.runner.reply, 'exit_code': 3}
        secret = 'password=' + 'abcd' * 4
        self.chat(command='grep x ' + secret, candidate_id=row['id'])
        self.runner.reply = {'termination': 'unknown', 'exit_code': None}
        self.mcp(command='python3 -m py_compile sample.py',
                 candidate_id=row['id'])
        views = (self.get('jobs/' + row['id']),
                 self.mcp('get_development_job', id=row['id'])[1])
        for view in views:
            last, first = view['contract']['checks']
            self.assertEqual((first['status'], first['exit_code']),
                             ('completed', 3))
            self.assertEqual((last['status'], last['exit_code']),
                             ('unknown', None))
            self.assertIn('py_compile', last['command'])
            self.assertEqual(last['diff_hash'], row['result']['diff_hash'])
            self.assertNotIn('abcd' * 4, json.dumps(view['contract']))
            self.assertEqual(view['contract']['verification'],
                             row['contract']['verification'])
            self.assertEqual(view['contract']['verification']['tests'],
                             'not_run')
        # 直した候補には、前の候補の確認を引き継がない。
        child = self.wait('jobs/' + self.post('jobs', self.patch_request(
            'return 2', 'return 3', parent_job_id=row['id']))['id'])
        self.assertEqual(child['contract']['checks'], [])

    def test_chat_is_told_how_to_check_the_candidate_itself(self):
        # 実モデルは、これが無いとコードを書き写して試し、確かめたと答えた。
        def submit():
            # 投入は、実際のチャットと同じくサーバーのイベントループで動かす。
            return self.c.portal.call(
                self.jobs.chat_agent.execute,
                Scope('shared'), 'submit_candidate_patch', {
                    'goal': '直す', 'files': ['sample.py'],
                    'patches': {'sample.py': {'edits': [
                        {'old': 'return 1', 'new': 'return 2'}]}}},
                {'chat_id': 'c', 'turn_id': 't', 'user_text': '直して'})
        made = submit()
        self.assertIn('id', made, made)
        self.assertIn('candidate_id: ' + made['id'], made['note'])
        self.wait('jobs/' + made['id'])
        self.dev['remote']['allow_isolated_exec'] = False
        self.assertNotIn('candidate_id', submit()['note'])

    def test_unreadable_record_is_not_shown_as_unchecked(self):
        row = self.candidate()
        with unittest.mock.patch.object(
                self.jobs.events_store, 'recent', side_effect=OSError('x')):
            now = self.get('jobs/' + row['id'])
        self.assertIsNone(now['contract']['checks'])
        self.assertEqual(now['status'], 'needs_review')

    def test_command_without_the_changed_file_is_pointed_out(self):
        # 止めはしない。全体を調べる命令でも、名前は出てこない。
        row = self.candidate()
        for command, told in (('python3 -c "print(1 + 1)"', True),
                              ('python3 -c "samples = [1]"', True),
                              ('python3 -m py_compile sample.py', False),
                              ('python3 -c "import sample"', False)):
            value = self.mcp(command=command, candidate_id=row['id'])[1]
            self.assertEqual(value['status'], 'completed')
            self.assertEqual('名前が出てこない' in value.get('note', ''),
                             told, command)

    def test_unrecorded_check_is_told(self):
        row = self.candidate()
        with unittest.mock.patch.object(
                self.jobs.events_store, 'add', side_effect=OSError('disk')):
            value = self.mcp(command='ls', candidate_id=row['id'])[1]
        self.assertEqual(value['status'], 'completed')
        self.assertIn('記録に残せなかった', value['note'])

    def test_contract_tells_whether_it_can_be_used(self):
        row = self.candidate()
        self.assertEqual(self.codes(row, 'exec.inspect'), [])
        self.dev['remote']['allow_isolated_exec'] = False
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'exec.inspect'), ['CHECK_DISABLED'])
        self.dev['remote']['allow_isolated_exec'] = True
        self.runner.probe['network'] = 'pass'
        self.mcp(command='ls', candidate_id=row['id'])
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'exec.inspect'),
                         ['CHECK_UNAVAILABLE'])
        shutil.rmtree(Path(row['result']['candidate']))
        now = self.get('jobs/' + row['id'])
        self.assertEqual(self.codes(now, 'exec.inspect'),
                         ['CANDIDATE_MISSING'])


class RealCheckTest(CandidateBase):
    """本物の WSL で、候補の中身が動き、直した候補で結果が変わる。"""

    @classmethod
    def setUpClass(cls):
        reason = _isolation_missing()
        if reason:
            raise unittest.SkipTest(reason)

    def make_runner(self):
        return WslRunner()

    def test_check_then_fix_then_check_again(self):
        ask = ('python3 -c "import sample; assert sample.value() == 3, '
               'sample.value()"')
        row = self.candidate()
        first = self.mcp(command=ask, candidate_id=row['id'])[1]
        self.assertEqual((first['status'], first['exit_code']),
                         ('completed', 1), first)
        self.assertIn('AssertionError: 2', first['stderr'])
        fixed = self.wait('jobs/' + self.post('jobs', self.patch_request(
            'return 2', 'return 3', parent_job_id=row['id']))['id'])
        second = self.chat(command=ask + '; code=$?; echo x > sample.py; '
                           'cp sample.py /tmp/ && echo y > /tmp/sample.py;'
                           ' exit $code', candidate_id=fixed['id'])
        self.assertEqual((second['status'], second['exit_code']),
                         ('completed', 0), second)
        self.assertIn('Read-only', second['stderr'])
        kept = Path(fixed['result']['candidate']) / 'sample.py'
        self.assertIn('return 3', kept.read_text(encoding='utf-8'))
        self.assertIn('return 1', self.live.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
