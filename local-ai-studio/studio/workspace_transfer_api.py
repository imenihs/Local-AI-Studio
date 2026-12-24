# -*- coding: utf-8 -*-
"""持ち主の変更の管理API（マルチユーザー設計 §94、M-04）。

使えるのは、個別にログインした admin だけ。先に「確認」で止まる理由と
渡るものを見せ、その内容から変わっていないときだけ実行する。
"""
import json
from contextlib import closing

from fastapi import Request

from .promotion import exclusive_writes, promotion_status
from .resource_grants_reservation import ResourceGrantError
from .user_auth import DEV_ROLES
from .workspace_transfer import _blocker, worktree_changes


def install_workspace_transfer(app, grants, jobs, busy, users, guard, refuse):
    """guard は admin の確認、refuse は拒否の応答、busy は委任中の対象。"""

    def names():
        return {u['user_id']: u['username'] for u in users()}

    def shown(user_id, known):
        return known.get(user_id) or '削除した利用者（%s）' % user_id[:8]

    def job_rows(workspaces):
        with closing(grants.db()) as c:
            rows = c.execute('SELECT id,status,request FROM dev_jobs').fetchall()
        for ident, status, raw in rows:
            try:
                request = json.loads(raw)
                name, owner = request.get('workspace') or 'self', \
                    request.get('owner_id')
            except (AttributeError, TypeError, ValueError):
                continue
            if name in workspaces:
                yield ident, status, owner

    def outside(plan, workspace):
        """DBの外にある、止める理由と注意。"""
        blockers, counts = [], {'jobs': 0, 'candidates': 0}
        covered = {workspace, *plan['covers']}
        for ident, status, owner in job_rows(covered):
            mine = owner in plan['owners']
            counts['jobs'] += mine
            if status != 'needs_review':
                continue
            state = (promotion_status(grants.base, ident) or {}).get('status')
            if state in ('recovery_required', 'unknown'):
                blockers.append(_blocker('RECOVERY_REQUIRED', (
                    '正式反映が途中で止まったジョブ（%s）があります。/dev で開いて'
                    '「反映を元に戻す」を押してください') % ident[:8]))
            elif mine and state != 'promoted' and not jobs.rejection(ident):
                counts['candidates'] += 1
        if any(name is not None and name in covered for name in busy()):
            blockers.append(_blocker('DELEGATION_RUNNING', (
                'この対象を読んでいる委任が動いています。終わるのを待つか、'
                '/dev の「AIへの委任」で取り消してください')))
        unversioned = False
        try:
            changes = worktree_changes(grants._root_path(workspace))
            unversioned = changes is None
            if changes:
                blockers.append(_blocker('UNCOMMITTED', (
                    'コミットしていない変更が%d件あります。前の持ち主の書きかけかも'
                    'しれないので、コミットするか片付けてください') % changes))
        except RuntimeError as e:
            blockers.append(_blocker('GIT_UNKNOWN', (
                'コミットしていない変更があるか調べられませんでした（%s）') % e))
        return blockers, counts, unversioned

    def chosen(p):
        for user in users():
            if user['user_id'] == p.get('user_id'):
                if user['disabled'] or user['role'] not in DEV_ROLES:
                    raise ResourceGrantError(
                        '渡す相手に開発の権限がありません', 'PERMISSION_DENIED')
                return user
        raise ResourceGrantError('渡す相手がいません', 'GRANT_CONFLICT')

    @app.get('/api/v1/admin/resource-grants/owners')
    def workspace_owners(request: Request):
        guard(request)
        known = names()
        return {'owners': [{
            'workspace': o['workspace'], 'granted': o['granted'] is not None,
            'owners': [{'user_id': x, 'username': shown(x, known)}
                       for x in o['owners']]} for o in grants.owners()]}

    @app.post('/api/v1/admin/resource-grants/transfers/check')
    def transfer_check(request: Request, p: dict):
        actor = guard(request, True)
        try:
            user = chosen(p)
            plan = grants.transfer_plan(p.get('workspace'), user['user_id'])
        except ResourceGrantError as e:
            return refuse(e, actor['user_id'], p.get('user_id'), 'transfer')
        more, counts, unversioned = outside(plan, p['workspace'])
        known = names()
        return {'workspace': p['workspace'], 'to': user['username'],
                'from': [shown(o, known) for o in plan['owners']],
                'covers': plan['covers'], 'counts': counts,
                'blockers': plan['blockers'] + more,
                'unversioned': unversioned, 'digest': plan['digest']}

    @app.post('/api/v1/admin/resource-grants/transfers')
    def transfer_run(request: Request, p: dict):
        actor = guard(request, True)
        try:
            if p.get('confirm') is not True:
                raise ResourceGrantError('confirm=trueが必要です')
            user = chosen(p)
            # 調べてから移すまでの間に、正式反映がファイルを変えないようにする。
            with exclusive_writes():
                plan = grants.transfer_plan(p.get('workspace'),
                                            user['user_id'])
                more, _counts, unversioned = outside(plan, p['workspace'])
                if unversioned and p.get('accept_unversioned') is not True:
                    more.append(_blocker('UNVERSIONED', (
                        'Git で管理していないので、書きかけがあるか調べられません。'
                        '前の持ち主に確かめて、チェックを入れてください')))
                if more:
                    raise ResourceGrantError(more[0]['message'],
                                             'TRANSFER_BLOCKED')
                done = grants.transfer(p['workspace'], user['user_id'],
                                       p.get('digest'), actor['user_id'])
        except ResourceGrantError as e:
            return refuse(e, actor['user_id'], p.get('user_id'), 'transfer')
        except RuntimeError as e:
            return refuse(ResourceGrantError(str(e), 'RESOURCE_BUSY'),
                          actor['user_id'], p.get('user_id'), 'transfer')
        known = names()
        return {**done, 'from': [shown(o, known) for o in done['from']],
                'to': user['username']}
