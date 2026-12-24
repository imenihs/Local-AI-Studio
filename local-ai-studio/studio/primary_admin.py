# -*- coding: utf-8 -*-
"""消せない管理者（マルチユーザー設計 §90、設計ID M-01・M-03）。

だれもログインできない、だれも呼べない、という状態を起こさないために、
1人の管理者を決めて守る。守るのは次の2つ。

- 削除・無効化・降格は、本人を含めてだれもできない。
- パスワードを変えられるのは本人だけ。ほかの管理者や共有キーにはさせない。

別の人への交代とパスワードの再設定は、設置PCのローカルCLIだけで行う。
Web UI と MCP からは行えない（§6.3 の決まりを保つ）。
"""
from contextlib import closing

from .auth_errors import UserAuthError

_KEY = 'primary_admin'
RECOVERY = '設置PCの reset-admin.bat'


class PrimaryAdminMixin:
    """UserStore へ合成する。接続の開き方と監査は UserStore のものを使う。"""

    @staticmethod
    def _create_primary_table(c):
        c.execute('CREATE TABLE IF NOT EXISTS auth_meta('
                  ' key TEXT PRIMARY KEY, value TEXT NOT NULL)')

    @staticmethod
    def _settle_primary(c):
        """未設定のときだけ、最初に登録した有効な管理者に決める。

        一度決めたら、ここでは変えない。指した人が消えていても、黙って
        別の人へ替えず、primary_state で異常として知らせる。
        """
        c.execute('INSERT OR IGNORE INTO auth_meta(key,value)'
                  " SELECT ?, user_id FROM auth_users WHERE role='admin'"
                  ' AND disabled=0 ORDER BY created, rowid LIMIT 1', (_KEY,))

    @staticmethod
    def _primary_id(c):
        row = c.execute('SELECT value FROM auth_meta WHERE key=?',
                        (_KEY,)).fetchone()
        return row['value'] if row else None

    def primary_state(self):
        """今の消せない管理者と、守れているか。画面と起動時の確認で使う。"""
        with closing(self.db_factory()) as c:
            user_id = self._primary_id(c)
            row = c.execute('SELECT * FROM auth_users WHERE user_id=?',
                            (user_id,)).fetchone() if user_id else None
            users = c.execute('SELECT count(*) FROM auth_users').fetchone()[0]
        name = row['username'] if row else None
        if not users:
            # 利用者を1人も登録していない間は、キーだけで使う通常の状態。
            return {'username': None, 'ok': True, 'reason': None}
        if user_id is None:
            reason = '有効な管理者が登録されていません'
        elif row is None:
            reason = '消せない管理者の登録が見つかりません'
        elif row['disabled'] or row['role'] != 'admin':
            reason = f'消せない管理者「{name}」が、有効な管理者ではありません'
        else:
            return {'username': name, 'ok': True, 'reason': None}
        return {'username': name, 'ok': False,
                'reason': f'{reason}。{RECOVERY} を開いて直してください'}

    def _guard_primary(self, c, row, *, action=None, password_by=None):
        """消せない管理者への変更を止める。row は変更する相手の行。"""
        if row['user_id'] != self._primary_id(c):
            return
        if action:
            raise UserAuthError(
                f'「{row["username"]}」は消せない管理者のため、{action}できません。'
                f'別の人に替えるときは、{RECOVERY} を開いてください')
        if password_by == 'other':
            raise UserAuthError(
                f'消せない管理者「{row["username"]}」のパスワードは、本人だけが'
                f'変更できます。忘れたときは、{RECOVERY} を開いてください')

    # --- 設置PCの上だけで行う操作。HTTP の入口からは呼ばない ---
    def set_primary(self, username, by=None):
        """消せない管理者を替える。替える先は、有効な管理者だけ。"""
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM auth_users WHERE username=?',
                            (username,)).fetchone()
            if row is None or row['role'] != 'admin' or row['disabled']:
                raise UserAuthError(
                    f'「{username}」は有効な管理者ではありません。'
                    '先に、管理者として登録してください')
            c.execute('INSERT INTO auth_meta(key,value) VALUES (?,?)'
                      ' ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                      (_KEY, row['user_id']))
            self.audit.write(c, 'primary_admin_changed', target=username,
                             by=by)
            c.commit()
        return self.primary_state()

    def recover_primary(self, password_hash, by=None):
        """パスワードを入れ替え、有効な管理者へ戻す。ログイン中の端末は切れる。"""
        with closing(self.db_factory()) as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM auth_users WHERE user_id=?',
                            (self._primary_id(c),)).fetchone()
            if row is None:
                raise UserAuthError(
                    '消せない管理者の登録が見つかりません。'
                    '先に、消せない管理者を決めてください')
            c.execute("UPDATE auth_users SET password_hash=?, role='admin',"
                      ' disabled=0, updated=? WHERE username=?',
                      (password_hash, self.clock(), row['username']))
            c.execute('DELETE FROM auth_sessions WHERE username=?',
                      (row['username'],))
            self._drop_connections(c, row['user_id'])
            self.audit.write(c, 'user_updated', target=row['username'],
                             detail='消せない管理者のパスワードの再設定', by=by)
            c.commit()
        return self.primary_state()
