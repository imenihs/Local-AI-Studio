# -*- coding: utf-8 -*-
"""資源割当の管理API・本人一覧（第2段階、家族限定で実行解禁）。

管理面は個別adminセッション（直接ログイン・中継申告とも、
2026-12-17 adminのみ解禁）。共有保守資格・中継キーでは開かない。
本人一覧は割当済み
資源だけ実行可能として返し、実行前確認（confirm=true）を必須とする。
"""
import sqlite3
from contextlib import closing

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .capability_registry import require_operation_switch
from .remote_settings import SettingsError, require_allowed_client
from .resource_grants import ResourceGrantError, WorkspaceGrants
from .user_auth import DEV_ROLES
from .workspace_transfer_api import install_workspace_transfer


def _error(status, code, message):
    return JSONResponse({'error': message, 'code': code}, status)


def install_resource_grants(app, db, base, config, jobs=None, busy=None):
    """jobs と busy（委任中の対象名を返す関数）があれば、持ち主の変更も開く。"""
    grants = WorkspaceGrants(db, base, config)

    def principal(request):
        return getattr(request.state, 'principal', None) or {}

    def require_direct_admin(request):
        # 個別adminセッションのみ（中継申告含む、2026-12-17解禁）。
        # 共有資格・中継キー・非adminは明示拒否する。
        p = principal(request)
        if p.get('kind') not in ('user', 'gateway_user') \
                or p.get('role') != 'admin' or not p.get('user_id'):
            raise HTTPException(403, '個別adminのログインが必要です')
        return p

    def users():
        try:
            with closing(db()) as c:
                rows = c.execute(
                    'SELECT username,user_id,role,disabled FROM auth_users '
                    'ORDER BY username').fetchall()
        except sqlite3.Error:
            raise HTTPException(503, '認可基盤を利用できません')
        return [{'username': r[0], 'user_id': r[1], 'role': r[2],
                 'disabled': bool(r[3])} for r in rows if r[1]]

    def target(user_id):
        for user in users():
            if user['user_id'] == user_id:
                return user
        return None

    def grant_error(e, actor_id=None, owner_id=None, operation='replace'):
        # 拒否監査は独立tx。失敗しても拒否分類は変えない。
        grants.record_denial_audit(actor_id, owner_id, operation, e.code)
        status = 409 if e.code in (
            'REVISION_CONFLICT', 'RESOURCE_BUSY', 'GRANT_CONFLICT',
            'TRANSFER_NOT_NEEDED', 'TRANSFER_BLOCKED',
            'PERMISSION_DENIED') else 400
        return _error(status, e.code, str(e))

    @app.get('/api/v1/admin/resource-grants')
    def admin_list(request: Request):
        require_direct_admin(request)
        result = []
        for user in users():
            result.append({**user,
                           'workspaces': grants.list_for(user['user_id']),
                           'revision': grants.revision_for(user['user_id'])})
        return {'users': result, 'available': grants.available(),
                'diagnostics': grants.diagnostics(),
                'execution_available': True}

    @app.get('/api/v1/admin/resource-grants/diagnostics')
    def admin_diagnostics(request: Request):
        require_direct_admin(request)
        return {'diagnostics': grants.diagnostics()}

    @app.post('/api/v1/admin/resource-grants/confirmations')
    def issue_confirmation(request: Request, p: dict):
        actor = require_direct_admin(request)
        # §59共通判定: 一覧・診断は対象外、割当書込だけ止める。
        require_operation_switch(config, 'admin.resource_assign')
        user = target(p.get('user_id'))
        if user is None:
            return _error(404, 'RESOURCE_NOT_AVAILABLE', '対象ユーザーがいません')
        if user['disabled'] or user['role'] not in DEV_ROLES:
            return _error(403, 'PERMISSION_DENIED',
                          '対象ユーザーに開発権限がありません')
        try:
            return grants.issue_confirmation(
                actor['user_id'], user['user_id'], p.get('workspace'))
        except ResourceGrantError as e:
            return grant_error(e, actor['user_id'], user['user_id'],
                               'issue_confirmation')

    @app.post('/api/v1/admin/resource-grants/confirmations/{confirmation_id}/confirm')
    def confirm_confirmation(request: Request, confirmation_id: str, p: dict):
        actor = require_direct_admin(request)
        require_operation_switch(config, 'admin.resource_assign')
        if p.get('confirm') is not True:
            return _error(400, 'GRANT_CONFLICT', 'confirm=trueが必要です')
        try:
            return grants.confirm_confirmation(actor['user_id'],
                                               confirmation_id)
        except ResourceGrantError as e:
            return grant_error(e, actor['user_id'], None,
                               'confirm_confirmation')

    @app.put('/api/v1/admin/resource-grants/{user_id}')
    def admin_replace(request: Request, user_id: str, p: dict):
        actor = require_direct_admin(request)
        require_operation_switch(config, 'admin.resource_assign')
        user = target(user_id)
        if user is None:
            return _error(404, 'RESOURCE_NOT_AVAILABLE', '対象ユーザーがいません')
        names = p.get('local_workspace_ids')
        if p.get('confirm') is not True:
            return _error(400, 'GRANT_CONFLICT', 'confirm=trueが必要です')
        if (user['disabled'] or user['role'] not in DEV_ROLES) \
                and names != []:
            return _error(403, 'PERMISSION_DENIED',
                          '対象ユーザーに開発権限がありません。解除のみ可能です')
        try:
            result = grants.replace_with_revision(
                user_id, names, p.get('expected_revision'),
                actor_id=actor['user_id'], require_claim=True)
        except ResourceGrantError as e:
            return grant_error(e, actor['user_id'], user_id, 'replace')
        return {**result, 'execution_available': True}

    @app.get('/api/v1/dev/resources')
    def own_resources(request: Request):
        # 本人一覧。割当済み資源だけ実行可能（家族限定・事故防止前提）。
        p = principal(request)
        if p.get('kind') not in ('user', 'gateway_user') \
                or not p.get('user_id'):
            return _error(403, 'PERMISSION_DENIED', '個別ログインが必要です')
        if p.get('role') not in DEV_ROLES:
            return _error(403, 'PERMISSION_DENIED', '開発権限がありません')
        try:
            names = grants.list_for(p['user_id'])
        except sqlite3.Error:
            return _error(503, 'AUTHORIZATION_UNAVAILABLE',
                          '認可基盤を利用できません')
        return {'resources': [{'id': name,
                               'operations': ['submit_job', 'read_source'],
                               'execution_available': True,
                               'requires_confirmation': True}
                              for name in names],
                'execution_available': bool(names),
                'requires_confirmation': True}

    def transfer_guard(request, write=False):
        actor = require_direct_admin(request)
        if write:
            require_operation_switch(config, 'admin.resource_assign')
        return actor

    if jobs is not None:
        install_workspace_transfer(app, grants, jobs, busy or (lambda: ()),
                                   users, transfer_guard, grant_error)
    return grants
