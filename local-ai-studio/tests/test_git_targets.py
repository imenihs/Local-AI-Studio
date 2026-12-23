"""Git操作を実体（リポジトリ・ブランチ・リモート）で止める（§80、O-02）。

一時フォルダの本物のgitリポジトリで、拒否した対象だけが止まり、別の登録名・
ブランチの切り替え・送り先の設定では抜けられないことを確かめる。
"""
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from studio.capability_registry import authorize_alias
from studio.capability_resources import parse_git_rule
from studio.capability_settings import (CapabilitySettingsError, Targets,
                                        _maps, apply_changes, build_view,
                                        describe_changes, read_rules,
                                        with_maps)
from studio.git_targets import (GitTargets, git_block_reasons, judge_git,
                                repository_key)
from studio.git_tools import make_git_tools
from tests import test_approvals_api

STOPPED = '共通判定で停止'


def git(root, *args):
    return subprocess.run(
        ['git', '-C', str(root), *args], check=True, capture_output=True,
        encoding='utf-8', errors='replace').stdout.strip()


def new_repo(root):
    root.mkdir(parents=True)
    git(root, 'init', '-q', '-b', 'main')
    git(root, 'config', 'user.name', 'Tester')
    git(root, 'config', 'user.email', 'tester@example.invalid')
    git(root, 'config', 'commit.gpgsign', 'false')
    (root / 'app').mkdir()
    (root / 'app' / 'a.txt').write_text('one\n', encoding='utf-8')
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'first')


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class RepositoryCase(unittest.TestCase):
    """本物のリポジトリ2つと、同じリポジトリを指す登録名2つを用意する。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo, self.other = self.tmp / 'repo', self.tmp / 'other'
        new_repo(self.repo)
        new_repo(self.other)
        self.config = {'development': {
            'git_tools': True, 'allow_git_commit': True,
            'allow_git_pull': True, 'allow_git_push': True,
            'workspaces': {'self': str(self.repo / 'app'),
                           'project': str(self.repo),
                           'other': str(self.other)}}}
        self.targets = GitTargets(self.config, self.repo / 'app')
        self.tools = {name: self.make(path) for name, path in (
            ('self', self.repo / 'app'), ('project', self.repo),
            ('other', self.other))}

    def make(self, path):
        return make_git_tools(path, self.config, lambda: [],
                              guard=self.targets.block_reasons)

    def deny(self, rules):
        self.config['development']['capability_resource_operations'] = rules

    def edit(self, root, text):
        (root / 'app' / 'a.txt').write_text(text, encoding='utf-8')

    def bare(self, name='origin'):
        path = self.tmp / (name + '.git')
        git(self.repo, 'init', '-q', '--bare', '-b', 'main', str(path))
        git(self.repo, 'remote', 'add', name, str(path))
        return path


class GitTargetTest(RepositoryCase):
    def test_repository_key_follows_the_real_repository(self):
        key = repository_key(self.repo)
        self.assertEqual(repository_key(self.repo / 'app'), key)
        self.assertNotEqual(repository_key(self.other), key)
        self.assertIsNone(repository_key(self.tmp))
        # worktree は同じリポジトリのブランチを変え、同じ送り先へ送る。
        tree = self.tmp / 'tree'
        git(self.repo, 'worktree', 'add', '-q', '-b', 'side', str(tree))
        self.assertEqual(repository_key(tree), key)
        self.config['development']['workspaces']['tree'] = str(tree)
        self.deny({'workspace:project': {'git.commit': False}})
        self.edit(tree, 'tree\n')
        with self.assertRaisesRegex(ValueError, STOPPED):
            self.make(tree).commit(['app/a.txt'], 'x')

    def test_no_rule_changes_nothing(self):
        self.edit(self.repo, 'two\n')
        self.assertEqual(self.tools['self'].blocked('git.commit'), [])
        self.assertTrue(self.tools['self'].commit(['a.txt'], 'x')['committed'])

    def test_deny_on_one_name_stops_every_name_of_the_repository(self):
        self.deny({'workspace:project': {
            op: False for op in ('git.status', 'git.log', 'git.diff',
                                 'git.commit', 'git.revert', 'git.fetch',
                                 'git.pull', 'git.push')}})
        self.bare()
        git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        self.edit(self.repo, 'two\n')
        head = git(self.repo, 'rev-parse', 'HEAD')
        tools = self.tools['self']
        for call in (tools.status, tools.ui_status, tools.log, tools.diff,
                     lambda: tools.commit(['a.txt'], 'x'),
                     lambda: tools.revert(head), tools.fetch, tools.pull,
                     lambda: tools.push(True),
                     lambda: tools.approval_state('git_push')):
            with self.assertRaisesRegex(ValueError, STOPPED) as caught:
                call()
            # 割当の無い利用者へ、別の登録名を見せない。
            self.assertNotIn('project', str(caught.exception))
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), head)
        self.edit(self.other, 'two\n')
        self.assertTrue(self.tools['other'].commit(
            ['app/a.txt'], 'x')['committed'])

    def test_branch_rule_stops_only_that_branch(self):
        self.deny({'branch:workspace:project:main': {'git.commit': False}})
        self.edit(self.repo, 'two\n')
        with self.assertRaisesRegex(ValueError, 'ブランチ main'):
            self.tools['self'].commit(['a.txt'], 'x')
        git(self.repo, 'switch', '-q', '-c', 'feature/x')
        self.assertTrue(self.tools['self'].commit(['a.txt'], 'x')['committed'])
        # 読み取りは、ブランチの拒否では止まらない。
        self.assertIn('main', git(self.repo, 'branch'))
        self.assertIn('feature/x', self.tools['self'].status()['status'])

    def test_branch_name_case_is_not_a_way_around(self):
        self.deny({'branch:workspace:project:Main': {'git.commit': False}})
        self.assertTrue(self.tools['project'].blocked('git.commit'))

    def test_push_is_judged_by_the_destination_branch(self):
        self.bare()
        git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        # 手元の名前は feature でも、送り先が main なら止める。
        git(self.repo, 'switch', '-q', '-c', 'feature')
        git(self.repo, 'branch', '-q', '--set-upstream-to', 'origin/main')
        self.edit(self.repo, 'two\n')
        git(self.repo, 'commit', '-qam', 'two')
        remote_main = git(self.tmp / 'origin.git', 'rev-parse', 'main')
        self.deny({'branch:workspace:self:main': {'git.push': False}})
        with self.assertRaisesRegex(ValueError, 'ブランチ main'):
            self.tools['project'].push(True)
        self.assertEqual(
            git(self.tmp / 'origin.git', 'rev-parse', 'main'), remote_main)
        git(self.repo, 'push', '-q', '-u', 'origin', 'feature')
        self.edit(self.repo, 'three\n')
        git(self.repo, 'commit', '-qam', 'three')
        self.assertTrue(self.tools['project'].push(True)['pushed'])

    def test_remote_rule_stops_only_that_destination(self):
        self.bare()
        self.bare('mirror')
        git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        git(self.repo, 'push', '-q', 'mirror', 'main')
        self.deny({'remote:workspace:project:mirror': {
            'git.push': False, 'git.fetch': False}})
        self.tools['self'].fetch()
        git(self.repo, 'branch', '-q', '--set-upstream-to', 'mirror/main')
        for call in (self.tools['self'].fetch,
                     lambda: self.tools['self'].push(True)):
            with self.assertRaisesRegex(ValueError, 'リモート mirror'):
                call()

    def test_unreadable_target_stops_the_operation(self):
        self.deny({'branch:workspace:project:main': {'git.commit': False}})
        self.edit(self.repo, 'two\n')
        tools, head = self.tools['project'], git(self.repo, 'rev-parse', 'HEAD')

        def broken(operation_id):
            raise ValueError('git branch failed')
        tools.target = broken
        with self.assertRaises(ValueError):
            tools.commit(['app/a.txt'], 'x')
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), head)
        # 入口の早い判定は通し、実行の直前の判定に任せる。
        self.assertEqual(
            git_block_reasons(self.config, lambda _name: tools,
                              'git.commit', None), [])

    def test_expired_and_broken_values(self):
        now = datetime.now(timezone.utc)
        rule = 'branch:workspace:project:main'
        for value, stopped in (
                ({'until': (now + timedelta(hours=1)).isoformat()}, True),
                ({'until': (now - timedelta(hours=1)).isoformat()}, False),
                (True, False), ('no', True), ({'untill': 'x'}, True)):
            with self.subTest(value=value):
                self.deny({rule: {'git.commit': value}})
                self.assertEqual(
                    bool(self.tools['self'].blocked('git.commit')), stopped)
        # 登録の無い名前と、Gitの名前にならない書き方は効かない。
        self.deny({'branch:workspace:gone:main': {'git.commit': False},
                   'branch:workspace:project:a b': {'git.commit': False}})
        self.assertEqual(self.tools['self'].blocked('git.commit'), [])

    def test_push_sends_only_the_verified_commit(self):
        path = self.bare()
        git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        git(self.repo, 'config', 'push.followTags', 'true')
        before = git(path, 'rev-parse', 'main')
        self.edit(self.repo, 'two\n')
        git(self.repo, 'commit', '-qam', 'two')
        git(self.repo, 'tag', '-a', 'v1', '-m', 'v1')
        head = git(self.repo, 'rev-parse', 'HEAD')
        tools = self.tools['project']
        for wrong in (before, head[:8], 'HEAD', 1):
            with self.assertRaisesRegex(ValueError, 'expected_head'):
                tools.push(True, wrong)
        self.assertEqual(git(path, 'rev-parse', 'main'), before)
        result = tools.push(True, head)
        self.assertEqual((result['head'], result['after']), (head, head))
        self.assertEqual(git(path, 'rev-parse', 'main'), head)
        self.assertEqual(git(path, 'tag'), '')

    def test_push_refuses_a_folder_as_remote(self):
        git(self.repo, 'switch', '-q', '-c', 'work')
        git(self.repo, 'branch', '-q', '--set-upstream-to', 'main')
        self.edit(self.repo, 'two\n')
        git(self.repo, 'commit', '-qam', 'two')
        main = git(self.repo, 'rev-parse', 'main')
        with self.assertRaisesRegex(ValueError, 'plain remote name'):
            self.tools['project'].push(True)
        self.assertEqual(git(self.repo, 'rev-parse', 'main'), main)

    def test_approval_shows_the_real_push_destination(self):
        self.bare()
        git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        git(self.repo, 'config', 'remote.origin.pushurl',
            'https://user:secret@push.example.invalid/r.git')
        state, _ = self.tools['project'].approval_state('git_push')
        self.assertEqual(state['push_urls'], [
            'https://<redacted>@push.example.invalid/r.git'])

    def test_deny_wins_over_confirmation(self):
        self.config['development']['capability_principal_operations'] = {
            'user:u1': {'git.push': 'confirm'}}
        decision = authorize_alias(self.config, 'git_push',
                                   ['workspace:self'],
                                   principal_ids=['user:u1'])
        self.assertTrue(decision['confirmation_required'])
        self.deny({'workspace:project': {'git.push': False}})
        stopped = judge_git(decision, self.config, self.tools.get,
                            'git_push', 'self')
        self.assertFalse(stopped['allowed'])
        self.assertTrue(stopped['resource_blocked'])
        self.assertFalse(stopped['confirmation_required'])
        reason, = stopped['reasons']
        self.assertIn('このGitリポジトリ', reason)
        # 関係の無いリポジトリと、Git以外の入口の判定は変えない。
        for alias, name in (('git_push', 'other'), ('delegate_code', 'self')):
            self.assertIs(judge_git(decision, self.config, self.tools.get,
                                    alias, name), decision)

    # --- 画面の設定 ---
    def screen(self):
        return Targets(
            ['workspace:' + n for n in ('other', 'project', 'self')],
            git=self.targets.repositories(self.tools.get))

    def change(self, target, operation_id):
        return {'action': 'set', 'scope': 'resource', 'target': target,
                'operation_id': operation_id, 'effect': 'deny', 'until': None}

    def test_screen_lists_repositories_and_real_names(self):
        self.bare()
        git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        git(self.repo, 'push', '-q', 'origin', 'main:only-remote')
        git(self.repo, 'fetch', '-q')
        view = build_view(self.config, self.config, self.screen())
        rows = {row['id']: row for row in view['git']}
        self.assertEqual(rows['workspace:project']['names'],
                         ['project', 'self'])
        self.assertEqual(rows['workspace:project']['label'],
                         '作業フォルダー「project」「self」')
        self.assertEqual(rows['workspace:project']['branches'],
                         ['main', 'only-remote'])
        self.assertEqual(rows['workspace:project']['remotes'], ['origin'])
        self.assertEqual(rows['workspace:other']['names'], ['other'])
        # 読めないときも、理由を付けて名前の入力は使える。
        self.config['development']['git_tools'] = False
        for row in self.targets.repositories(self.tools.get):
            self.assertIn('読めませんでした', row['error'])

    def test_screen_rule_reaches_the_real_decision(self):
        targets = self.screen()
        rule = 'branch:workspace:project:main'
        maps = apply_changes(_maps(self.config),
                             [self.change(rule, 'git.commit')], targets)
        after = with_maps(self.config, maps)
        row, = describe_changes(self.config, after, targets)
        self.assertEqual(row['label'], '作業フォルダー「project」のブランチ'
                                       '「main」の「Gitに記録する（commit）」')
        self.assertEqual(row['note'], '')
        self.deny(maps['capability_resource_operations'])
        self.assertTrue(self.tools['self'].blocked('git.commit'))
        self.assertEqual(read_rules(self.config, targets)[0]['state'],
                         'active')

    def test_screen_warns_about_names_that_do_not_exist(self):
        targets = self.screen()
        for target, noted in (('branch:workspace:project:origin/main', True),
                              ('branch:workspace:self:MAIN', False),
                              ('remote:workspace:project:nowhere', True)):
            maps = apply_changes(_maps(self.config),
                                 [self.change(target, 'git.push')], targets)
            row, = describe_changes(self.config,
                                    with_maps(self.config, maps), targets)
            self.assertEqual('無い名前' in row['note'], noted, target)

    def test_screen_refuses_settings_that_cannot_work(self):
        targets = self.screen()
        for target, operation, message in (
                ('branch:workspace:project:a b', 'git.push', 'Gitの名前'),
                ('branch:workspace:project:', 'git.push', 'Gitの名前'),
                ('branch:workspace:gone:main', 'git.push', 'Gitの名前'),
                ('branch:workspace:project:main', 'git.log', '止められません'),
                ('remote:workspace:project:origin', 'git.commit',
                 '止められません')):
            with self.subTest(target=target, operation=operation), \
                    self.assertRaisesRegex(CapabilitySettingsError, message):
                apply_changes(_maps(self.config),
                              [self.change(target, operation)], targets)

    def test_rule_names_follow_git(self):
        for name in ('main', 'feature/x', '日本語', 'a.b', 'v1.0-rc_2'):
            self.assertEqual(parse_git_rule('branch:workspace:p:' + name),
                             ('branch', 'workspace:p', name))
        for name in ('', '-x', '/x', 'x/', 'a..b', 'a b', 'x.lock', 'a//b',
                     'a@{1}', '.x', 'a/.b', 'x.', 'a~1', 'a\\b', 'a*'):
            self.assertIsNone(parse_git_rule('branch:workspace:p:' + name),
                              name)
        # 登録名に「:」があっても、最後の区切りで分ける。
        self.assertEqual(parse_git_rule('branch:workspace:a:b:main')[1],
                         'workspace:a:b')


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class GitTargetEntryTest(unittest.TestCase):
    """実際のアプリの入口（MCP・REST・チャット）で止まることを確かめる。"""

    def setUp(self):
        self.case = test_approvals_api.ApprovalEntryTest(
            'test_rest_entry_stops_and_shows_the_route')
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.dev['allow_git_commit'] = True

    def deny(self, rules):
        self.case.dev['capability_resource_operations'] = rules

    def test_mcp_refuses_before_making_an_approval_request(self):
        self.case.grant('git.push')
        self.deny({'branch:workspace:self:main': {'git.push': False}})
        before = self.case.remote_head()
        for args in ({}, {'workspace': 'project'}, {'workspace': 'self'}):
            error, body = self.case.call('git_push', args)
            self.assertTrue(error, body)
            self.assertIn('ブランチ main', body['error'])
        requests = self.case.key.get(test_approvals_api.URL).json()
        self.assertEqual(requests['requests'], [])
        self.assertEqual(self.case.remote_head(), before)

    def test_rule_added_after_approval_request_stops_the_execution(self):
        self.case.grant('git.push')
        before = self.case.remote_head()
        _, body = self.case.call('git_push')
        admin = self.case.login('root', 'admin')
        record = admin.get(test_approvals_api.URL + '/'
                           + body['approval_request_id']).json()
        self.assertTrue(record['can_decide'])
        self.deny({'remote:workspace:project:origin': {'git.push': False}})
        self.case.decide(admin, record)
        done = self.case.finished(admin, record['id'])
        self.assertNotEqual(done['status'], 'executed')
        self.assertEqual(self.case.remote_head(), before)

    def test_rest_commit_and_revert_stop(self):
        self.deny({'branch:workspace:project:main': {
            'git.commit': False, 'git.revert': False}})
        head = self.case.git('rev-parse', 'HEAD')
        (self.case.top / 'a.txt').write_text('three', encoding='utf-8')
        for path, body in (
                ('commit', {'paths': ['a.txt'], 'message': 'x'}),
                ('revert', {'commit': head})):
            r = self.case.key.post('/api/v1/dev/git/' + path, json={
                'workspace': 'project', 'confirm': True, **body})
            self.assertEqual(r.status_code, 403, r.text)
            self.assertIn('ブランチ main', r.text)
        self.assertEqual(self.case.git('rev-parse', 'HEAD'), head)

    def test_chat_refuses_before_asking_for_confirmation(self):
        self.deny({'workspace:project': {'git.push': False,
                                         'git.log': False}})
        agent = self.case.m.dev_jobs.chat_agent
        scope = SimpleNamespace(owner_id='o', role='admin',
                                unrestricted=True)
        for name in ('git_push', 'git_log'):
            result = agent.execute(scope, name, {'workspace': 'self'},
                                   turn={'chat_id': 'c', 'turn_id': 't',
                                         'user_text': ''})
            self.assertIn(STOPPED, result.get('error', ''), result)


if __name__ == '__main__':
    unittest.main()
