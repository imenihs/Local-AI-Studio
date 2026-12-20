# 一時的許可の期限（DESIGN_RECORD §54）の回帰テスト。
import unittest
from datetime import datetime, timedelta, timezone

from studio.permission_status import (effective_permission,
                                      permission_deadline, permission_status)


def _iso(delta):
    return (datetime.now(timezone.utc) + delta).isoformat()


class PermissionUntilTest(unittest.TestCase):
    def test_unset_keeps_existing_permission(self):
        dev = {'allow_auto_promote': True}
        self.assertTrue(effective_permission(dev, 'allow_auto_promote'))
        self.assertEqual(permission_deadline(dev, 'allow_auto_promote'),
                         (None, False, ''))

    def test_future_deadline_keeps_permission(self):
        dev = {'allow_auto_promote': True,
               'permission_until': {'allow_auto_promote': _iso(timedelta(hours=1))}}
        self.assertTrue(effective_permission(dev, 'allow_auto_promote'))

    def test_expired_deadline_disables_and_shows_reason(self):
        dev = {'allow_auto_promote': True,
               'permission_until': {'allow_auto_promote': _iso(timedelta(hours=-1))}}
        self.assertFalse(effective_permission(dev, 'allow_auto_promote'))
        row = [r for r in permission_status({'development': dev})
               if r['key'] == 'allow_auto_promote'][0]
        self.assertTrue(row['configured'])
        self.assertFalse(row['effective'])
        self.assertIn('期限切れ', row['reason'])
        self.assertIsNotNone(row['until'])

    def test_invalid_deadline_disables_instead_of_ignoring(self):
        dev = {'allow_git_push': True, 'git_tools': True,
               'permission_until': {'allow_git_push': 'not-a-date'}}
        self.assertFalse(effective_permission(dev, 'allow_git_push'))
        row = [r for r in permission_status({'development': dev})
               if r['key'] == 'allow_git_push'][0]
        self.assertFalse(row['effective'])
        self.assertIn('不正', row['reason'])

    def test_non_object_permission_until_disables(self):
        dev = {'allow_source_read': True, 'permission_until': 'soon'}
        self.assertFalse(effective_permission(dev, 'allow_source_read'))

    def test_other_key_deadline_does_not_affect(self):
        dev = {'allow_source_read': True,
               'permission_until': {'allow_git_push': _iso(timedelta(hours=-1))}}
        self.assertTrue(effective_permission(dev, 'allow_source_read'))

    def test_unknown_key_deadline_is_listed(self):
        dev = {'permission_until': {'allow_unknown_thing': _iso(timedelta(hours=-1))}}
        rows = [r for r in permission_status({'development': dev})
                if r['key'] == 'allow_unknown_thing']
        self.assertEqual(len(rows), 1)
        self.assertIn('期限切れ', rows[0]['reason'])


if __name__ == '__main__':
    unittest.main()
