# -*- coding: utf-8 -*-
"""開発対象の持ち主を、別の利用者へ変える（マルチユーザー設計 §94、M-04）。

割当の解除とは別の操作にする。解除しても持ち主の記録は残り、別の人には
付けられない。ここでは、動いている作業と書きかけが無いことを確かめてから、
持ち主の記録ごと移す。前の持ち主のジョブ・候補・履歴は移さない。
WorkspaceGrants へ合成し、状態は持たない。
"""
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from contextlib import closing
from pathlib import Path

from .os_identity import identity_path
from .resource_grants_reservation import ResourceGrantError, _overlap


def worktree_changes(root):
    """未コミットの変更の数。Git で管理していなければ None。

    調べられないときは RuntimeError。変更なしとは扱わない。
    """
    root = Path(root)
    managed = any((p / '.git').exists() for p in (root, *root.parents))
    if not managed:
        return None
    exe = shutil.which('git')
    if not exe:
        raise RuntimeError('git が見つかりません')
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_OPTIONAL_LOCKS': '0', 'LC_ALL': 'C.UTF-8'}
    try:
        done = subprocess.run(
            [exe, '-C', str(root), '-c', 'core.fsmonitor=false', 'status',
             '--porcelain=v1', '-z', '--untracked-files=all', '--no-renames',
             '--', '.'], capture_output=True, env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError('git status を実行できません') from e
    if done.returncode:
        raise RuntimeError('git status が失敗しました')
    return sum(1 for line in done.stdout.split(b'\0') if line)


def _blocker(code, message):
    return {'code': code, 'message': message}


class WorkspaceTransferMixin:
    """WorkspaceGrants へ組み込む、持ち主の変更。"""

    @staticmethod
    def _init_transfers(c):
        # 移した記録は消さず、ここへ残す。1行が、終わらせた持ち主の記録1件。
        c.execute("""CREATE TABLE IF NOT EXISTS dev_workspace_transfers(
            id INTEGER PRIMARY KEY AUTOINCREMENT, transfer_id TEXT NOT NULL,
            at REAL NOT NULL, actor_id TEXT NOT NULL,
            workspace TEXT NOT NULL, root_identity TEXT NOT NULL,
            from_owner TEXT NOT NULL, to_owner TEXT NOT NULL)""")

    def owners(self):
        """管理面専用。持ち主の記録がある登録名と、その人のID。"""
        with closing(self.db()) as c:
            claims = self._claims(c)
            granted = dict(c.execute(
                'SELECT workspace,owner_id FROM dev_workspace_grants'
            ).fetchall())
        result = []
        for name in self.available():
            root = self._root(name)
            holders = sorted({owner for ws, owner, identity in claims
                              if ws == name or _overlap(root, identity)})
            if holders:
                result.append({'workspace': name, 'owners': holders,
                               'granted': granted.get(name)})
        return result

    def _names_same_place(self, name, workspace, root):
        """登録名が、対象と同じか重なるフォルダを指すか。"""
        if name == workspace:
            return True
        roots = self.config.get('development', {}).get('workspaces', {})
        try:
            path = Path(roots[name])
            path = (path if path.is_absolute() else self.base / path).resolve()
        except (KeyError, TypeError, OSError, RuntimeError, ValueError):
            return False
        return path == root or root in path.parents or path in root.parents

    def _running_in_tx(self, c, workspace, identity):
        """対象でまだ動いている作業。読めない記録は、動いている扱いにする。"""
        root, found = Path(identity_path(identity)), []
        for _rid, _owner, _ws, other, state in \
                self._active_reservations_in_tx(c):
            if _overlap(identity, other):
                found.append(_blocker('JOB_NOT_ENDED', (
                    '終わったか確かめられないジョブがあります。PCを再起動すると、'
                    '終わったことを確かめられます') if state == 'draining' else
                    'ジョブが動いています。終わるのを待つか、/dev で中止してください'))
        tables = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table, what in (('dev_jobs', 'ジョブ'),
                            ('dev_workflows', '開発計画')):
            if table not in tables:
                continue
            for (raw,) in c.execute(
                    'SELECT request FROM %s WHERE status IN '
                    "('queued','running')" % table).fetchall():
                try:
                    request = json.loads(raw)
                    parts = request['steps'] if table == 'dev_workflows' \
                        else [request]
                    names = {p.get('workspace') or 'self' for p in parts}
                except (AttributeError, KeyError, TypeError, ValueError):
                    names = {workspace}
                if any(self._names_same_place(n, workspace, root)
                       for n in names):
                    found.append(_blocker('JOB_NOT_ENDED', what + (
                        'が動いています。終わるのを待つか、/dev で中止してください')))
        return list({b['message']: b for b in found}.values())

    def _plan_in_tx(self, c, workspace, to_owner):
        """移すものと、止める理由を出す。何も書かない。"""
        identity = self._root(workspace)
        target = Path(identity_path(identity))
        moves, blockers = [], []
        for name, owner, other in sorted(set(map(tuple, self._claims(c)))):
            if owner == to_owner or not (
                    name == workspace or _overlap(identity, other)):
                continue
            path = Path(identity_path(other))
            if path == target or target in path.parents:
                moves.append((name, owner, other))
            elif path in target.parents:
                blockers.append(_blocker('PARENT_OWNED', (
                    'これを含むフォルダ「%s」にも、前の持ち主がいます。'
                    '「%s」の持ち主を変えてください') % (name, name)))
            else:
                blockers.append(_blocker('NAME_REUSED', (
                    '登録名「%s」は、以前は別のフォルダを指していました。'
                    'このフォルダを、別の名前で登録してください') % workspace))
        owners = sorted({owner for _name, owner, _other in moves})
        if not moves and not blockers:
            raise ResourceGrantError(
                '別の持ち主がいません。上の割当で付けられます',
                'TRANSFER_NOT_NEEDED')
        blockers += self._running_in_tx(c, workspace, identity)
        digest = hashlib.sha256(json.dumps(
            [workspace, to_owner, identity, moves, self._config_generation(),
             [self._revision_in_tx(c, o) for o in (*owners, to_owner)]],
            ensure_ascii=False).encode('utf-8')).hexdigest()
        return {'identity': identity, 'moves': moves, 'owners': owners,
                'covers': sorted({m[0] for m in moves} - {workspace}),
                'blockers': blockers, 'digest': digest}

    def transfer_plan(self, workspace, to_owner):
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            self._release_ended_in_tx(c)
            plan = self._plan_in_tx(c, workspace, to_owner)
            c.commit()
            return plan

    def transfer(self, workspace, to_owner, digest, actor_id):
        """見せた内容から変わっていなければ、持ち主を変える。

        未コミットの変更と正式反映の途中は、呼出側が先に確かめる。
        """
        with closing(self.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                self._release_ended_in_tx(c)
                plan = self._plan_in_tx(c, workspace, to_owner)
                if plan['digest'] != digest:
                    raise ResourceGrantError(
                        '確認した後に、割当か登録が変わりました。もう一度確認してください',
                        'REVISION_CONFLICT')
                if plan['blockers']:
                    raise ResourceGrantError(
                        plan['blockers'][0]['message'], 'TRANSFER_BLOCKED')
                now, transfer_id = time.time(), uuid.uuid4().hex
                for name, owner, identity in plan['moves']:
                    c.execute('INSERT INTO dev_workspace_transfers(transfer_id,'
                              'at,actor_id,workspace,root_identity,from_owner,'
                              'to_owner) VALUES (?,?,?,?,?,?,?)',
                              (transfer_id, now, actor_id, name, identity,
                               owner, to_owner))
                    for table in ('dev_workspace_claim_history',
                                  'dev_workspace_grants'):
                        c.execute('DELETE FROM %s WHERE workspace=? AND '
                                  'owner_id=? AND root_identity=?' % table,
                                  (name, owner, identity))
                c.execute('INSERT OR IGNORE INTO dev_workspace_claim_history'
                          '(workspace,owner_id,root_identity) VALUES (?,?,?)',
                          (workspace, to_owner, plan['identity']))
                c.execute('INSERT OR REPLACE INTO dev_workspace_grants'
                          '(workspace,owner_id,root_identity) VALUES (?,?,?)',
                          (workspace, to_owner, plan['identity']))
                for owner in (*plan['owners'], to_owner):
                    c.execute('INSERT INTO dev_grant_revisions VALUES (?,1) '
                              'ON CONFLICT(owner_id) DO UPDATE '
                              'SET revision=revision+1', (owner,))
                    self._audit_in_tx(
                        c, actor_id, owner, 'transfer_to'
                        if owner == to_owner else 'transfer_from', 'OK',
                        'workspace:' + workspace)
                c.commit()
                return {'workspace': workspace, 'from': plan['owners'],
                        'to': to_owner, 'transfer_id': transfer_id}
            except BaseException:
                c.rollback()
                raise

    def require_unmoved(self, job_id):
        """持ち主が変わる前の、前の持ち主の候補なら、反映も戻しもさせない。"""
        with closing(self.db()) as c:
            row = c.execute('SELECT request,created FROM dev_jobs WHERE id=?',
                            (job_id,)).fetchone()
            if row is None:
                raise KeyError('Unknown job')
            try:
                request = json.loads(row[0])
                owner = request.get('owner_id')
                name = request.get('workspace') or 'self'
            except (AttributeError, TypeError, ValueError):
                raise ValueError('ジョブの記録が壊れています') from None
            moved = owner and c.execute(
                'SELECT 1 FROM dev_workspace_transfers WHERE workspace=?'
                ' AND from_owner=? AND at>? LIMIT 1',
                (name, owner, row[1])).fetchone()
        if moved:
            raise ValueError('この候補を作った後に、対象の持ち主が変わりました。'
                             '今の持ち主が、新しいジョブで作り直してください')
