# -*- coding: utf-8 -*-
"""チャット・プロジェクト・参照リンク・全体ルールの API と、生成ランの監視口。

生成そのものは engine.run_engine が担い、ここは保存済みデータの CRUD と
バックグラウンド生成（chat_runs）への接続だけを行う。

所有者分離（studio/ownership.py）: 全ハンドラが request の principal から
Scope を作り、get_chat / get_project の関所を通す。個別ユーザは管理者も
本人のデータだけが見え、他人の ID は存在しない場合と同じ 404 になる。
共有保守資格（APIキー等）の従来互換は別工程で整理する。
"""
import asyncio
import json
import uuid
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from . import chat_steer, chat_versions
from .capability_registry import require_operation_switch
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


from .chats_projects_api import (  # noqa: F401 互換再輸出
    _ensure_project_name_available, _normalize_project_name)
from .chats_projects_api import install as install_projects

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
            ('index-invite.js', 'application/javascript'),
            ('index-connections.js', 'application/javascript'),
            ('index-local-rules.js', 'application/javascript'),
            ('index-plan.js', 'application/javascript'),
            ('index-sidebar.js', 'application/javascript'),
            ('index-header.js', 'application/javascript'),
            ('index-compose.js', 'application/javascript'),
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
        require_operation_switch(S.CONFIG, 'data.chat_read')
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

    # 入力欄の↑で出す、本人が前に送った文（§119）。今のチャットの分が先で、
    # その後ろにほかのチャットの分が続く。どちらも新しい順。
    @S.app.get('/api/chats/inputs')
    def past_inputs(request: Request, chat: str = '', offset: int = 0):
        require_operation_switch(S.CONFIG, 'data.chat_read')
        clause, args = request_scope(request).sql_filter('chats.owner_id')
        with closing(S.db()) as c:
            rows = c.execute(
                'SELECT m.content FROM messages m JOIN chats'
                f" ON chats.id=m.chat_id WHERE m.role='user' AND {clause}"
                ' ORDER BY m.chat_id=? DESC, m.id DESC LIMIT 31 OFFSET ?',
                (*args, chat, max(0, offset))).fetchall()
        return {'inputs': [r[0] for r in rows[:30]], 'more': len(rows) > 30}

    @S.app.get('/api/chats/development-targets')
    def development_targets(request: Request):
        require_operation_switch(S.CONFIG, 'task.read')
        agent = getattr(getattr(S, 'dev_jobs', None), 'chat_agent', None)
        if agent is None:
            return {'can_develop': False, 'local': [], 'ssh': [], 'agent': []}
        scope = request_scope(request)
        return {**agent.connection_options(scope),
                'agent': agent.agent_options(scope)}

    @S.app.post('/api/chats')
    def create(request: Request, p: dict = None):
        require_operation_switch(S.CONFIG, 'data.chat_write')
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
        require_operation_switch(S.CONFIG, 'data.export')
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
        require_operation_switch(S.CONFIG, 'data.chat_import')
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
        require_operation_switch(S.CONFIG, 'data.chat_read')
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
        require_operation_switch(S.CONFIG, 'data.chat_read')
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
            chat_versions.choices(
                c, id, [item for item in items if item['role'] == 'user'])
            notes = S.local_rules.notes(
                c, scope.owner_id, [item['id'] for item in items])
            for item in items:
                if item['id'] in notes:
                    item['notes'] = notes[item['id']]
                item['attachments'] = [dict(x) for x in c.execute(
                    'SELECT attachment_id AS id,name,kind FROM message_files'
                    ' WHERE message_id=?', (item['id'],))]
        for item in items:
            if item['role'] == 'assistant':
                item['html'] = S.render_markdown(
                    {'text': item['content']})['html']
        return {'messages': items, 'older': older, 'newer': newer}

    # 直す前のやり取りと、今のやり取りを入れ替える（§119）。推論中は、
    # 作っている要約や回答が古い方の続きになるため 409 で断る。
    @S.app.post('/api/chats/{id}/versions/{version}')
    async def choose_version(id: str, version: str, request: Request):
        require_operation_switch(S.CONFIG, 'data.chat_write')
        scope = request_scope(request)
        with closing(S.db()) as c:
            c.execute('BEGIN IMMEDIATE')
            S.get_chat(c, id, scope)
            if S.lock.locked() or S.CHAT_RUNS.active_for(id):
                raise HTTPException(409, '回答の生成中は切り替えられません')
            try:
                after = chat_versions.choose(c, id, version)
            except chat_versions.VersionError as e:
                raise HTTPException(404, str(e)) from None
            c.commit()
        return {'after': after}

    # チャット削除。所有確認を推論中チェックより先に行う（他人のチャット
    # に対して 409 を返すと存在や生成中であることが漏れるため）。推論中は
    # 生成結果の保存先が消えるため 409 で拒否し、関連レコードも一括削除
    # して孤児を残さない。
    @S.app.delete('/api/chats/{id}')
    async def delete(id: str, request: Request):
        require_operation_switch(S.CONFIG, 'data.chat_delete')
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
            chat_versions.delete(c, id)
            for sql in (
                    'DELETE FROM ide_records WHERE chat_id=?',
                    'DELETE FROM ide_settings WHERE chat_id=?',
                    'DELETE FROM message_notes WHERE message_id IN'
                    ' (SELECT id FROM messages WHERE chat_id=?)',
                    'DELETE FROM message_files WHERE message_id IN'
                    ' (SELECT id FROM messages WHERE chat_id=?)',
                    'DELETE FROM attachments WHERE chat_id=?',
                    'DELETE FROM summaries WHERE chat_id=?',
                    'DELETE FROM chat_plans WHERE chat_id=?',
                    # 作業の入れ物だけを消す。ジョブと委任の記録は残る。
                    'DELETE FROM work_items WHERE work_id IN'
                    ' (SELECT id FROM works WHERE chat_id=?)',
                    'DELETE FROM works WHERE chat_id=?',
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
        # §59共通判定: Web UIチャット生成はmodel.inferのスイッチで止まる。
        require_operation_switch(S.CONFIG, 'model.infer')
        require_operation_switch(S.CONFIG, 'data.chat_write')
        scope = request_scope(request)
        S.validate_mode(p.mode)
        with closing(S.db()) as c:
            row = S.get_chat(c, p.chat_id, scope)
            S.selected(c, p, scope)
            if p.edit_message_id is not None:
                try:
                    chat_versions.check(c, p.chat_id, p.edit_message_id)
                except chat_versions.VersionError as e:
                    raise HTTPException(404, str(e)) from None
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
        active, before = S.CHAT_RUNS.active_for(p.chat_id), None
        if p.interrupt_run_id:
            before = S.CHAT_RUNS.get(p.interrupt_run_id)
            if before is not None and (before.chat_id != p.chat_id
                                       or not scope.can_access_run(before)):
                raise HTTPException(404, 'Run not found')
        if active and active is not before:
            raise HTTPException(
                409, 'このチャットはまだ回答を生成中です。'
                     '完了を待つか停止してください。')
        if active and ('cloud' in (p.mode, active.mode)
                       or p.edit_message_id is not None):
            raise HTTPException(
                409, '今の回答には、途中で言葉を足せません。'
                     '完了を待つか停止してください。')
        approvals = getattr(getattr(S, 'dev_jobs', None), 'approvals', None)
        if p.edit_message_id is not None and approvals is not None:
            # 直す前の質問の頼みを、後から承認させない（§119）。
            approvals.withdraw(p.chat_id, '質問を直したため取り下げました')
        steer = chat_steer.Steer()
        run = S.CHAT_RUNS.start(
            p.chat_id, p.text, chat_steer.answer(S, p, scope, steer, before),
            owner_id=row['owner_id'], starter_id=scope.owner_id,
            steer=steer, mode=p.mode)
        if active:
            active.steer.request()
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
    async def chat_run_cancel(run_id: str, request: Request):
        scope = request_scope(request)
        run = S.CHAT_RUNS.get(run_id)
        if not run or not scope.can_access_run(run):
            raise HTTPException(404, 'Run not found')
        cancelled = S.CHAT_RUNS.cancel(run_id)
        if cancelled:
            # 途中までの回答を会話に残し終えてから答える（§118）。DB の
            # 書込待ち（5秒）より長く待つ。待ち切れなくても、停止は進む。
            await asyncio.wait({run.task}, timeout=10)
        return {'cancelled': cancelled, 'kept': run.kept()}

    # プロジェクト・リンク・全体ルールは chats_projects_api へ分離。
    install_projects(S)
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
