"""許可の設定（機能別認可設計 §79、設計ID N-02）の回帰テスト。

画面に出す効き方が実際の判定と一致すること、効かない設定を保存させない
こと、触らない行を変えないこと、本人のログイン以外では変えられないことを
確かめる。
"""
import json
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from mcp_gateway import web_api_allowed
from studio import capability_labels as labels
from studio.capability_registry import (_known_operations, authorize_alias,
                                        authorize_operation)
from studio.capability_settings import (CapabilitySettingsError, Targets,
                                        _maps, apply_changes,
                                        describe_changes, feature_of,
                                        operation_states, read_rules,
                                        revision, with_maps)
from studio.capability_settings_api import PATH, install_capability_settings
from studio.remote_settings import RemoteSettingsStore
from studio.user_auth import required_category

STUDIO = Path(__file__).resolve().parents[1] / 'studio'
TARGETS = Targets(['workspace:self', 'ssh:pc', 'github:repo', 'agent:a1'],
                  ['user:u1'], {'user:u1': '花子'})


def config_of(**development):
    return {'development': development}


def later(**kwargs):
    return (datetime.now(timezone.utc) + timedelta(**kwargs)).isoformat()


def change(scope, target=None, operation_id=None, effect='deny', until=None,
           action='set'):
    return {'action': action, 'scope': scope, 'target': target,
            'operation_id': operation_id, 'effect': effect, 'until': until}


def applied(config, *changes):
    return with_maps(config, apply_changes(_maps(config), list(changes),
                                           TARGETS))


class LabelTableTest(unittest.TestCase):
    def test_every_operation_and_feature_has_a_japanese_name(self):
        self.assertEqual(set(labels.OPERATIONS), _known_operations())
        self.assertEqual(set(labels.FEATURES), set(feature_of().values()))

    def test_no_entry_operations_are_really_unused(self):
        # 入口ができたら NO_ENTRY から外す。外し忘れると止められなくなる。
        text = '\n'.join(p.read_text(encoding='utf-8')
                         for p in STUDIO.rglob('*.py')
                         if p.name not in ('capability_registry.py',
                                           'capability_labels.py'))
        for operation_id in _known_operations():
            used = re.search(r"['\"]" + re.escape(operation_id) + r"['\"]",
                             text) is not None
            if operation_id in labels.NO_ENTRY:
                self.assertFalse(used, operation_id)

    def test_resource_tables_use_registered_operations(self):
        for kind, operations in labels.RESOURCE_OPERATIONS.items():
            self.assertLessEqual(set(operations), _known_operations(), kind)


class SwitchExpiryTest(unittest.TestCase):
    def test_feature_and_operation_deny_expire(self):
        for key, name in (('capability_features', 'model'),
                          ('capability_operations', 'model.delegate')):
            with self.subTest(key=key):
                active = config_of(**{key: {name: {'until': later(hours=1)}}})
                decision = authorize_alias(active, 'delegate_review')
                self.assertFalse(decision['allowed'])
                self.assertIn('期限', decision['reasons'][0])
                past = config_of(**{key: {name: {'until': later(hours=-1)}}})
                self.assertTrue(
                    authorize_alias(past, 'delegate_review')['allowed'])
                wrong = config_of(**{key: {name: {'untill': later(hours=1)}}})
                self.assertFalse(
                    authorize_alias(wrong, 'delegate_review')['allowed'])


class RuleEditTest(unittest.TestCase):
    def test_set_and_remove_reach_the_real_decision(self):
        cases = (
            (change('feature', 'git'), {}),
            (change('operation', None, 'git.push'), {}),
            (change('resource', 'workspace:self', 'git.push'),
             {'resource_ids': ['workspace:self']}),
            (change('principal', 'user:u1', 'git.push'),
             {'principal_ids': ['user:u1']}))
        for item, where in cases:
            with self.subTest(scope=item['scope']):
                stopped = applied({}, item)
                self.assertFalse(
                    authorize_operation(stopped, 'git.push', **where)[
                        'allowed'])
                self.assertTrue(
                    authorize_operation(stopped, 'model.infer', **where)[
                        'allowed'])
                back = applied(stopped, {**item, 'action': 'remove'})
                self.assertTrue(
                    authorize_operation(back, 'git.push', **where)['allowed'])
                # 空になった設定は残さない。
                self.assertEqual(back['development'], {})

    def test_confirm_needs_an_approval_path(self):
        # 操作・対象・利用者のどれでも選べる（§85）。機能のまとめと、承認を
        # 待つしくみが無い操作では選べない。
        where = {'resource_ids': ['workspace:self'],
                 'principal_ids': ['user:u1']}
        for scope, target in (('operation', None),
                              ('resource', 'workspace:self'),
                              ('principal', 'user:u1')):
            for until in (None, later(hours=1)):
                with self.subTest(scope=scope, until=until):
                    config = applied({}, change(
                        scope, target, 'git.push', 'confirm', until))
                    decision = authorize_operation(
                        config, 'git.push', **where)
                    self.assertTrue(decision['confirmation_required'])
                    self.assertFalse(decision['allowed'])
                    self.assertEqual(
                        read_rules(config, TARGETS)[0]['effect'], 'confirm')
        for item in (change('feature', 'git', None, 'confirm'),
                     change('operation', None, 'data.chat_read', 'confirm'),
                     change('resource', 'workspace:self', 'git.revert',
                            'confirm'),
                     change('principal', 'user:u1', 'data.chat_read',
                            'confirm')):
            with self.assertRaises(CapabilitySettingsError):
                applied({}, item)

    def test_list_shows_the_strongest_effect(self):
        def state(*changes):
            config = applied({}, *changes)
            rows = operation_states(config, read_rules(config, TARGETS))
            return next(r['state'] for r in rows if r['id'] == 'git.push')
        everyone = change('operation', None, 'git.push', 'confirm')
        one = change('resource', 'workspace:self', 'git.push', 'confirm')
        self.assertEqual(state(one), 'partial')
        self.assertEqual(state(everyone, one), 'confirm')
        self.assertEqual(state(everyone, change('feature', 'git')), 'stopped')

    def test_rules_that_would_not_work_are_refused(self):
        refused = (
            change('operation', None, 'service.status'),
            change('operation', None, 'exec.cancel'),
            change('operation', None, 'no.such'),
            change('feature', 'no_such'),
            change('resource', 'github:repo', 'data.chat_delete'),
            change('resource', 'workspace:other', 'git.push'),
            change('principal', 'user:nobody', 'git.push'),
            change('operation', None, 'git.push', until=later(hours=-1)),
            change('operation', None, 'git.push', until='あした'),
            change('operation', None, 'git.push', effect='allow'),
            change('operation', None, 'git.push', action='grant'),
            change('operation', None, 'git.push', action='remove'))
        for item in refused:
            with self.subTest(item=item), \
                    self.assertRaises(CapabilitySettingsError):
                applied({}, item)

    def test_untouched_rows_are_kept_as_written(self):
        written = config_of(
            allow_git_push=True,
            capability_operations={'git.pull': 'off', 'no.such': False,
                                   'git.fetch': True},
            capability_principal_operations={'user:gone': {
                'git.push': False}})
        after = applied(written, change('operation', None, 'git.push'))
        self.assertEqual(after['development']['capability_operations'],
                         {'git.pull': 'off', 'no.such': False,
                          'git.fetch': True, 'git.push': False})
        self.assertTrue(after['development']['allow_git_push'])
        states = {r['label']: r['state'] for r in read_rules(after, TARGETS)}
        self.assertEqual(states['「Gitの更新を取り込む（pull）」'], 'invalid')
        self.assertEqual(states['「no.such」'], 'unknown')
        self.assertEqual(states['「Gitの更新を取得する（fetch）」'], 'noop')

    def test_broken_maps_can_be_removed_from_the_screen(self):
        for key, scope, target in (
                ('capability_features', 'feature', None),
                ('capability_principal_operations', 'principal', None)):
            broken = config_of(**{key: 'git'})
            fixed = applied(broken, change(scope, target, action='remove'))
            self.assertEqual(fixed['development'], {})
        broken = config_of(capability_resource_operations={
            'workspace:self': False, 'ssh:pc': {'exec.inspect': False}})
        with self.assertRaises(CapabilitySettingsError):
            applied(broken, change('resource', 'workspace:self', 'git.push'))
        fixed = applied(broken, change('resource', 'workspace:self',
                                       action='remove'))
        self.assertEqual(
            fixed['development']['capability_resource_operations'],
            {'ssh:pc': {'exec.inspect': False}})

    def test_change_text_says_what_loosens(self):
        config = applied({}, change('operation', None, 'git.push'),
                         change('feature', 'git'))
        rows = describe_changes({}, config, TARGETS)
        self.assertEqual({r['note'] for r in rows}, {''})
        one = applied(config, change('operation', None, 'git.push',
                                     action='remove'))
        self.assertEqual(describe_changes(config, one, TARGETS)[0]['note'],
                         'ほかの設定で止まったままです')
        row = describe_changes(one, applied(one, change(
            'feature', 'git', action='remove')), TARGETS)[0]
        self.assertEqual((row['note'], row['level']),
                         ('できることが増えます', 'grant'))
        self.assertEqual(describe_changes(config, config, TARGETS), [])


class OperationViewTest(unittest.TestCase):
    def test_view_agrees_with_the_decision_for_everyone(self):
        config = config_of(
            capability_features={'git': False, 'model': 'x'},
            capability_operations={'task.read': {'until': later(hours=1)},
                                   'source.read': {'until': later(hours=-1)}},
            capability_resource_operations={
                'workspace:self': {'source.list': False}})
        rows = operation_states(config, read_rules(config, TARGETS))
        for row in rows:
            if row['state'] == 'none' or row['id'] == 'service.status':
                continue
            decision = authorize_operation(config, row['id'])
            self.assertEqual(row['state'] == 'stopped',
                             not decision['allowed'], row)
        by_id = {row['id']: row for row in rows}
        self.assertEqual(by_id['source.list']['state'], 'partial')
        self.assertEqual(by_id['source.read']['state'], 'open')

    def test_closed_gate_is_explained_separately(self):
        rows = {r['id']: r for r in operation_states({}, [])}
        self.assertEqual(rows['git.push']['state'], 'open')
        self.assertIn('Git push', rows['git.push']['reasons'][0])
        self.assertEqual(rows['model.delegate']['reasons'], [])


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / 'app'
        self.base.mkdir()
        self.local = self.base / 'config.local.json'
        (self.base / 'config.json').write_text(
            json.dumps({'development': {'workspaces': {'self': '.'}}}),
            encoding='utf-8')
        self.local.write_text(json.dumps({
            'keep': 1, 'development': {'allow_git_push': True}}),
            encoding='utf-8')
        self.database = Path(self.tmp.name) / 'db.sqlite3'
        with sqlite3.connect(self.database) as c:
            c.execute('CREATE TABLE auth_users(username TEXT, user_id TEXT,'
                      ' role TEXT, disabled INTEGER)')
            c.execute("INSERT INTO auth_users VALUES "
                      "('hanako','u1','admin',0)")
        c.close()
        self.store = RemoteSettingsStore(self.base)
        self.config = self.store.load_merged_config()
        app = FastAPI()

        @app.middleware('http')
        async def inject(request: Request, call_next):
            request.state.principal = {
                'kind': request.headers.get('x-kind', 'user'),
                'role': request.headers.get('x-role', 'admin'),
                'user_id': 'u1', 'username': 'hanako'}
            return await call_next(request)

        def apply_saved():
            self.config.clear()
            self.config.update(self.store.load_merged_config())

        install_capability_settings(
            app, lambda: sqlite3.connect(self.database), self.config,
            self.store, lambda: [{'agent_id': 'a1', 'name': '作業PC'}],
            apply_saved, lambda request: 'admin:hanako')
        self.client = TestClient(app)

    def view(self):
        response = self.client.get(PATH)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def patch(self, *changes, **extra):
        body = {'changes': list(changes), 'confirm': True,
                'expected_revision': self.view()['revision'], **extra}
        return self.client.patch(PATH, json=body)

    def test_only_a_logged_in_admin_can_see_or_change(self):
        for headers in ({'x-kind': 'api_key'}, {'x-kind': 'mcp_key'},
                        {'x-kind': 'gateway_key'}, {'x-role': 'operator'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get(
                    PATH, headers=headers).status_code, 403)
                self.assertEqual(self.client.patch(
                    PATH, headers=headers, json={}).status_code, 403)
        self.assertEqual(self.client.get(
            PATH, headers={'x-kind': 'gateway_user'}).status_code, 200)
        # 中継からも画面は使える。だれが使えるかは上の判定で決まる。
        self.assertTrue(web_api_allowed(PATH))
        self.assertEqual(required_category(PATH), 'settings')

    def test_save_takes_effect_and_can_be_undone(self):
        before = self.local.read_text(encoding='utf-8')
        deny = change('feature', 'git')
        preview = self.patch(deny, dry_run=True).json()
        self.assertFalse(preview['saved'])
        self.assertEqual(preview['changes'][0]['text'], '制限なし → 止める')
        self.assertEqual(self.local.read_text(encoding='utf-8'), before)
        saved = self.patch(deny)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()['saved'])
        self.assertFalse(authorize_operation(self.config, 'git.push')[
            'allowed'])
        data = json.loads(self.local.read_text(encoding='utf-8'))
        self.assertEqual(data['keep'], 1)
        self.assertTrue(data['development']['allow_git_push'])
        # 監査には、だれが何を変えたかが残る。
        audit = next(Path(self.tmp.name).glob(
            'runtime/remote-settings-audit-*.jsonl')).read_text(
                encoding='utf-8')
        self.assertIn('admin:hanako', audit)
        self.assertIn('制限なし → 止める', audit)
        undone = self.patch({**deny, 'action': 'remove'})
        self.assertEqual(undone.status_code, 200, undone.text)
        self.assertTrue(authorize_operation(self.config, 'git.push')[
            'allowed'])
        self.assertNotIn('capability_features', json.loads(
            self.local.read_text(encoding='utf-8'))['development'])

    def test_every_feature_stopped_can_still_be_restored(self):
        stop = [change('feature', f['id']) for f in self.view()['features']]
        self.assertEqual(self.patch(*stop).status_code, 200)
        back = self.patch(*({**c, 'action': 'remove'} for c in stop))
        self.assertEqual(back.status_code, 200, back.text)
        self.assertEqual(back.json()['rules'], [])

    def test_conflict_and_missing_confirmation_do_not_write(self):
        before = self.local.read_text(encoding='utf-8')
        deny = change('operation', None, 'git.push')
        self.assertEqual(self.patch(
            deny, expected_revision='old').status_code, 409)
        self.assertEqual(self.patch(deny, confirm=False).status_code, 400)
        self.assertEqual(self.local.read_text(encoding='utf-8'), before)

    def test_values_in_the_distributed_file_are_reported(self):
        (self.base / 'config.json').write_text(json.dumps({
            'development': {'capability_operations': {'git.push': False}}}),
            encoding='utf-8')
        response = self.patch(change('operation', None, 'git.push',
                                     action='remove'))
        self.assertEqual(response.status_code, 400)
        self.assertIn('config.json', response.json()['detail'])

    def test_hand_edited_file_is_shown_as_not_yet_effective(self):
        data = json.loads(self.local.read_text(encoding='utf-8'))
        data['development']['capability_operations'] = {'git.push': False}
        self.local.write_text(json.dumps(data), encoding='utf-8')
        view = self.view()
        self.assertTrue(view['file_differs'])
        self.assertEqual(len(view['rules']), 1)
        push = next(o for o in view['operations'] if o['id'] == 'git.push')
        self.assertEqual(push['state'], 'open')

    def test_names_are_readable_and_user_list_failure_is_survivable(self):
        view = self.view()
        self.assertIn('利用者「hanako」',
                      [p['label'] for p in view['principals']])
        self.assertIn('エージェント「作業PC」',
                      [r['label'] for r in view['resources']])
        self.patch(change('principal', 'user:u1', 'git.push'))
        with sqlite3.connect(self.database) as c:
            c.execute('DROP TABLE auth_users')
        c.close()
        view = self.view()
        self.assertTrue(view['target_error'])
        self.assertEqual(view['rules'][0]['state'], 'active')
        undone = self.patch(change('principal', 'user:u1', 'git.push',
                                   action='remove'))
        self.assertEqual(undone.status_code, 200, undone.text)

    def test_revision_ignores_unrelated_settings(self):
        self.assertEqual(revision(config_of(allow_git_push=True)),
                         revision(config_of(allow_git_push=False)))


if __name__ == '__main__':
    unittest.main()
