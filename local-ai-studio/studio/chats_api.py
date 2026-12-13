# -*- coding: utf-8 -*-
"""チャット・プロジェクト・参照リンク・全体ルールの API と、生成ランの監視口。

生成そのものは engine.run_engine が担い、ここは保存済みデータの CRUD と
バックグラウンド生成（chat_runs）への接続だけを行う。
"""
import uuid
from contextlib import closing

import httpx
from fastapi import HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from .chat_runs import ChatRuns
from .runtime import MODES, URL
from .schemas import Chat, ChatUpdate, Links, Project, Rules
from .storage import normalize_chat_title
from .version import APP_VERSION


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
            ('index-highlight.css', 'text/css'),
            ('index-core.js', 'application/javascript'),
            ('index-history.js', 'application/javascript'),
            ('index-run.js', 'application/javascript'),
            ('index-ui.js', 'application/javascript'),
            ('index-render.js', 'application/javascript'),
            ('index-handlers.js', 'application/javascript')):
        S.app.get('/assets/'+_asset)(_make_serve(_asset, _media))
    @S.app.get('/api/chats')
    def chats():
        with closing(S.db()) as c:return [dict(r) for r in c.execute('SELECT * FROM chats ORDER BY updated DESC')]
    @S.app.post('/api/chats')
    def create(p:dict=None):
        id=str(uuid.uuid4())
        with closing(S.db()) as c:
            project=(p or {}).get('project_id')
            if project and not c.execute('SELECT 1 FROM projects WHERE id=?',(project,)).fetchone():raise HTTPException(404,'Project not found')
            c.execute('INSERT INTO chats(id,title,project_id) VALUES (?,?,?)',(id,'新規チャット',project));c.commit()
        return {'id':id}
    @S.app.get('/api/chats/{id}')
    def history(id:str):
        with closing(S.db()) as c:
            S.get_chat(c,id)
            result=[]
            for r in c.execute('SELECT id,role,content FROM messages WHERE chat_id=? ORDER BY id',(id,)):
                item=dict(r);item['attachments']=[dict(x) for x in c.execute('SELECT attachment_id AS id,name,kind FROM message_files WHERE message_id=?',(r['id'],))];result.append(item)
            return result

    # 履歴は 20 件ずつページングして返す（全件返却による肥大化防止）。before/after 同時指定は方向が定まらないため 400。
    @S.app.get('/api/chats/{id}/messages')
    def history_page(id:str,before:int|None=None,after:int|None=None):
        if before is not None and after is not None:
            raise HTTPException(400,'履歴の取得方向を一つ指定してください')
        base=' FROM messages WHERE chat_id=?'
        clause,order,args='', 'DESC',(id,)
        if before is not None:clause,args=' AND id<?',(id,before)
        if after is not None:clause,order,args=' AND id>?','ASC',(id,after)
        with closing(S.db()) as c:
            c.execute('BEGIN')
            S.get_chat(c,id)
            rows=c.execute('SELECT id,role,content'+base+clause+' ORDER BY id '+order+' LIMIT 20',args).fetchall()
            items=[dict(row) for row in (reversed(rows) if order=='DESC' else rows)]
            older=newer=None
            if items:
                first,last=items[0]['id'],items[-1]['id']
                if c.execute('SELECT 1'+base+' AND id<? LIMIT 1',(id,first)).fetchone():older=first
                if c.execute('SELECT 1'+base+' AND id>? LIMIT 1',(id,last)).fetchone():newer=last
            for item in items:
                item['attachments']=[dict(x) for x in c.execute('SELECT attachment_id AS id,name,kind FROM message_files WHERE message_id=?',(item['id'],))]
        for item in items:
            if item['role']=='assistant':
                item['html']=S.render_markdown({'text':item['content']})['html']
        return {'messages':items,'older':older,'newer':newer}

    # チャット削除。推論中は生成結果の保存先が消えるため 409 で拒否し、関連レコードも一括削除して孤児を残さない。
    @S.app.delete('/api/chats/{id}')
    async def delete(id:str):
        if S.lock.locked():raise HTTPException(409,'推論中')
        with closing(S.db()) as c:c.execute('DELETE FROM ide_records WHERE chat_id=?',(id,));c.execute('DELETE FROM ide_settings WHERE chat_id=?',(id,));c.execute('DELETE FROM message_files WHERE message_id IN (SELECT id FROM messages WHERE chat_id=?)',(id,));c.execute('DELETE FROM attachments WHERE chat_id=?',(id,));c.execute('DELETE FROM summaries WHERE chat_id=?',(id,));c.execute('DELETE FROM links WHERE target=? OR source=?',(id,id));c.execute('DELETE FROM messages WHERE chat_id=?',(id,));c.execute('DELETE FROM chats WHERE id=?',(id,));c.commit()
        return {'ok':True}
    # Ollama の全サーバが応答して初めて online。失敗しても例外にせず offline として返す（UI 表示用）。
    @S.app.get('/api/status')
    async def status():
        try:
            async with httpx.AsyncClient(timeout=4) as h:
                r=await h.get(URL+'/api/tags');r.raise_for_status(); names=[m['name'] for m in r.json()['models']]
                for url in S.SERVERS.urls()[1:]:(await h.get(url+'/api/version')).raise_for_status()  # every server must answer
            return {'online':True,'models':S.MODELS,'installed':names,'version':APP_VERSION}
        except Exception:return {'online':False,'models':S.MODELS,'installed':[],'version':APP_VERSION}

    # 同一チャットの二重生成を 409 で防ぐ。生成はバックグラウンド実行のため、ページを離れても継続して保存される。
    @S.app.post('/api/chat')
    async def chat(p:Chat):
        S.validate_mode(p.mode)
        with closing(S.db()) as c: S.get_chat(c,p.chat_id);S.selected(c,p)
        if S.CHAT_RUNS.active_for(p.chat_id):raise HTTPException(409,'このチャットはまだ回答を生成中です。完了を待つか停止してください。')
        # Generation is a background run, so leaving the page does not cancel or lose the answer.
        run=S.CHAT_RUNS.start(p.chat_id,p.text,S.run_engine(p,web_progress=True))
        return StreamingResponse(S.CHAT_RUNS.follow(run),media_type='application/x-ndjson',headers={'X-Accel-Buffering':'no'})

    S.CHAT_RUNS=ChatRuns()
    @S.app.get('/api/chats/{id}/run')
    def chat_run(id:str):
        with closing(S.db()) as c:S.get_chat(c,id)
        run=S.CHAT_RUNS.active_for(id)
        return {'run':run.info() if run else None}
    @S.app.get('/api/chat/runs/{run_id}/events')
    def chat_run_events(run_id:str):
        run=S.CHAT_RUNS.get(run_id)
        if not run:raise HTTPException(404,'この回答の生成記録はありません（完了から時間が経ったか、Studio が再起動しました）')
        return StreamingResponse(S.CHAT_RUNS.follow(run),media_type='application/x-ndjson',headers={'X-Accel-Buffering':'no'})
    @S.app.delete('/api/chat/runs/{run_id}')
    def chat_run_cancel(run_id:str):
        if not S.CHAT_RUNS.get(run_id):raise HTTPException(404,'Run not found')
        return {'cancelled':S.CHAT_RUNS.cancel(run_id)}

    # 入口の共通検証。存在しないチャットは 404 で早期に落とし、後段の不整合を防ぐ。
    def validate_mode(mode):
        if mode not in MODES:raise HTTPException(400,'Invalid mode')
    def get_chat(c,id):
        r=c.execute('SELECT * FROM chats WHERE id=?',(id,)).fetchone()
        if not r:raise HTTPException(404,'Chat not found')
        return r

    @S.app.get('/api/projects')
    def projects():
        with closing(S.db()) as c:return [dict(r) for r in c.execute('SELECT * FROM projects ORDER BY name')]
    @S.app.post('/api/projects')
    def add_project(p:Project):
        id=str(uuid.uuid4())
        with closing(S.db()) as c:c.execute('INSERT INTO projects VALUES (?,?,?)',(id,p.name,p.rules));c.commit()
        return {'id':id}
    @S.app.put('/api/projects/{id}')
    def edit_project(id:str,p:Project):
        with closing(S.db()) as c:
            if not c.execute('UPDATE projects SET name=?,rules=? WHERE id=?',(p.name,p.rules,id)).rowcount:raise HTTPException(404,'Project not found')
            c.commit()
        return {'ok':True}
    @S.app.delete('/api/projects/{id}')
    def delete_project(id:str):
        if S.lock.locked():raise HTTPException(409,'推論中')
        with closing(S.db()) as c:
            c.execute("UPDATE attachments SET scope='chat' WHERE chat_id IN (SELECT id FROM chats WHERE project_id=?)",(id,));c.execute('DELETE FROM links WHERE target IN (SELECT id FROM chats WHERE project_id=?) OR source IN (SELECT id FROM chats WHERE project_id=?)',(id,id));c.execute('UPDATE chats SET project_id=NULL WHERE project_id=?',(id,));c.execute('DELETE FROM projects WHERE id=?',(id,));c.commit()
        return {'ok':True}
    # プロジェクト移動時は参照リンク・IDE 設定・添付共有を解除する（旧プロジェクトの文脈漏れ防止）。
    @S.app.patch('/api/chats/{id}')
    def update_chat(id:str,p:ChatUpdate):
        if S.lock.locked():raise HTTPException(409,'推論中')
        with closing(S.db()) as c:
            old=S.get_chat(c,id)
            if p.project_id and not c.execute('SELECT 1 FROM projects WHERE id=?',(p.project_id,)).fetchone():raise HTTPException(404,'Project not found')
            if old['project_id']!=p.project_id:
                c.execute('DELETE FROM ide_settings WHERE chat_id=?',(id,));c.execute('DELETE FROM links WHERE target=? OR source=?',(id,id));c.execute("UPDATE attachments SET scope='chat' WHERE chat_id=?",(id,))
            c.execute('UPDATE chats SET title=?,project_id=? WHERE id=?',(normalize_chat_title(p.title,200),p.project_id,id));c.commit()
        return {'ok':True}
    @S.app.get('/api/chats/{id}/links')
    def get_links(id:str):
        with closing(S.db()) as c:
            S.get_chat(c,id);return [r['source'] for r in c.execute('SELECT source FROM links WHERE target=?',(id,))]
    # 参照リンクは同一プロジェクト内の別チャットのみ許可する（プロジェクトを跨いだ文脈混入防止）。
    @S.app.put('/api/chats/{id}/links')
    def put_links(id:str,p:Links):
        with closing(S.db()) as c:
            target=S.get_chat(c,id)
            for source in set(p.source_ids):
                row=S.get_chat(c,source)
                if source==id or not target['project_id'] or row['project_id']!=target['project_id']:raise HTTPException(400,'同一プロジェクト内の別チャットのみ参照可能')
            c.execute('DELETE FROM links WHERE target=?',(id,));c.executemany('INSERT INTO links VALUES (?,?)',[(id,x) for x in set(p.source_ids)]);c.commit()
        return {'ok':True}
    @S.app.get('/api/settings/rules')
    def get_rules():
        with closing(S.db()) as c:
            r=c.execute("SELECT value FROM settings WHERE key='global_rules'").fetchone();return {'rules':r['value'] if r else ''}
    @S.app.put('/api/settings/rules')
    def set_rules(p:Rules):
        with closing(S.db()) as c:c.execute("INSERT INTO settings VALUES ('global_rules',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(p.rules,));c.commit()
        return {'ok':True}

    S.index = index
    S.chats = chats
    S.create = create
    S.history = history
    S.history_page = history_page
    S.delete = delete
    S.status = status
    S.chat = chat
    S.chat_run = chat_run
    S.chat_run_events = chat_run_events
    S.chat_run_cancel = chat_run_cancel
    S.validate_mode = validate_mode
    S.get_chat = get_chat
    S.projects = projects
    S.add_project = add_project
    S.edit_project = edit_project
    S.delete_project = delete_project
    S.update_chat = update_chat
    S.get_links = get_links
    S.put_links = put_links
    S.get_rules = get_rules
    S.set_rules = set_rules
