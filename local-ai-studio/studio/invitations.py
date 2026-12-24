# -*- coding: utf-8 -*-
"""招待リンク（マルチユーザー設計 §90、設計ID M-01）。

管理者がロールを選んでリンクを作り、呼ばれた人が自分で名前とパスワードを
決める。管理者は、ほかの人のパスワードを知らずに済む。

- リンクは1回だけ使え、期限がある。DBにはハッシュだけを置く。
- ロールは作ったときに決まる。開いた人は変えられない。
- 作った管理者が管理者でなくなったら、使っていない招待も使えなくする。
"""
import hashlib
import secrets
import uuid
from contextlib import closing

from .auth_errors import UserAuthError

INVITE_TTL = 3 * 24 * 3600
MAX_OPEN = 20
INVALID = ('この招待は使えません。期限切れか、使用済みか、取り消されています。'
           '招待した人に、新しいリンクを頼んでください')


def _hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


class InvitationError(UserAuthError):
    """招待そのものが使えない。入力の誤りとは分けて、失敗回数に数える。"""


class InvitationMixin:
    """UserStore へ合成する。"""

    @staticmethod
    def _create_invitation_table(c):
        c.execute('CREATE TABLE IF NOT EXISTS auth_invitations('
                  ' id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,'
                  ' role TEXT NOT NULL, created REAL NOT NULL,'
                  ' expires REAL NOT NULL, created_by TEXT)')

    @staticmethod
    def _public_invitation(row):
        return {'id': row['id'], 'role': row['role'],
                'created': row['created'], 'expires': row['expires']}

    def create_invitation(self, role, by=None, created_by=None):
        """招待を作り、(公開情報, リンクに載せる値) を返す。値は二度と出さない。"""
        self._check_role(role)
        token, now = secrets.token_urlsafe(32), self.clock()
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('DELETE FROM auth_invitations WHERE expires<=?', (now,))
            if c.execute('SELECT count(*) FROM auth_invitations'
                         ).fetchone()[0] >= MAX_OPEN:
                raise UserAuthError(
                    f'使っていない招待が{MAX_OPEN}件あります。'
                    '不要な招待を取り消してから、作り直してください')
            row = {'id': uuid.uuid4().hex, 'role': role, 'created': now,
                   'expires': now + INVITE_TTL}
            c.execute('INSERT INTO auth_invitations VALUES (?,?,?,?,?,?)',
                      (row['id'], _hash(token), role, now, row['expires'],
                       created_by))
            self.audit.write(c, 'invitation_created', target=row['id'][:8],
                             detail=f'ロール: {role}', by=by)
            c.commit()
        return row, token

    def list_invitations(self):
        """まだ使える招待。使ったもの・取り消したものは監査ログに残る。"""
        with closing(self.db_factory()) as c:
            return [self._public_invitation(r) for r in c.execute(
                'SELECT * FROM auth_invitations WHERE expires>?'
                ' ORDER BY created DESC', (self.clock(),))]

    def revoke_invitation(self, invitation_id, by=None):
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('DELETE FROM auth_invitations WHERE id=?',
                             (invitation_id,)).rowcount:
                raise UserAuthError('この招待は、使用済みか取り消し済みです')
            self.audit.write(c, 'invitation_revoked',
                             target=invitation_id[:8], by=by)
            c.commit()
        return {'id': invitation_id, 'revoked': True}

    def _open_invitation(self, c, token):
        """使える招待の行。使えない理由は区別せず、同じ文で断る。"""
        row = c.execute(
            'SELECT * FROM auth_invitations WHERE token_hash=? AND expires>?',
            (_hash(token), self.clock())).fetchone() \
            if isinstance(token, str) and len(token) <= 100 else None
        if row is not None and row['created_by'] and not c.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND role='admin'"
                ' AND disabled=0', (row['created_by'],)).fetchone():
            row = None
        if row is None:
            raise InvitationError(INVALID)
        return row

    def check_invitation(self, token):
        with closing(self.db_factory()) as c:
            row = self._open_invitation(c, token)
        return {'role': row['role'], 'expires': row['expires']}

    def accept_invitation(self, token, username, password, by=None):
        """招待を使って登録する。登録・使用済み・記録を同時に確定する。"""
        self.check_invitation(token)  # 使えない招待で、重い計算をさせない
        self._check_username(username)
        password_hash = self._hash_password(password)
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            row = self._open_invitation(c, token)
            self._create_user_in_tx(c, username, password_hash, row['role'],
                                    {**(by or {}), 'actor': username},
                                    note=f'招待 {row["id"][:8]} を使用')
            c.execute('DELETE FROM auth_invitations WHERE id=?', (row['id'],))
            c.commit()
        return self.get_user(username)
