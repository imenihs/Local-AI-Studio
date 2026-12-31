# -*- coding: utf-8 -*-
"""チャット／プロジェクト／タスクのデータ所有者分離。

所有者は username 文字列ではなく、ユーザ作成時に発行する不変の user_id
（auth_users.user_id、UUID）で記録する。ユーザを削除して同名で再作成しても
user_id は変わるため、旧データへはアクセスできない。

主体（principal）から作る Scope の種類:
  user   … 個別ユーザ（管理者を含む）。本人の所有データだけ見える。
           管理操作の許可は user_auth の機能権限で判定する。
  shared … APIキー／MCPキー／中継キーセッション／IDE接続キー経由などの
           共有資格。従来どおり admin 相当で全データを見られ、新規作成分は
           所有者なし（NULL）になる。ユーザを特定できない資格に特定ユーザの
           所有を付けないためで、所有者なしデータは共有保守資格だけが
           見られる（個別ユーザには見せない安全側）。共有資格の分離は別工程。
  denied … 公開ページ・エージェント面など、データへ触れてはいけない主体。
  internal … HTTP を経由しない内部呼び出し用。HTTP ハンドラは必ず
           request_scope() の結果を渡すこと（渡し忘れは内部扱いになるため、
           入口の洗い出しとテストで担保する）。

既存データ（移行前からあるチャット／プロジェクト）は所有者なしのまま残し、
勝手に誰かへ割り当てない。引き継ぎはローカル管理 CLI の明示操作だけ:
  python -m studio.user_auth assign-owner <username> --chat <id> --project <id>
  python -m studio.user_auth assign-unowned <username> --chats --projects
"""
from contextlib import closing
from dataclasses import dataclass


@dataclass(frozen=True)
class Scope:
    """1リクエスト分のデータアクセス範囲。"""

    kind: str  # user / shared / denied / internal
    owner_id: str | None = None
    username: str | None = None
    role: str | None = None
    # 持ち主の無い記録にも触れてよいか。開発の記録を読む管理者だけに付ける
    # （§123）。チャットとプロジェクトの範囲（request_scope）には付けない。
    unowned: bool = False

    @property
    def unrestricted(self):
        # 共有資格・内部呼び出しだけが所有者なし含め全件に触れる。
        return self.kind in ('shared', 'internal')

    def can_access(self, owner_id):
        """その所有者のデータに触れてよいか。所有者なしは個別ユーザ不可。"""
        if self.unrestricted:
            return True
        if self.kind != 'user' or self.owner_id is None:
            return False
        return self.unowned if owner_id is None else owner_id == self.owner_id

    def can_access_run(self, run):
        """生成ラン購読／キャンセル可否。開始者か所有チャットの所有者だけ。

        共有資格が他人のチャットで開始したランは、そのチャットの
        所有者も購読できる（自分のチャットへの回答だから）。逆に所有者なし
        チャットのランは個別ユーザには見せない。
        """
        if self.unrestricted:
            return True
        if self.kind != 'user' or self.owner_id is None:
            return False
        return self.owner_id in (getattr(run, 'owner_id', None),
                                 getattr(run, 'starter_id', None))

    @property
    def new_owner_id(self):
        """新規作成データの所有者。共有資格・内部は所有者なし（NULL）。"""
        return self.owner_id if self.kind == 'user' else None

    def sql_filter(self, column):
        """一覧取得用の WHERE 断片と引数。個別ユーザは自分の行だけに絞る。

        owner_id が NULL の行は `= ?` に一致しないため、所有者なしデータは
        自動的に個別ユーザの一覧から外れる。
        """
        if self.unrestricted:
            return '1=1', ()
        if self.kind == 'user' and self.owner_id is not None:
            return f'{column}=?', (self.owner_id,)
        return '1=0', ()


INTERNAL = Scope('internal')
DENIED = Scope('denied')
SHARED = Scope('shared')


def scope_from_principal(principal):
    """app.py protect が設定した principal を Scope へ変換する。

    ユーザ主体なのに user_id が無い場合は安全側（denied）に倒す。
    username だけでは同名再作成と区別できないため、所有判定には使わない。
    """
    if not isinstance(principal, dict):
        return DENIED
    kind = principal.get('kind')
    if kind in ('user', 'gateway_user'):
        user_id = principal.get('user_id')
        if not isinstance(user_id, str) or not user_id:
            return DENIED
        return Scope('user', owner_id=user_id, username=principal.get('username'),
                     role=principal.get('role'))
    if kind in ('api_key', 'mcp_key', 'gateway_key'):
        return SHARED
    return DENIED


def request_scope(request):
    """HTTP ハンドラ用。request が無い内部呼び出しは INTERNAL 扱い。"""
    if request is None:
        return INTERNAL
    return scope_from_principal(getattr(request.state, 'principal', None))


def normalize_scope(scope):
    """scope 引数の既定値（None）を内部呼び出しとして解釈する。"""
    return INTERNAL if scope is None else scope


def decorate_owner(row, scope):
    """一覧行へ owner_is_self を付ける（UI の所有者表示用）。"""
    item = dict(row)
    item['owner_is_self'] = bool(
        scope.owner_id is not None
        and item.get('owner_id') == scope.owner_id)
    return item


class OwnershipError(ValueError):
    """所有者割り当ての明示エラー（CLI にそのまま表示する）。"""


def _cleanup_links_and_attachments(c):
    """所有者・プロジェクトの不整合が残った参照リンク／共有添付を解除する。

    参照リンクは「同一プロジェクト・同一所有者の別チャット」だけが有効。
    プロジェクト共有添付も、所属プロジェクトと所有者が一致するチャットの
    ものだけが共有範囲に入る（available 側でも毎回検証する二重の関所）。
    """
    c.execute(
        'DELETE FROM links WHERE EXISTS ('
        ' SELECT 1 FROM chats t JOIN chats s ON s.id=links.source'
        ' WHERE t.id=links.target AND (t.project_id IS NULL'
        '  OR t.project_id IS NOT s.project_id'
        '  OR t.owner_id IS NOT s.owner_id))')
    # attachments テーブルは attachments_api が作るため、無い DB では飛ばす。
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                 " AND name='attachments'").fetchone():
        c.execute(
            "UPDATE attachments SET scope='chat' WHERE scope='project'"
            ' AND chat_id IN (SELECT ch.id FROM chats ch'
            '  LEFT JOIN projects p ON p.id=ch.project_id'
            '  WHERE ch.project_id IS NULL OR p.id IS NULL'
            '   OR p.owner_id IS NOT ch.owner_id)')


def _assign(c, user_id, chat_ids, project_ids, *, move_all_project_chats):
    """所有者割り当ての実体。呼び出し側がトランザクションを持つ。"""
    moved_chats = set()
    nulled = []
    for project_id in project_ids:
        if not c.execute('SELECT 1 FROM projects WHERE id=?',
                         (project_id,)).fetchone():
            raise OwnershipError(f'プロジェクト {project_id} は存在しません')
    for chat_id in chat_ids:
        if not c.execute('SELECT 1 FROM chats WHERE id=?',
                         (chat_id,)).fetchone():
            raise OwnershipError(f'チャット {chat_id} は存在しません')
    for project_id in project_ids:
        c.execute('UPDATE projects SET owner_id=? WHERE id=?',
                  (user_id, project_id))
        # プロジェクトを引き継ぐときは、中のチャットも一緒に引き継ぐのが
        # 既定。ただし所有者なし一括割り当てでは、他人の所有チャットまで
        # 奪わないよう所有者なしのチャットだけを移し、他人のチャットは
        # プロジェクト所属だけ外す（データ自体は消さない）。
        rows = c.execute('SELECT id,owner_id FROM chats WHERE project_id=?',
                         (project_id,)).fetchall()
        for row in rows:
            if move_all_project_chats or row['owner_id'] is None:
                c.execute('UPDATE chats SET owner_id=? WHERE id=?',
                          (user_id, row['id']))
                moved_chats.add(row['id'])
            else:
                c.execute('UPDATE chats SET project_id=NULL WHERE id=?',
                          (row['id'],))
                nulled.append(row['id'])
    for chat_id in chat_ids:
        c.execute('UPDATE chats SET owner_id=? WHERE id=?', (user_id, chat_id))
        moved_chats.add(chat_id)
        # 引き継ぎ先と所有者が違うプロジェクトに残すと、プロジェクト
        # ルールや共有添付の文脈が混ざるため所属を外す。
        row = c.execute(
            'SELECT ch.project_id,p.owner_id AS project_owner FROM chats ch'
            ' LEFT JOIN projects p ON p.id=ch.project_id WHERE ch.id=?',
            (chat_id,)).fetchone()
        if row['project_id'] is not None and row['project_owner'] != user_id:
            c.execute('UPDATE chats SET project_id=NULL WHERE id=?',
                      (chat_id,))
            nulled.append(chat_id)
    if nulled and c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='ide_settings'").fetchone():
        # プロジェクト移動時（update_chat）と同様、IDE 記録設定は解除する。
        c.executemany('DELETE FROM ide_settings WHERE chat_id=?',
                      [(chat_id,) for chat_id in nulled])
    _cleanup_links_and_attachments(c)
    return {'chats': len(moved_chats), 'projects': len(project_ids),
            'detached_chats': len(set(nulled))}


def _user_id_for(c, username):
    row = c.execute('SELECT user_id FROM auth_users WHERE username=?',
                    (username,)).fetchone()
    if row is None or not row['user_id']:
        raise OwnershipError(f'ユーザ {username} は存在しません')
    return row['user_id']


def _audit_assign(db_factory, c, username, result, by):
    """引き継ぎを、同じtxで記録する（§83）。件数だけで、題名は書かない。"""
    from .access_audit import AccessAudit
    AccessAudit(db_factory).write(
        c, 'owner_assigned', target=username, by=by,
        detail='チャット%d件、プロジェクト%d件' % (
            result['chats'], result['projects']))


def assign_owner(db_factory, username, chat_ids=(), project_ids=(), by=None):
    """指定チャット／プロジェクトをユーザへ引き継ぐ（明示的な管理操作）。

    プロジェクト指定時は中のチャットも一緒に移る。全件を1トランザクション
    で行い、存在しない ID が混ざれば何も変えずにエラーにする。
    """
    chat_ids = list(dict.fromkeys(chat_ids or ()))
    project_ids = list(dict.fromkeys(project_ids or ()))
    if not chat_ids and not project_ids:
        raise OwnershipError('--chat か --project を指定してください')
    # 所有者列が無い旧 DB でも引き継げるよう冪等な移行を先に通す。
    from .storage import initialize_chat_db
    initialize_chat_db(db_factory)
    with closing(db_factory()) as c:
        c.execute('BEGIN IMMEDIATE')
        try:
            result = _assign(c, _user_id_for(c, username), chat_ids,
                             project_ids, move_all_project_chats=True)
            _audit_assign(db_factory, c, username, result, by)
        except BaseException:
            c.rollback()
            raise
        c.commit()
    return {'username': username, **result}


def count_unowned(db_factory):
    """持ち主の無いチャットとプロジェクトの件数。題名は返さない（M-02）。"""
    with closing(db_factory()) as c:
        return {name: c.execute('SELECT count(*) FROM ' + name
                                + ' WHERE owner_id IS NULL').fetchone()[0]
                for name in ('chats', 'projects')}


def assign_unowned(db_factory, username, *, chats=False, projects=False,
                   by=None):
    """所有者なしデータだけをユーザへ割り当てる（移行用の一括操作）。

    既に所有者がいるデータには触れない。--chats / --projects の明示指定が
    必須で、対象が無ければ 0 件として正常終了する（冪等）。
    """
    if not chats and not projects:
        raise OwnershipError('--chats か --projects を指定してください')
    from .storage import initialize_chat_db
    initialize_chat_db(db_factory)
    with closing(db_factory()) as c:
        c.execute('BEGIN IMMEDIATE')
        try:
            user_id = _user_id_for(c, username)
            chat_ids = [r['id'] for r in c.execute(
                'SELECT id FROM chats WHERE owner_id IS NULL')] if chats else []
            project_ids = [r['id'] for r in c.execute(
                'SELECT id FROM projects WHERE owner_id IS NULL')] \
                if projects else []
            result = _assign(c, user_id, chat_ids, project_ids,
                             move_all_project_chats=False)
            _audit_assign(db_factory, c, username, result, by)
        except BaseException:
            c.rollback()
            raise
        c.commit()
    return {'username': username, **result}
