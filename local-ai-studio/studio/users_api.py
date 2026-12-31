# -*- coding: utf-8 -*-
"""利用者の管理と招待のAPI（設計ID M-01、user_auth.py から機能分割）。

変更できるのは、許可ネットワークから直接開いた管理者だけ。招待を受ける側の
入口（studio/invite_accept.py）は別にあり、公開URLからも使える。
"""
import sqlite3

import local_config
from fastapi import HTTPException, Request

from .access_audit import request_by
from .capability_registry import require_operation_switch
from .ownership import OwnershipError, assign_unowned, count_unowned
from .user_auth import INDIVIDUAL_KINDS, ROLES, UserAuthError, origin_ok


def install(S, store, principal, write_failed):
    from .remote_settings import SettingsError, require_allowed_client

    def require_local_admin(request):
        # ユーザ管理はローカル管理のみ: admin 主体（ミドルウェアで settings
        # カテゴリ判定済み）に加え、許可ネットワークからの直接接続を要求する。
        # 中継経由は送信元が localhost に見えるため、主体種別と Origin でも
        # 落とす（中継の Origin は公開URLで、Studio の Host と一致しない）。
        # 中継主体（個別ユーザ申告・共有キーセッションとも）は落とす。
        if principal(request).get('kind') in ('gateway_user', 'gateway_key') \
                or not origin_ok(request):
            raise HTTPException(
                403, 'ユーザ管理は許可ネットワークからの直接アクセスでのみ'
                     '許可されます（中継経由では変更できません）')
        allowed = ((S.CONFIG.get('development') or {}).get('remote') or {}
                   ).get('config_allowed_networks')
        try:
            require_allowed_client(
                request.client.host if request.client else None,
                request.headers, allowed)
        except SettingsError as e:
            raise HTTPException(403, str(e)) from None

    def managed(request, event, username, action, confirm=None):
        """利用者の変更を1つ行う。止めたときは、理由を拒否として残す。"""
        by, reason = request_by(request), '許可されていない経路'
        try:
            require_local_admin(request)
            # §59共通判定: 認証・一覧は対象外、ユーザ書込だけ止める。
            # 復旧はローカルCLIと設定保存が残る。
            reason = '「操作の許可」で停止中'
            require_operation_switch(S.CONFIG, 'admin.user_manage')
            if confirm:
                raise HTTPException(400, confirm)
            return action(by)
        except (UserAuthError, OwnershipError) as e:
            target = store.audit.known(username)
            # 登録の無い名前はエラー文にも入るので、文ごと書かない。
            store.audit.refused(event, target, str(e) if target == username
                                else '入力の誤り、または対象なし', by)
            raise HTTPException(400, str(e)) from None
        except HTTPException as e:
            if e.status_code == 403:
                store.audit.refused(event, store.audit.known(username),
                                    reason, by)
            raise
        except sqlite3.Error as e:
            raise write_failed(e) from None

    @S.app.get('/api/auth/users')
    def users_list(request: Request):
        require_local_admin(request)
        return {'users': store.list_users(), 'roles': list(ROLES),
                'primary': store.primary_state(),
                'unowned': count_unowned(S.db),
                'can_invite': bool(local_config.public_url(S.CONFIG))}

    @S.app.post('/api/auth/users', status_code=201)
    def users_create(p: dict, request: Request):
        return managed(
            request, 'user_created', p.get('username'),
            lambda by: store.create_user(p.get('username'), p.get('password'),
                                         p.get('role') or 'chat', by=by),
            confirm=None if p.get('confirm') is True else
            'ユーザ登録には内容確認（confirm=true）が必要です')

    @S.app.patch('/api/auth/users/{username}')
    def users_update(username: str, p: dict, request: Request):
        return managed(
            request, 'user_updated', username,
            lambda by: store.update_user(
                username, role=p.get('role'), disabled=p.get('disabled'),
                password=p.get('password'), by=by,
                password_by='self' if principal(request).get('kind') == 'user'
                and principal(request).get('username') == username
                else 'other'),
            confirm=None if p.get('confirm') is True else
            'ユーザ変更には内容確認（confirm=true）が必要です')

    @S.app.delete('/api/auth/users/{username}')
    def users_delete(username: str, request: Request):
        return managed(request, 'user_deleted', username,
                       lambda by: store.delete_user(username, by))

    # 持ち主の無いチャットとプロジェクトを、選んだ人に引き継ぐ（§123）。
    @S.app.post('/api/auth/users/{username}/unowned')
    def users_take_unowned(username: str, p: dict, request: Request):
        return managed(
            request, 'owner_assigned', username,
            lambda by: assign_unowned(S.db, username, chats=True,
                                      projects=True, by=by),
            confirm=None if p.get('confirm') is True else
            '引き継ぎには内容確認（confirm=true）が必要です')

    # 外のAIの接続（§91）。本人が自分の分だけを見て、切れる。公開URLからも使う。
    def connected_person(request):
        who = principal(request)
        if who.get('kind') not in INDIVIDUAL_KINDS or not who.get('user_id'):
            raise HTTPException(403, 'ユーザー名とパスワードでログインした人'
                                     'だけが使えます')
        return who['user_id']

    @S.app.get('/api/auth/connections')
    def connections_list(request: Request):
        return {'connections': store.list_connections(
            connected_person(request))}

    @S.app.delete('/api/auth/connections/{connection_id}')
    def connections_revoke(connection_id: str, request: Request):
        user_id = connected_person(request)
        try:
            return store.revoke_connection(user_id, connection_id,
                                           request_by(request))
        except UserAuthError as e:
            raise HTTPException(404, str(e)) from None
        except sqlite3.Error as e:
            raise write_failed(e) from None

    @S.app.get('/api/auth/invitations')
    def invitations_list(request: Request):
        require_local_admin(request)
        return {'invitations': store.list_invitations()}

    @S.app.post('/api/auth/invitations', status_code=201)
    def invitations_create(p: dict, request: Request):
        base = local_config.public_url(S.CONFIG)

        def create(by):
            if not base:
                raise UserAuthError(
                    '公開URLが設定されていないため、招待リンクを作れません。'
                    '「＋ ユーザー登録」で追加してください')
            row, token = store.create_invitation(
                p.get('role'), by, principal(request).get('user_id'))
            # 値は # の後ろに置く。プロキシや中継のログに残さないため。
            return {**row, 'url': base.rstrip('/') + '/invite#' + token}
        return managed(request, 'invitation_created', None, create)

    @S.app.delete('/api/auth/invitations/{invitation_id}')
    def invitations_revoke(invitation_id: str, request: Request):
        return managed(request, 'invitation_revoked', None,
                       lambda by: store.revoke_invitation(invitation_id, by))
