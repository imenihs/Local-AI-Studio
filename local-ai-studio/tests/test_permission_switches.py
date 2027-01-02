# -*- coding: utf-8 -*-
"""許可のスイッチ（機能別認可設計 §79、設計ID N-02）。

画面で切り替えた値が本当に効くこと、効かないときに理由と直し方が出ること、
触っていない設定を変えないことを確かめる。
"""
import json
import os
import unittest
from unittest.mock import patch

from studio.capability_registry import authorize_alias
from studio.permission_labels import LABELS, METHODS, SWITCHES, not_allowed
from studio.permission_status import (_DEVELOPMENT_KEYS, effective_permission,
                                      permission_status, why_not)
from studio.permission_switches import read_switches
from tests import test_capability_settings as base
from tests.test_capability_settings import PATH, change, later


def switch(key, on=True, until=None):
    return {'action': 'set', 'scope': 'switch', 'target': key,
            'operation_id': None, 'on': on, 'until': until}


class TableTest(unittest.TestCase):
    def test_every_permission_has_a_place_to_change_it(self):
        # 一覧に出る許可は、スイッチか、接続先の画面のどちらかで変えられる。
        # 変える場所の無い許可を、二度と足さない。
        for row in permission_status({}):
            self.assertTrue(row['key'] in LABELS or row['key'] in METHODS,
                            row['key'])
        self.assertEqual(len(_DEVELOPMENT_KEYS) + 2, len(SWITCHES))

    def test_refusal_says_where_to_change(self):
        for key in LABELS:
            self.assertIn('/remote の「操作の許可」', not_allowed(key))
        for key in METHODS:
            self.assertIn('/remote の「' + METHODS[key][1], not_allowed(key))


class ReasonTest(unittest.TestCase):
    def row(self, key, **development):
        return next(r for r in read_switches({'development': development})
                    if r['key'] == key)

    def test_tells_what_else_is_needed(self):
        self.assertIn('も許可すると使えます', self.row(
            'allow_git_push', allow_git_push=True)['reason'])
        self.assertIn(LABELS['allow_source_read'], self.row(
            'allow_isolated_exec',
            remote={'allow_isolated_exec': True})['reason'])
        with patch.dict(os.environ):
            os.environ.pop('LOCALAI_ENABLE_UNSANDBOXED_TESTS', None)
            self.assertIn('start.local.bat', self.row(
                'allow_host_test_execution',
                allow_host_test_execution=True)['reason'])
            self.assertIn('start.local.bat', why_not(
                {'development': {'allow_host_test_execution': True}},
                'allow_host_test_execution'))

    def test_off_is_not_a_problem_to_report(self):
        self.assertEqual([r['reason'] for r in read_switches({})],
                         [''] * len(SWITCHES))


class SaveTest(base.ApiTest):
    """本物の保存を通す。準備だけを使い、継承した検査は走らせない。"""

    def saved(self):
        return json.loads(self.local.read_text(encoding='utf-8'))

    def find(self, view, key):
        return next(r for r in view['switches'] if r['key'] == key)

    def test_switch_takes_effect_and_touches_nothing_else(self):
        on = switch('allow_mcp_restart')
        preview = self.patch(on, dry_run=True).json()
        self.assertEqual(preview['changes'], [{
            'key': 'switch:allow_mcp_restart',
            'label': LABELS['allow_mcp_restart'], 'text': '禁止 → 許可',
            'note': 'できることが増えます', 'level': 'grant'}])
        self.assertTrue(self.find(preview, 'allow_mcp_restart')['effective'])
        self.assertNotIn('allow_mcp_restart', self.saved()['development'])
        self.assertTrue(self.patch(on).json()['saved'])
        self.assertTrue(
            authorize_alias(self.config, 'studio_restart')['allowed'])
        self.assertEqual(self.saved(), {'keep': 1, 'development': {
            'allow_git_push': True, 'allow_mcp_restart': True}})
        self.patch(switch('allow_mcp_restart', False))
        self.assertFalse(
            authorize_alias(self.config, 'studio_restart')['allowed'])

    def test_remote_switch_keeps_the_other_remote_settings(self):
        data = self.saved()
        data['development']['remote'] = {'allow_ssh': True}
        self.local.write_text(json.dumps(data), encoding='utf-8')
        self.patch(switch('allow_web_search'))
        self.assertEqual(self.saved()['development']['remote'],
                         {'allow_ssh': True, 'allow_web_search': True})

    def test_limit_expires_and_can_be_allowed_again(self):
        self.patch(switch('allow_mcp_restart', until=later(hours=1)))
        self.assertTrue(self.find(
            self.view(), 'allow_mcp_restart')['until_text'])
        data = self.saved()
        data['development']['permission_until']['allow_mcp_restart'] = \
            later(hours=-1)
        self.local.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.find(
            self.view(), 'allow_mcp_restart')['reason'], '期限切れです')
        again = self.patch(switch('allow_mcp_restart')).json()
        self.assertEqual(again['changes'][0]['text'],
                         '許可（期限切れ） → 許可')
        self.assertNotIn('permission_until', self.saved()['development'])
        self.assertTrue(effective_permission(
            self.config['development'], 'allow_mcp_restart'))

    def test_bad_changes_write_nothing(self):
        before = self.saved()
        for bad in (switch('enabled'), switch('allow_git_push', on='yes'),
                    switch('config_allowed_networks'),
                    switch('allow_mcp_restart', until=later(hours=-1)),
                    switch('allow_mcp_restart', until='soon')):
            self.assertEqual(self.patch(bad).status_code, 400, bad)
        self.assertEqual(self.saved(), before)

    def test_both_kinds_are_saved_together(self):
        found = self.patch(switch('allow_git_push', False),
                           change('feature', 'git')).json()
        self.assertEqual(len(found['changes']), 2)
        development = self.saved()['development']
        self.assertIs(development['allow_git_push'], False)
        self.assertEqual(development['capability_features'], {'git': False})

    def test_change_made_elsewhere_is_noticed(self):
        old = self.view()['revision']
        self.patch(switch('allow_mcp_restart'))
        response = self.client.patch(PATH, json={
            'confirm': True, 'expected_revision': old,
            'changes': [switch('allow_git_pull')]})
        self.assertEqual(response.status_code, 409)


for _name in dir(base.ApiTest):
    if _name.startswith('test_') and _name not in vars(SaveTest):
        setattr(SaveTest, _name, None)


if __name__ == '__main__':
    unittest.main()
