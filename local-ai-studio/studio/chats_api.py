# -*- coding: utf-8 -*-
"""チャット・プロジェクト・参照リンク・全体ルールの API と、生成ランの監視口。

生成そのものは engine.run_engine が担い、ここは保存済みデータの CRUD と
バックグラウンド生成（chat_runs）への接続だけを行う。

所有者分離（studio/ownership.py）: 全ハンドラが request の principal から
Scope を作り、get_chat / get_project の関所を通す。個別ユーザは管理者も
本人のデータだけが見え、他人の ID は存在しない場合と同じ 404 になる。
共有保守資格（APIキー等）の従来互換は別工程で整理する。
"""
import json
import uuid
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from .chat_runs import ChatRuns
from .chat_transfer import (TransferError, build_export,
                            export_filename, parse_import,
                            render_markdown)
from .ownership import (decorate_owner, normalize_scope,
                        request_scope)
from .runtime import MODES, URL
from .schemas import Chat, ChatUpdate, Links, Project, Rules
from .storage import normalize_chat_title
from .version import APP_VERSION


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
    # チャット画面（static/index.html）を返す。認証は protect ミドルウェア側で、ここは素通し。
    @S.app.get('/')
    async def index(): return FileResponse(S.BASE/'static/index.html')
    # 画面の殻（CSS/JS）は index.html から分離した static/index-*.css|js を
    # assets/ 配下で配信する。相対参照のため中継経由のサブパスでも届く。
    # 元々 '/' に内包され無認証で公開されていた内容であり、公開範囲は
    # 分割前と変わらない（app.py protect / mcp_gateway PUBLIC_PAGES 参照）。
    # 任意ファイル配信にしないため、対象は列挙した名前だけに固定する。
    # ファイル名は引数ではなくクロージャで束縛する。既定値付き引数にすると
    # FastAPI がクエリパラメータとして解釈し、無認証の
    # /assets/index.css?asset=../api-key.txt で任意ファイルを読めてしまう。
    # あわせて解決後のパスが static 直下にあることを強制する
    # （シンボリックリンク経由の脱出も含めて塞ぐ）。
    def _make_serve(asset, media):
        static_dir = (S.BASE/'static').resolve()
        target = (static_dir/asset).resolve()
        if target.parent != static_dir:
            raise ValueError('asset escapes static directory: ' + asset)
        def _serve():
            return FileResponse(target, media_type=media)
        return _serve
    for _asset, _media in (
            ('index.css', 'text/css'),
            ('index-components.css', 'text/css'),
            ('index-accessibility.css', 'text/css'),
            ('index-highlight.css', 'text/css'),
            ('index-core.js', 'application/javascript'),
            ('index-history.js', 'application/javascript'),
            ('index-run.js', 'application/javascript'),
            ('index-ui.js', 'application/javascript'),
            ('index-render.js', 'application/javascript'),
            ('index-handlers.js', 'application/javascript')):
        S.app.get('/assets/'+_asset)(_make_serve(_asset, _media))
    # 入口の共通検証。存在しない／他人のチャットは区別せず 404 で落とし、
    # 存在の有無を漏らさない。scope 省略は HTTP を経由しない内部呼び出し
    # 専用で、HTTP ハンドラは必ず request_scope() を渡す。
    def get_chat(c, id, scope=None):
        scope = normalize_scope(scope)
        row = c.execute('SELECT * FROM chats WHERE id=?', (id,)).fetchone()
        if not row or not scope.can_access(row['owner_id']):
            raise HTTPException(404, 'Chat not found')
        return row

    def get_project(c, id, scope=None):
        scope = normalize_scope(scope)
        row = c.execute('SELECT * FROM projects WHERE id=?', (id,)).fetchone()
        if not row or not scope.can_access(row['owner_id']):
            raise HTTPException(404, 'Project not found')
        return row

    def validate_mode(mode):
        if mode not in MODES:
            raise HTTPException(400, 'Invalid mode')

    # 一覧・検索。q 指定時はタイトルとメッセージ本文を対象に、空白
    # （全角含む）区切りの複数語 AND で絞る。所有者条件は検索でも
    # 同じ SQL 条件を先に効かせ、他人の本文・snippet を出さない。
    # q なし／空白のみは従来どおり全件（上限なし・追加項目なし）。
    @S.app.get('/api/chats')
    def chats(request: Request, q: str | None = None):
        scope = request_scope(request)
        clause, args = scope.sql_filter('chats.owner_id')
        tokens = []
        if q is not None:
            if len(q) > 200:
                raise HTTPException(400, '検索語が長すぎます（200文字まで）')
            tokens = q.replace('\u3000', ' ').split()
            if len(tokens) > 8:
                raise HTTPException(400, '検索語は8語までです')
        base = ('SELECT chats.*, u.username AS owner_username FROM chats'
                ' LEFT JOIN auth_users u ON u.user_id=chats.owner_id'
                f' WHERE {clause}')
        with closing(S.db()) as c:
            if not tokens:
                rows = c.execute(base + ' ORDER BY chats.updated DESC', args)
                return [decorate_owner(r, scope) for r in rows]
            conds, params = [], list(args)
            for token in tokens:
                # instr は %/_ をワイルドカード扱いしない。値は全て束縛変数。
                conds.append(
                    "(instr(lower(coalesce(chats.title,'')),lower(?))>0"
                    ' OR EXISTS(SELECT 1 FROM messages m'
                    ' WHERE m.chat_id=chats.id'
                    ' AND instr(lower(m.content),lower(?))>0))')
                params += [token, token]
            rows = c.execute(
                base + ' AND ' + ' AND '.join(conds)
                + ' ORDER BY chats.updated DESC LIMIT 100', params).fetchall()
            result = []
            for row in rows:
                item = decorate_owner(row, scope)
                title = (item.get('title') or '').lower()
                title_hit = all(t.lower() in title for t in tokens)
                snippet = None
                # snippet は最初に一致した本文の前後だけ（空白圧縮・最大約90字）。
                for msg in c.execute(
                        'SELECT content FROM messages WHERE chat_id=?'
                        ' ORDER BY id', (item['id'],)):
                    content = msg['content'] or ''
                    lowered = content.lower()
                    hits = [lowered.find(t.lower()) for t in tokens]
                    hits = [h for h in hits if h >= 0]
                    if not hits:
                        continue
                    start = max(0, min(hits) - 40)
                    text = ' '.join(content[start:start + 90].split())
                    snippet = ('…' if start else '') + text + (
                        '…' if start + 90 < len(content) else '')
                    break
                item['matched_in'] = ('both' if title_hit and snippet else
                                      'title' if title_hit else 'message')
                item['match_snippet'] = snippet
                result.append(item)
            return result

    @S.app.get('/api/chats/development-targets')
    def development_targets(request: Request):
        agent = getattr(getattr(S, 'dev_jobs', None), 'chat_agent', None)
        if agent is None:
            return {'can_develop': False, 'local': [], 'ssh': []}
        return agent.connection_options(request_scope(request))

    @S.app.post('/api/chats')
    def create(request: Request, p: dict = None):
        scope = request_scope(request)
        chat_id = str(uuid.uuid4())
        with closing(S.db()) as c:
            # 確認と挿入の間にプロジェクトが引き継がれないよう直列化する。
            c.execute('BEGIN IMMEDIATE')
            project = (p or {}).get('project_id')
            if project:
                # 他人のプロジェクトへの割当は存在しない扱い（404）。
                S.get_project(c, project, scope)
            c.execute(
                'INSERT INTO chats(id,title,project_id,owner_id)'
                ' VALUES (?,?,?,?)',
                (chat_id, '新規チャット', project, scope.new_owner_id))
            c.commit()
        return {'id': chat_id}

    # チャット単体の書き出し（担当AR）。所有確認は他ハンドラと同じ関所を
    # 通し、他人のチャットは存在しない扱い（404）。添付は名前と種別だけ
    # 記録し実体は含めない（形式の定義は studio/chat_transfer.py）。
    @S.app.get('/api/chats/{id}/export')
    def export_chat(id: str, request: Request, format: str = 'json'):
        if format not in ('json', 'markdown'):
            raise HTTPException(
                400, 'format は json か markdown を指定してください')
        scope = request_scope(request)
        with closing(S.db()) as c:
            chat = S.get_chat(c, id, scope)
            project_name = None
            if chat['project_id']:
                # 所属プロジェクト名も所有者が一致する場合だけ出す
                # （他人のプロジェクト名を漏らさない）。
                row = c.execute(
                    'SELECT name FROM projects WHERE id=?'
                    ' AND owner_id IS ?',
                    (chat['project_id'], chat['owner_id'])).fetchone()
                project_name = row['name'] if row else None
            messages = []
            for r in c.execute(
                    'SELECT id,role,content FROM messages'
                    ' WHERE chat_id=? ORDER BY id', (id,)):
                item = dict(r)
                item['attachments'] = [dict(x) for x in c.execute(
                    'SELECT name,kind FROM message_files'
                    ' WHERE message_id=?', (r['id'],))]
                messages.append(item)
        payload = build_export(
            chat['title'], project_name, messages,
            datetime.now(timezone.utc).astimezone().isoformat(),
            APP_VERSION)
        if format == 'markdown':
            body = render_markdown(payload)
            media = 'text/markdown; charset=utf-8'
        else:
            body = json.dumps(payload, ensure_ascii=False, indent=2)
            media = 'application/json; charset=utf-8'
        filename = export_filename(chat['title'], format)
        return Response(body, media_type=media, headers={
            'Content-Disposition':
                "attachment; filename=\"chat."
                + ('md' if format == 'markdown' else 'json')
                + "\"; filename*=UTF-8''" + quote(filename)})

    # チャット単体の読み込み（担当AR）。検証は chat_transfer.parse_import
    # が一括で行い、書込みは単一トランザクションのため部分取り込みは
    # 起きない。所有者は実行者になり、プロジェクト割当は所有確認できる
    # 場合だけ（他人の ID は 404）。本文上限は body_limit の既定 4MiB。
    @S.app.post('/api/chats/import')
    def import_chat(request: Request, p: dict = None):
        scope = request_scope(request)
        try:
            parsed = parse_import(p)
        except TransferError as e:
            raise HTTPException(400, str(e))
        chat_id = str(uuid.uuid4())
        title = normalize_chat_title(parsed['title'], 200)
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            if parsed['project_id']:
                S.get_project(c, parsed['project_id'], scope)
            c.execute(
                'INSERT INTO chats(id,title,project_id,owner_id)'
                ' VALUES (?,?,?,?)',
                (chat_id, title, parsed['project_id'],
                 scope.new_owner_id))
            c.executemany(
                'INSERT INTO messages(chat_id,role,content)'
                ' VALUES (?,?,?)',
                [(chat_id, m['role'], m['content'])
                 for m in parsed['messages']])
            c.commit()
        return {'id': chat_id, 'title': title,
                'messages': len(parsed['messages']),
                'warnings': parsed['warnings']}

    @S.app.get('/api/chats/{id}')
    def history(id: str, request: Request):
        scope = request_scope(request)
        with closing(S.db()) as c:
            S.get_chat(c, id, scope)
            result = []
            for r in c.execute(
                    'SELECT id,role,content FROM messages'
                    ' WHERE chat_id=? ORDER BY id', (id,)):
                item = dict(r)
                item['attachments'] = [dict(x) for x in c.execute(
                    'SELECT attachment_id AS id,name,kind FROM message_files'
                    ' WHERE message_id=?', (r['id'],))]
                result.append(item)
            return result

    # 履歴は 20 件ずつページングして返す（全件返却による肥大化防止）。
    # before/after 同時指定は方向が定まらないため 400。
    @S.app.get('/api/chats/{id}/messages')
    def history_page(id: str, request: Request,
                     before: int | None = None, after: int | None = None):
        scope = request_scope(request)
        if before is not None and after is not None:
            raise HTTPException(400, '履歴の取得方向を一つ指定してください')
        base = ' FROM messages WHERE chat_id=?'
        clause, order, args = '', 'DESC', (id,)
        if before is not None:
            clause, args = ' AND id<?', (id, before)
        if after is not None:
            clause, order, args = ' AND id>?', 'ASC', (id, after)
        with closing(S.db()) as c:
            c.execute('BEGIN')
            S.get_chat(c, id, scope)
            rows = c.execute(
                'SELECT id,role,content' + base + clause
                + ' ORDER BY id ' + order + ' LIMIT 20', args).fetchall()
            items = [dict(row) for row in
                     (reversed(rows) if order == 'DESC' else rows)]
            older = newer = None
            if items:
                first, last = items[0]['id'], items[-1]['id']
                if c.execute('SELECT 1' + base + ' AND id<? LIMIT 1',
                             (id, first)).fetchone():
                    older = first
                if c.execute('SELECT 1' + base + ' AND id>? LIMIT 1',
                             (id, last)).fetchone():
                    newer = last
            for item in items:
                item['attachments'] = [dict(x) for x in c.execute(
                    'SELECT attachment_id AS id,name,kind FROM message_files'
                    ' WHERE message_id=?', (item['id'],))]
        for item in items:
            if item['role'] == 'assistant':
                item['html'] = S.render_markdown(
                    {'text': item['content']})['html']
        return {'messages': items, 'older': older, 'newer': newer}

    # チャット削除。所有確認を推論中チェックより先に行う（他人のチャット
    # に対して 409 を返すと存在や生成中であることが漏れるため）。推論中は
    # 生成結果の保存先が消えるため 409 で拒否し、関連レコードも一括削除
    # して孤児を残さない。
    @S.app.delete('/api/chats/{id}')
    async def delete(id: str, request: Request):
        scope = request_scope(request)
        with closing(S.db()) as c:
            S.get_chat(c, id, scope)
        if S.lock.locked():
            raise HTTPException(409, '推論中')
        with closing(S.db()) as c:
            # 削除直前にも所有を再確認する（確認と削除の間に引き継がれた
            # 場合に他人のデータを消さない）。
            c.execute('BEGIN IMMEDIATE')
            S.get_chat(c, id, scope)
            for sql in (
                    'DELETE FROM ide_records WHERE chat_id=?',
                    'DELETE FROM ide_settings WHERE chat_id=?',
                    'DELETE FROM message_files WHERE message_id IN'
                    ' (SELECT id FROM messages WHERE chat_id=?)',
                    'DELETE FROM attachments WHERE chat_id=?',
                    'DELETE FROM summaries WHERE chat_id=?',
                    'DELETE FROM messages WHERE chat_id=?',
                    'DELETE FROM chats WHERE id=?'):
                c.execute(sql, (id,))
            c.execute('DELETE FROM links WHERE target=? OR source=?',
                      (id, id))
            c.commit()
        return {'ok': True}

    # Ollama の全サーバが応答して初めて online。失敗しても例外にせず
    # offline として返す（UI 表示用）。
    @S.app.get('/api/status')
    async def status():
        try:
            async with httpx.AsyncClient(timeout=4) as h:
                r = await h.get(URL + '/api/tags')
                r.raise_for_status()
                names = [m['name'] for m in r.json()['models']]
                for url in S.SERVERS.urls()[1:]:
                    (await h.get(url + '/api/version')).raise_for_status()
            return {'online': True, 'models': S.MODELS,
                    'installed': names, 'version':APP_VERSION}
        except Exception:
            return {'online': False, 'models': S.MODELS, 'installed': [],
                    'version':APP_VERSION}

    # 同一チャットの二重生成を 409 で防ぐ。生成はバックグラウンド実行の
    # ため、ページを離れても継続して保存される。ランは所有チャットと
    # 開始者に束縛し、他ユーザは購読・キャンセルできない。
    @S.app.post('/api/chat')
    async def chat(p: Chat, request: Request):
        scope = request_scope(request)
        S.validate_mode(p.mode)
        with closing(S.db()) as c:
            row = S.get_chat(c, p.chat_id, scope)
            S.selected(c, p, scope)
        if p.development_connection is not None:
            connection = p.development_connection.model_dump()
            if connection != {'method': 'none', 'target': None}:
                if p.mode == 'cloud':
                    raise HTTPException(400, 'クラウドモードでは開発接続を利用できません')
                agent = getattr(getattr(S, 'dev_jobs', None), 'chat_agent', None)
                if agent is None:
                    raise HTTPException(403, '開発接続を利用できません')
                try:
                    agent.validate_connection(scope, connection)
                except ValueError as exc:
                    raise HTTPException(403, str(exc)) from None
        if S.CHAT_RUNS.active_for(p.chat_id):
            raise HTTPException(
                409, 'このチャットはまだ回答を生成中です。'
                     '完了を待つか停止してください。')
        run = S.CHAT_RUNS.start(
            p.chat_id, p.text, S.run_engine(p, web_progress=True, scope=scope),
            owner_id=row['owner_id'], starter_id=scope.owner_id)
        return StreamingResponse(
            S.CHAT_RUNS.follow(run), media_type='application/x-ndjson',
            headers={'X-Accel-Buffering': 'no'})

    S.CHAT_RUNS = ChatRuns()

    @S.app.get('/api/chats/{id}/run')
    def chat_run(id: str, request: Request):
        scope = request_scope(request)
        with closing(S.db()) as c:
            S.get_chat(c, id, scope)
        run = S.CHAT_RUNS.active_for(id)
        # 引き継ぎ直後などで自分のランでない場合は、生成中であることも
        # 含め見せない。
        if run is not None and not scope.can_access_run(run):
            run = None
        return {'run': run.info() if run else None}

    @S.app.get('/api/chat/runs/{run_id}/events')
    def chat_run_events(run_id: str, request: Request):
        scope = request_scope(request)
        run = S.CHAT_RUNS.get(run_id)
        if not run or not scope.can_access_run(run):
            raise HTTPException(
                404, 'この回答の生成記録はありません（完了から時間が'
                     '経ったか、Studio が再起動しました）')
        return StreamingResponse(
            S.CHAT_RUNS.follow(run), media_type='application/x-ndjson',
            headers={'X-Accel-Buffering': 'no'})

    @S.app.delete('/api/chat/runs/{run_id}')
    def chat_run_cancel(run_id: str, request: Request):
        scope = request_scope(request)
        run = S.CHAT_RUNS.get(run_id)
        if not run or not scope.can_access_run(run):
            raise HTTPException(404, 'Run not found')
        return {'cancelled': S.CHAT_RUNS.cancel(run_id)}

    @S.app.get('/api/projects')
    def projects(request: Request):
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
    def set_rules(p: Rules):
        with closing(S.db()) as c:
            c.execute(
                "INSERT INTO settings VALUES ('global_rules',?)"
                ' ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (p.rules,))
            c.commit()
        return {'ok': True}

    S.index = index
    S.chats = chats
    S.create = create
    S.history = history
    S.export_chat = export_chat
    S.import_chat = import_chat
    S.history_page = history_page
    S.delete = delete
    S.status = status
    S.chat = chat
    S.chat_run = chat_run
    S.chat_run_events = chat_run_events
    S.chat_run_cancel = chat_run_cancel
    S.validate_mode = validate_mode
    S.get_chat = get_chat
    S.get_project = get_project
    S.projects = projects
    S.add_project = add_project
    S.edit_project = edit_project
    S.delete_project = delete_project
    S.update_chat = update_chat
    S.get_links = get_links
    S.put_links = put_links
    S.get_rules = get_rules
    S.set_rules = set_rules
