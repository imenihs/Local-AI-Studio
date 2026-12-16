"""ユーザー別ワークスペース割当の回帰試験。実環境には触れない。"""
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from studio.resource_grants import WorkspaceGrants, ResourceGrantError


class WorkspaceGrantTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'studio-project' / 'app'
        self.base.mkdir(parents=True)
        self.a = root / 'alice'
        self.b = root / 'bob'
        (self.a / 'child').mkdir(parents=True)
        self.b.mkdir()
        self.database = root / 'grants.sqlite3'
        self.config = {'development': {'workspaces': {
            'self': str(self.base), 'project': str(self.base.parent),
            'alias-studio': str(self.base.parent), 'a': str(self.a),
            'alias-a': str(self.a), 'a-child': str(self.a / 'child'),
            'b': str(self.b)}}}
        self.grants = WorkspaceGrants(self.db, self.base, self.config)

    def db(self):
        return sqlite3.connect(self.database)

    def test_external_transaction_rollback_and_commit(self):
        self.grants.replace('alice-id', ['a'])
        with closing(self.db()) as c:
            c.execute("CREATE TABLE fixture_revision(value INTEGER NOT NULL)")
            c.execute("INSERT INTO fixture_revision VALUES (1)")
            c.commit()
            for commit in (False, True):
                with self.subTest(commit=commit):
                    c.execute('BEGIN IMMEDIATE')
                    c.execute("UPDATE fixture_revision SET value=2")
                    self.assertEqual(self.grants._replace_in_tx(c, 'alice-id', ['b']), ['b'])
                    self.assertTrue(c.in_transaction)
                    self.assertEqual(self.grants._list_in_tx(c, 'alice-id'), ['b'])
                    self.assertEqual(self.grants._require_in_tx(c, 'alice-id', 'b'),
                                     self.b.resolve())
                    with self.assertRaises(ResourceGrantError):
                        self.grants._require_in_tx(c, 'alice-id', 'a')
                    # 別接続は未確定変更を観測しない。
                    self.assertEqual(self.grants.list_for('alice-id'), ['a'])
                    if commit:
                        c.commit()
                    else:
                        c.rollback()
                    with closing(self.db()) as check:
                        self.assertEqual(check.execute("SELECT value FROM fixture_revision").fetchone(),
                                         (2 if commit else 1,))
                        self.assertEqual(check.execute(
                            "SELECT workspace FROM dev_workspace_claim_history ORDER BY workspace"
                        ).fetchall(), [('a',), ('b',)] if commit else [('a',)])
                    self.assertEqual(self.grants.list_for('alice-id'), ['b'] if commit else ['a'])
        with self.assertRaises(ResourceGrantError):
            self.grants.replace('bob-id', ['a'])

    def test_external_transaction_failure_requires_caller_rollback(self):
        self.grants.replace('alice-id', ['a'])
        with closing(self.db()) as c:
            c.execute("CREATE TABLE fixture_revision(value INTEGER NOT NULL)")
            c.execute("INSERT INTO fixture_revision VALUES (1)")
            # 履歴追加・旧割当DELETE後、新割当INSERT時の失敗。
            c.execute("""CREATE TRIGGER fixture_fail BEFORE INSERT ON dev_workspace_grants
                         WHEN NEW.workspace='b' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
            c.commit()
            c.execute('BEGIN IMMEDIATE')
            c.execute("UPDATE fixture_revision SET value=2")
            with self.assertRaises(sqlite3.IntegrityError):
                self.grants._replace_in_tx(c, 'alice-id', ['b'])
            self.assertTrue(c.in_transaction)
            self.assertEqual(self.grants._list_in_tx(c, 'alice-id'), [])
            self.assertEqual(c.execute("SELECT value FROM fixture_revision").fetchone(), (2,))
            c.rollback()
            self.assertEqual(c.execute("SELECT value FROM fixture_revision").fetchone(), (1,))
            self.assertEqual(c.execute("SELECT workspace FROM dev_workspace_claim_history").fetchall(),
                             [('a',)])
        self.assertEqual(self.grants.list_for('alice-id'), ['a'])
        # 公開ラッパーは自らrollbackを所有する。
        with self.assertRaises(sqlite3.IntegrityError):
            self.grants.replace('alice-id', ['b'])
        self.assertEqual(self.grants.list_for('alice-id'), ['a'])
        with closing(self.db()) as c:
            self.assertEqual(c.execute("SELECT workspace FROM dev_workspace_claim_history").fetchall(),
                             [('a',)])
            c.execute("DROP TRIGGER fixture_fail")
            c.commit()
        self.assertEqual(self.grants.replace('alice-id', ['b']), ['b'])

    def test_internal_functions_require_caller_transaction(self):
        with closing(self.db()) as c:
            for method, args in (
                (self.grants._list_in_tx, ('alice-id',)),
                (self.grants._require_in_tx, ('alice-id', 'a')),
                (self.grants._replace_in_tx, ('alice-id', ['a'])),
            ):
                with self.subTest(method=method.__name__):
                    with self.assertRaises(ResourceGrantError):
                        method(c, *args)
                    self.assertFalse(c.in_transaction)
        self.assertEqual(self.grants.list_for('alice-id'), [])


    def test_default_deny_and_independent_users(self):
        with self.assertRaises(ResourceGrantError):
            self.grants.require('alice-id', 'a')
        self.grants.replace('alice-id', ['a'])
        self.grants.replace('bob-id', ['b'])
        self.assertEqual(self.grants.list_for('alice-id'), ['a'])
        self.assertEqual(self.grants.require('alice-id', 'a'), self.a.resolve())
        for owner, name in [('bob-id', 'a'), ('alice-id', 'b'),
                            ('new-alice-id', 'a'), (None, 'a')]:
            with self.assertRaises(ResourceGrantError):
                self.grants.require(owner, name)

    def test_alias_and_descendant_overlap_rejected_atomically(self):
        self.grants.replace('alice-id', ['a'])
        self.grants.replace('bob-id', ['b'])
        for name in ('a', 'alias-a', 'a-child'):
            with self.assertRaises(ResourceGrantError):
                self.grants.replace('bob-id', [name])
            self.assertEqual(self.grants.list_for('bob-id'), ['b'])

    def test_parent_overlap_rejected(self):
        self.grants.replace('alice-id', ['a-child'])
        with self.assertRaises(ResourceGrantError):
            self.grants.replace('bob-id', ['a'])

    def test_studio_and_its_alias_not_assignable(self):
        for name in ('self', 'project', 'alias-studio'):
            with self.assertRaises(ResourceGrantError):
                self.grants.replace('alice-id', [name])
            self.assertNotIn(name, self.grants.available())

    def test_changed_registration_fails_closed(self):
        self.grants.replace('alice-id', ['a'])
        self.config['development']['workspaces']['a'] = str(self.b)
        self.assertEqual(self.grants.list_for('alice-id'), [])
        with self.assertRaises(ResourceGrantError):
            self.grants.require('alice-id', 'a')

    def test_revoke_preserves_content_and_blocks_other_owners(self):
        self.grants.replace('alice-id', ['a'])
        secret = self.a / 'old-owner.txt'
        secret.write_text('old data', encoding='utf-8')
        self.grants.replace('alice-id', [])
        with self.assertRaises(ResourceGrantError):
            self.grants.require('alice-id', 'a')
        self.assertEqual(self.grants.list_for('alice-id'), [])
        for name in ('a', 'alias-a', 'a-child'):
            with self.assertRaises(ResourceGrantError):
                self.grants.replace('bob-id', [name])
        self.assertEqual(self.grants.list_for('bob-id'), [])
        self.assertEqual(secret.read_text(encoding='utf-8'), 'old data')
        # 同一の不変IDに対する復旧だけ許可する。
        self.grants.replace('alice-id', ['a'])
        self.assertEqual(self.grants.require('alice-id', 'a'), self.a.resolve())

    def test_revoked_history_persists_across_restart_and_remapping(self):
        self.grants.replace('alice-id', ['a-child'])
        self.grants.replace('alice-id', [])
        # 同じDBから復元。親領域や旧資源名の付け替えも別所有者には拒否。
        grants = WorkspaceGrants(self.db, self.base, self.config)
        with self.assertRaises(ResourceGrantError):
            grants.replace('bob-id', ['a'])
        self.config['development']['workspaces']['a-child'] = str(self.b)
        with self.assertRaises(ResourceGrantError):
            grants.replace('bob-id', ['a-child'])
        self.assertEqual(grants.list_for('bob-id'), [])

    def test_history_migrates_active_grants(self):
        # 旧スキーマ相当: 有効割当だけが存在し、帰属履歴テーブルが無い。
        self.grants.replace('alice-id', ['a'])
        with closing(self.db()) as c:
            c.execute('DROP TABLE dev_workspace_claim_history')
            c.commit()
        grants = WorkspaceGrants(self.db, self.base, self.config)
        self.assertEqual(grants.require('alice-id', 'a'), self.a.resolve())
        grants.replace('alice-id', [])
        with self.assertRaises(ResourceGrantError):
            grants.replace('bob-id', ['alias-a'])

    def test_conflict_rejects_both_after_revoke_and_restart(self):
        self.grants.replace('alice-id', ['a'])
        with closing(self.db()) as c:
            c.execute("UPDATE dev_workspace_claim_history SET owner_id=? WHERE workspace=?",
                      ('bob-id', 'a'))
            c.commit()
        self.assertEqual(self.grants.list_for('alice-id'), [])
        with self.assertRaises(ResourceGrantError):
            self.grants.require('alice-id', 'a')
        self.assertEqual(self.grants.diagnostics(),
                         [{'workspace': 'a', 'state': 'history_missing'}])
        for owner in ('alice-id', 'bob-id'):
            with self.assertRaises(ResourceGrantError):
                self.grants.replace(owner, ['a'])
        self.grants.replace('alice-id', [])
        grants = WorkspaceGrants(self.db, self.base, self.config)
        self.assertEqual(grants.diagnostics(),
                         [{'workspace': 'a', 'state': 'ownership_conflict'}])
        with closing(self.db()) as c:
            owners = c.execute("SELECT owner_id FROM dev_workspace_claim_history WHERE workspace='a' ORDER BY owner_id").fetchall()
        self.assertEqual(owners, [('alice-id',), ('bob-id',)])
        for owner in ('alice-id', 'bob-id'):
            for name in ('a', 'alias-a', 'a-child'):
                with self.subTest(owner=owner, name=name):
                    with self.assertRaises(ResourceGrantError):
                        grants.replace(owner, [name])
            self.assertEqual(grants.list_for(owner), [])

    def test_alias_cannot_bypass_missing_history(self):
        self.grants.replace('alice-id', ['a', 'b'])
        with closing(self.db()) as c:
            c.execute("DELETE FROM dev_workspace_claim_history WHERE workspace='a'")
            c.commit()
        for name in ('a', 'alias-a', 'a-child'):
            with self.subTest(name=name):
                with self.assertRaises(ResourceGrantError):
                    self.grants.replace('alice-id', [name, 'b'])
                self.assertEqual(self.grants.list_for('alice-id'), ['b'])
                self.assertEqual(self.grants.diagnostics(), [
                    {'workspace': 'a', 'state': 'history_missing'},
                    {'workspace': 'b', 'state': 'active'}])
        # 解除は明示的に許可し、旧帰属は保持する。
        self.grants.replace('alice-id', ['b'])
        with self.assertRaises(ResourceGrantError):
            self.grants.replace('bob-id', ['alias-a'])
        self.assertEqual(self.grants.replace('alice-id', ['alias-a', 'b']),
                         ['alias-a', 'b'])

    def test_alias_cannot_bypass_changed_root(self):
        self.grants.replace('alice-id', ['a'])
        self.config['development']['workspaces']['a'] = str(self.b)
        self.config['development']['workspaces']['alias-b'] = str(self.b)
        for name in ('a', 'alias-a', 'a-child', 'alias-b', 'b'):
            with self.subTest(name=name):
                with self.assertRaises(ResourceGrantError):
                    self.grants.replace('alice-id', [name])
                self.assertEqual(self.grants.list_for('alice-id'), [])
                self.assertEqual(self.grants.diagnostics(),
                                 [{'workspace': 'a', 'state': 'root_changed'}])
        with closing(self.db()) as c:
            self.assertEqual(c.execute(
                "SELECT workspace, owner_id FROM dev_workspace_grants").fetchall(),
                [('a', 'alice-id')])
        self.grants.replace('alice-id', [])
        with self.assertRaises(ResourceGrantError):
            self.grants.replace('bob-id', ['alias-a'])
        self.assertEqual(self.grants.replace('alice-id', ['alias-a']), ['alias-a'])

    def test_healthy_alias_replace_is_not_rejected(self):
        self.grants.replace('alice-id', ['a'])
        self.assertEqual(self.grants.replace('alice-id', ['alias-a']), ['alias-a'])
        self.assertEqual(self.grants.diagnostics(),
                         [{'workspace': 'alias-a', 'state': 'active'}])
        self.grants.replace('alice-id', [])
        self.assertEqual(self.grants.replace('alice-id', ['a']), ['a'])

    def test_missing_history_is_not_silently_restored_on_restart(self):
        self.grants.replace('alice-id', ['a'])
        with closing(self.db()) as c:
            c.execute("DELETE FROM dev_workspace_claim_history")
            c.commit()
        grants = WorkspaceGrants(self.db, self.base, self.config)
        self.assertEqual(grants.list_for('alice-id'), [])
        self.assertEqual(grants.diagnostics(), [{'workspace': 'a', 'state': 'history_missing'}])
        with self.assertRaises(ResourceGrantError):
            grants.require('alice-id', 'a')
        with self.assertRaises(ResourceGrantError):
            grants.replace('alice-id', ['a'])
        grants.replace('alice-id', [])
        with self.assertRaises(ResourceGrantError):
            grants.replace('bob-id', ['alias-a'])

    def test_legacy_history_primary_key_migration_preserves_conflict(self):
        self.grants.replace('alice-id', ['a'])
        with closing(self.db()) as c:
            c.execute("DROP TABLE dev_workspace_claim_history")
            c.execute("""CREATE TABLE dev_workspace_claim_history(
                workspace TEXT NOT NULL, owner_id TEXT NOT NULL,
                root_identity TEXT NOT NULL, PRIMARY KEY(workspace,root_identity))""")
            c.execute("""INSERT INTO dev_workspace_claim_history
                SELECT workspace,'bob-id',root_identity FROM dev_workspace_grants""")
            c.commit()
        grants = WorkspaceGrants(self.db, self.base, self.config)
        self.assertEqual(grants.diagnostics(),
                         [{'workspace': 'a', 'state': 'ownership_conflict'}])
        self.assertEqual(grants.list_for('alice-id'), [])
        with self.assertRaises(ResourceGrantError):
            grants.require('alice-id', 'a')
        grants.replace('alice-id', [])
        for owner in ('alice-id', 'bob-id'):
            with self.assertRaises(ResourceGrantError):
                grants.replace(owner, ['alias-a'])


class Stage2FoundationTest(WorkspaceGrantTest):
    """第2段階内部基盤: revision・監査・予約。実行入口は開かない。"""

    def test_revision_replace_and_audit(self):
        self.assertEqual(self.grants.revision_for('alice-id'), 0)
        out = self.grants.replace_with_revision('alice-id', ['a'], 0,
                                                actor_id='admin-id')
        self.assertEqual(out, {'workspaces': ['a'], 'revision': 1,
                               'changed': True})
        # 同一集合は変更なし・revision不変。
        out = self.grants.replace_with_revision('alice-id', ['a'], 1)
        self.assertFalse(out['changed'])
        self.assertEqual(self.grants.revision_for('alice-id'), 1)
        # stale revisionは拒否し、割当も監査成功行も増えない。
        with self.assertRaises(ResourceGrantError) as cm:
            self.grants.replace_with_revision('alice-id', [], 0)
        self.assertEqual(cm.exception.code, 'REVISION_CONFLICT')
        self.assertEqual(self.grants.list_for('alice-id'), ['a'])
        with closing(self.db()) as c:
            rows = c.execute("SELECT operation,result_code FROM dev_grant_audit").fetchall()
        self.assertEqual(rows, [('replace', 'OK')])

    def test_reservation_blocks_removal_and_overlap(self):
        self.grants.replace_with_revision('alice-id', ['a'], 0)
        made = self.grants.reserve('alice-id', ['a'], 'op-1')
        self.assertEqual(made[0]['state'], 'held')
        # 冪等再送は同じ予約を返し、異なる要求は拒否。
        self.assertEqual(self.grants.reserve('alice-id', ['a'], 'op-1'), made)
        with self.assertRaises(ResourceGrantError):
            self.grants.reserve('alice-id', ['b'], 'op-1')
        # 予約中の解除はRESOURCE_BUSYで全体不変。
        with self.assertRaises(ResourceGrantError) as cm:
            self.grants.replace_with_revision('alice-id', [], 1)
        self.assertEqual(cm.exception.code, 'RESOURCE_BUSY')
        self.assertEqual(self.grants.list_for('alice-id'), ['a'])
        self.assertEqual(self.grants.revision_for('alice-id'), 1)
        # 未割当資源は予約できない。
        with self.assertRaises(ResourceGrantError):
            self.grants.reserve('alice-id', ['b'], 'op-2')

    def test_reservation_state_machine_requires_evidence(self):
        self.grants.replace_with_revision('alice-id', ['a'], 0)
        rid = self.grants.reserve('alice-id', ['a'], 'op-1')[0]['reservation_id']
        # 証拠なし解放・未起動確認なし期限解放・旧世代はすべて拒否。
        for call in (lambda: self.grants.release(rid),
                     lambda: self.grants.expire_held(rid),
                     lambda: self.grants.dispatch(rid, generation=99)):
            with self.assertRaises(ResourceGrantError):
                call()
        self.assertEqual(self.grants.dispatch(rid)['state'], 'running')
        # runningは期限解放できない。
        with self.assertRaises(ResourceGrantError):
            self.grants.expire_held(rid, not_dispatched=True)
        self.assertEqual(self.grants.begin_drain(rid)['state'], 'draining')
        # 真偽値・不完全な証拠では解放できない。
        for bad in (True, {'complete': True},
                    {'complete': False, 'result_collected': True}):
            with self.assertRaises(ResourceGrantError):
                self.grants.release(rid, evidence=bad)
        self.assertEqual(
            self.grants.release(
                rid, evidence={'complete': True,
                               'result_collected': True})['state'],
            'released')
        # 解放後は解除できる。
        out = self.grants.replace_with_revision('alice-id', [], 1)
        self.assertEqual(out['revision'], 2)

    def test_denial_audit_is_separate(self):
        self.assertTrue(self.grants.record_denial_audit(
            'admin-id', 'alice-id', 'replace', 'REVISION_CONFLICT', 'corr-1'))
        with closing(self.db()) as c:
            rows = c.execute(
                "SELECT operation,result_code,correlation_id FROM dev_grant_audit").fetchall()
        self.assertEqual(rows, [('replace', 'REVISION_CONFLICT', 'corr-1')])
