# -*- coding: utf-8 -*-
"""外のAIを本人のログインでつないだ記録（マルチユーザー設計 §91、設計ID M-04）。

ChatGPT や Claude などが、だれの許可で動いているかを持つ。中継のトークンには
この記録の番号だけが入り、使うたびにここを引く。だから、画面で切ったとき、
パスワードを変えたとき、無効化したときに、その場で使えなくなる。
"""
import uuid
from contextlib import closing

from .auth_errors import UserAuthError

# 更新トークンの寿命と同じ。これより長く使っていない接続は、もう使えない。
IDLE_SECONDS = 30 * 24 * 3600
_TOUCH_SECONDS = 3600


def active_role(db, user_id):
    """有効な利用者の、今のロール。削除・無効化されていれば None。"""
    with closing(db()) as c:
        row = c.execute('SELECT role FROM auth_users WHERE user_id=?'
                        ' AND disabled=0', (user_id,)).fetchone()
    return row['role'] if row else None


class ConnectionMixin:
    """UserStore へ合成する。"""

    @staticmethod
    def _create_connection_table(c):
        c.execute('CREATE TABLE IF NOT EXISTS auth_connections('
                  ' id TEXT PRIMARY KEY, user_id TEXT NOT NULL,'
                  ' client TEXT NOT NULL, created REAL NOT NULL,'
                  ' last_used REAL NOT NULL)')

    def create_connection(self, username, client, by=None, detail=None):
        """本人が許可した接続を登録し、番号を返す。記録と同時に確定する。"""
        connection_id, now = uuid.uuid4().hex, self.clock()
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            user = c.execute('SELECT * FROM auth_users WHERE username=?'
                             ' AND disabled=0', (username,)).fetchone()
            if user is None or user['role'] not in self.connection_roles:
                raise UserAuthError(
                    'このアカウントには開発の権限が無いため、接続できません。'
                    '必要な場合は管理者に相談してください')
            c.execute('DELETE FROM auth_connections WHERE last_used<=?',
                      (now - IDLE_SECONDS,))
            c.execute('INSERT INTO auth_connections VALUES (?,?,?,?,?)',
                      (connection_id, user['user_id'], str(client)[:80],
                       now, now))
            self.audit.write(c, 'connector_approved', target=str(client)[:80],
                             detail=detail, by=by)
            c.commit()
        return connection_id

    def connection_user(self, connection_id):
        """接続の持ち主。切られた・無効化された・開発の権限が無いなら None。"""
        if not isinstance(connection_id, str):
            return None
        now = self.clock()
        with closing(self.db_factory()) as c:
            row = c.execute(
                'SELECT u.*, k.last_used FROM auth_connections k'
                ' JOIN auth_users u ON u.user_id=k.user_id'
                ' WHERE k.id=? AND u.disabled=0 AND k.last_used>?',
                (connection_id, now - IDLE_SECONDS)).fetchone()
            if row is None or row['role'] not in self.connection_roles:
                return None
            if now - row['last_used'] > _TOUCH_SECONDS:
                c.execute('UPDATE auth_connections SET last_used=?'
                          ' WHERE id=?', (now, connection_id))
                c.commit()
        return {'username': row['username'], 'user_id': row['user_id'],
                'role': row['role']}

    def list_connections(self, user_id):
        with closing(self.db_factory()) as c:
            return [dict(r) for r in c.execute(
                'SELECT id,client,created,last_used FROM auth_connections'
                ' WHERE user_id=? AND last_used>? ORDER BY created DESC',
                (user_id, self.clock() - IDLE_SECONDS))]

    def revoke_connection(self, user_id, connection_id, by=None):
        """本人の接続を切る。他人の番号は、無い番号と同じに扱う。"""
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT client FROM auth_connections'
                            ' WHERE id=? AND user_id=?',
                            (connection_id, user_id)).fetchone()
            if row is None:
                raise UserAuthError('この接続は、もう切れています')
            c.execute('DELETE FROM auth_connections WHERE id=?',
                      (connection_id,))
            self.audit.write(c, 'connector_revoked', target=row['client'],
                             by=by)
            c.commit()
        return {'id': connection_id, 'revoked': True}

    @staticmethod
    def _drop_connections(c, user_id):
        """パスワード変更・無効化・削除と同じトランザクションで切る。"""
        c.execute('DELETE FROM auth_connections WHERE user_id=?', (user_id,))
