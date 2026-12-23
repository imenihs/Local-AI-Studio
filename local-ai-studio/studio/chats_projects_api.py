# -*- coding: utf-8 -*-
"""プロジェクト・参照リンク・全体ルールのAPI（R-02機能分割）。

チャット本体のCRUDと生成ラン監視は chats_api が持ち、ここは
プロジェクト管理、チャット間参照リンク、全体ルール設定の
ハンドラ登録だけを行う。所有者判定は S.get_chat / S.get_project
の関所を必ず通す。
"""
import uuid
from contextlib import closing

from fastapi import HTTPException, Request

from .capability_registry import require_operation_switch
from .ownership import decorate_owner, request_scope
from .schemas import ChatUpdate, Links, Project, Rules
from .settings_gate import require_settings_access
from .storage import normalize_chat_title


def _normalize_project_name(name):
    """プロジェクト名は前後空白を除いて保存し、空白のみを拒否する。

    空白だけの名前は一覧で見分けが付かず、切替・削除の対象を誤るため。
    """
    normalized = name.strip()
    if not normalized:
        raise HTTPException(
            400, 'プロジェクト名を入力してください（空白のみは使えません）')
    return normalized


def _ensure_project_name_available(c, owner_id, name, exclude_id=None):
    """同一所有者内の同名（大文字小文字を区別しない）を拒否する。

    同名が並ぶと選択・移動先で見分けが付かない。所有者が違えば同名可
    （一覧に所有者が表示される）。既存の同名をそのまま編集する場合は
    呼び出し側で名前不変としてここを通さない。呼出側が BEGIN IMMEDIATE
    で直列化している前提（同時作成でのすり抜け防止）。
    """
    for row in c.execute(
            'SELECT id,name FROM projects WHERE owner_id IS ?', (owner_id,)):
        if (row['id'] != exclude_id
                and row['name'].strip().casefold() == name.casefold()):
            raise HTTPException(
                409, f'同じ名前のプロジェクト「{name}」が既にあります')


def install(S):
    @S.app.get('/api/projects')
    def projects(request: Request):
        require_operation_switch(S.CONFIG, 'data.project_read')
        scope = request_scope(request)
        clause, args = scope.sql_filter('projects.owner_id')
        chat_clause, chat_args = scope.sql_filter('chats.owner_id')
        with closing(S.db()) as c:
            # chat_count は切替・削除確認で影響範囲を示すための総数。
            # 所有者範囲内のチャットだけ数え、他人の件数を漏らさない。
            # チャット検索語とは無関係（検索中でも総数のまま）。
            rows = c.execute(
                'SELECT projects.*, u.username AS owner_username,'
                ' (SELECT COUNT(*) FROM chats'
                '  WHERE chats.project_id=projects.id'
                f'  AND {chat_clause}) AS chat_count'
                ' FROM projects'
                ' LEFT JOIN auth_users u ON u.user_id=projects.owner_id'
                f' WHERE {clause} ORDER BY projects.name',
                (*chat_args, *args))
            return [decorate_owner(r, scope) for r in rows]

    @S.app.post('/api/projects')
    def add_project(p: Project, request: Request):
        require_operation_switch(S.CONFIG, 'data.project_write')
        scope = request_scope(request)
        name = _normalize_project_name(p.name)
        project_id = str(uuid.uuid4())
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            _ensure_project_name_available(c, scope.new_owner_id, name)
            c.execute('INSERT INTO projects(id,name,rules,owner_id)'
                      ' VALUES (?,?,?,?)',
                      (project_id, name, p.rules, scope.new_owner_id))
            c.commit()
        return {'id': project_id}

    @S.app.put('/api/projects/{id}')
    def edit_project(id: str, p: Project, request: Request):
        require_operation_switch(S.CONFIG, 'data.project_write')
        scope = request_scope(request)
        name = _normalize_project_name(p.name)
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            project = S.get_project(c, id, scope)
            # 既存の同名データでルールだけ直す編集を塞がないため、
            # 名前が変わるときだけ重複を検査する。
            if name.casefold() != project['name'].strip().casefold():
                _ensure_project_name_available(
                    c, project['owner_id'], name, exclude_id=id)
            c.execute('UPDATE projects SET name=?,rules=? WHERE id=?',
                      (name, p.rules, id))
            c.commit()
        return {'ok': True}

    @S.app.delete('/api/projects/{id}')
    def delete_project(id: str, request: Request):
        require_operation_switch(S.CONFIG, 'data.project_delete')
        scope = request_scope(request)
        with closing(S.db()) as c:
            project = S.get_project(c, id, scope)
            if not scope.unrestricted and c.execute(
                    'SELECT 1 FROM chats WHERE project_id=?'
                    ' AND owner_id IS NOT ? LIMIT 1',
                    (id, project['owner_id'])).fetchone():
                # 自分のプロジェクトに他人のチャットが入っている場合、
                # 削除の副作用（未分類化・リンク解除）を他人へ及ぼさない。
                # ローカル管理CLIで所有を整理してから削除する。
                raise HTTPException(
                    409, '他の所有者のチャットが含まれるため削除できません'
                         '（ローカル管理CLIで所有を整理してください）')
        if S.lock.locked():
            raise HTTPException(409, '推論中')
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            S.get_project(c, id, scope)
            if not scope.unrestricted and c.execute(
                    'SELECT 1 FROM chats WHERE project_id=?'
                    ' AND owner_id IS NOT ? LIMIT 1',
                    (id, project['owner_id'])).fetchone():
                raise HTTPException(
                    409, '他の所有者のチャットが含まれるため削除できません'
                         '（ローカル管理CLIで所有を整理してください）')
            c.execute(
                "UPDATE attachments SET scope='chat' WHERE chat_id IN"
                ' (SELECT id FROM chats WHERE project_id=?)', (id,))
            c.execute(
                'DELETE FROM links WHERE target IN'
                ' (SELECT id FROM chats WHERE project_id=?)'
                ' OR source IN (SELECT id FROM chats WHERE project_id=?)',
                (id, id))
            c.execute('UPDATE chats SET project_id=NULL WHERE project_id=?',
                      (id,))
            c.execute('DELETE FROM projects WHERE id=?', (id,))
            c.commit()
        return {'ok': True}

    # プロジェクト移動時は参照リンク・IDE 設定・添付共有を解除する
    # （旧プロジェクトの文脈漏れ防止）。
    @S.app.patch('/api/chats/{id}')
    def update_chat(id: str, p: ChatUpdate, request: Request):
        require_operation_switch(S.CONFIG, 'data.chat_write')
        scope = request_scope(request)
        with closing(S.db()) as c:
            old = S.get_chat(c, id, scope)
        if S.lock.locked():
            raise HTTPException(409, '推論中')
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            old = S.get_chat(c, id, scope)
            if p.project_id and p.project_id != old['project_id']:
                # 新しい割当先は自分のプロジェクトだけ。現在の所属を
                # そのまま維持する場合は、所属先が見えなくても
                # タイトル変更等を妨げない。
                S.get_project(c, p.project_id, scope)
            if old['project_id'] != p.project_id:
                c.execute('DELETE FROM ide_settings WHERE chat_id=?', (id,))
                c.execute('DELETE FROM links WHERE target=? OR source=?',
                          (id, id))
                c.execute(
                    "UPDATE attachments SET scope='chat' WHERE chat_id=?",
                    (id,))
            c.execute('UPDATE chats SET title=?,project_id=? WHERE id=?',
                      (normalize_chat_title(p.title, 200), p.project_id, id))
            c.commit()
        return {'ok': True}

    @S.app.get('/api/chats/{id}/links')
    def get_links(id: str, request: Request):
        require_operation_switch(S.CONFIG, 'data.chat_read')
        scope = request_scope(request)
        with closing(S.db()) as c:
            target = S.get_chat(c, id, scope)
            # 不整合が残ったリンク（所有者・プロジェクト不一致）は返さない。
            return [r['source'] for r in c.execute(
                'SELECT links.source FROM links'
                ' JOIN chats s ON s.id=links.source'
                ' WHERE links.target=? AND s.project_id=?'
                ' AND s.owner_id IS ?',
                (id, target['project_id'], target['owner_id']))]

    # 参照リンクは同一プロジェクト・同一所有者の別チャットのみ許可する
    # （他人の文脈混入防止）。他人のチャット ID は存在しない扱い（404）。
    @S.app.put('/api/chats/{id}/links')
    def put_links(id: str, p: Links, request: Request):
        require_operation_switch(S.CONFIG, 'data.chat_write')
        scope = request_scope(request)
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            target = S.get_chat(c, id, scope)
            for source in set(p.source_ids):
                row = S.get_chat(c, source, scope)
                if (source == id or not target['project_id']
                        or row['project_id'] != target['project_id']
                        or row['owner_id'] != target['owner_id']):
                    raise HTTPException(
                        400, '同一プロジェクト内の別チャットのみ参照可能')
            c.execute('DELETE FROM links WHERE target=?', (id,))
            c.executemany('INSERT INTO links VALUES (?,?)',
                          [(id, x) for x in set(p.source_ids)])
            c.commit()
        return {'ok': True}

    # 全体ルールは設定系カテゴリ（admin／共有資格のみ）で、チャット文脈へ
    # 共通で入る設計。ユーザごとのルールではない。
    @S.app.get('/api/settings/rules')
    def get_rules():
        with closing(S.db()) as c:
            r = c.execute("SELECT value FROM settings"
                          " WHERE key='global_rules'").fetchone()
            return {'rules': r['value'] if r else ''}

    @S.app.put('/api/settings/rules')
    def set_rules(p: Rules, request: Request):
        # 全員のチャットに入る設定なので、接続キーだけでは変えさせない（W-01）。
        require_settings_access(request, S.CONFIG, 'グローバルルールの変更')
        with closing(S.db()) as c:
            c.execute(
                "INSERT INTO settings VALUES ('global_rules',?)"
                ' ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (p.rules,))
            c.commit()
        return {'ok': True}

    S.projects = projects
    S.add_project = add_project
    S.edit_project = edit_project
    S.delete_project = delete_project
    S.update_chat = update_chat
    S.get_links = get_links
    S.put_links = put_links
    S.get_rules = get_rules
    S.set_rules = set_rules
