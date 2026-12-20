# -*- coding: utf-8 -*-
"""OpenAI 互換 API（/v1/chat/completions）と永続タスク（/api/v1/tasks）。

どちらも engine.run_engine への薄い変換層。タスクは結果を DB に残し、
再起動時に queued/running は interrupted に倒して勝手に再実行しない
（二重生成・二重保存の防止）。

所有者分離: chat_id を受ける入口は Web UI と同じ Scope 判定を通し、
他人のチャット指定は 404 にする。永続タスクも投入者の所有とし、
他ユーザは状態取得・一覧（queue）・キャンセルができない。共有資格
（APIキー等）のタスクは所有者なしで、admin／共有資格だけが見られる。
"""
import asyncio
import json
import time
import uuid
from contextlib import closing

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from .capability_registry import require_operation_switch
from .ownership import normalize_scope, request_scope
from .runtime import MODES
from .schemas import Chat, Completion


def install(S):
    @S.app.get('/v1/models')
    def list_models():
        # §59共通判定: モデル一覧はmodel.diagnosticsのスイッチで止まる。
        require_operation_switch(S.CONFIG,'model.diagnostics')
        return {'object':'list','data':[{'id':m,'object':'model','created':0,'owned_by':'local'} for m in MODES]}
    # OpenAI 互換の入口。役割を検証し、失敗は 502／エラーチャンクで返す（黙って空回答にしない）。
    # scope は HTTP ハンドラ／IDE 経路から引き継ぐ所有者判定。省略は
    # 内部呼び出し専用。
    async def completion(p:Completion,scope=None):
        S.validate_mode(p.model)
        generation_cap=p.max_completion_tokens or p.max_tokens
        if p.messages[-1].role!='user' or any(m.role not in ('system','user','assistant') for m in p.messages):raise HTTPException(400,'Text messages only; last role must be user')
        if p.persist and not p.chat_id:raise HTTPException(400,'persist=true requires chat_id')
        if p.chat_id:
            with closing(S.db()) as c:S.get_chat(c,p.chat_id,scope)
        chat=Chat(chat_id=p.chat_id or '',text=p.messages[-1].content,mode=p.model,attachment_ids=p.attachment_ids,reasoning_effort=p.reasoning_effort,localai=p.localai)
        with closing(S.db()) as c:S.selected(c,chat,scope)
        # One-message persistent requests resume saved history; explicit multi-message history overrides it.
        ext=None if p.persist and len(p.messages)==1 else [{'role':m.role,'content':m.content} for m in p.messages]
        cid='chatcmpl-'+uuid.uuid4().hex; created=int(time.time())
        def chunk(delta,finish=None):return {'id':cid,'object':'chat.completion.chunk','created':created,'model':p.model,'choices':[{'index':0,'delta':delta,'finish_reason':finish}]}
        if p.stream:
            async def stream():
                yield 'data: '+json.dumps(chunk({'role':'assistant'}))+'\n\n'
                async for line in S.run_engine(chat,ext,persist=p.persist,generation_cap=generation_cap,scope=scope):
                    e=json.loads(line)
                    if e['type']=='token':yield 'data: '+json.dumps(chunk({'content':e['text']}),ensure_ascii=False)+'\n\n'
                    if e['type']=='error':yield 'data: '+json.dumps({'error':{'message':e['text'],'type':'server_error'}},ensure_ascii=False)+'\n\n';return
                    if e['type']=='done':yield 'data: '+json.dumps(chunk({},e.get('finish_reason','stop')))+'\n\ndata: [DONE]\n\n'
            return StreamingResponse(stream(),media_type='text/event-stream',headers={'X-Accel-Buffering':'no'})
        answer='';finish='stop'
        async for line in S.run_engine(chat,ext,persist=p.persist,generation_cap=generation_cap,scope=scope):
            e=json.loads(line)
            if e['type']=='token':answer+=e['text']
            if e['type']=='error':raise HTTPException(502,e['text'])
            if e['type']=='done':finish=e.get('finish_reason','stop')
        return {'id':cid,'object':'chat.completion','created':created,'model':p.model,'choices':[{'index':0,'message':{'role':'assistant','content':answer},'finish_reason':finish}]}
    @S.app.post('/v1/chat/completions')
    async def completion_route(p:Completion,request:Request):
        # §59共通判定: OpenAI互換推論はmodel.inferのスイッチで止まる。
        require_operation_switch(S.CONFIG,'model.infer')
        return await completion(p,request_scope(request))

    # Persistent results; a restarted process never silently replays a request.
    with closing(S.db()) as c:
        c.execute('CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,status TEXT NOT NULL,stage TEXT,result TEXT,error TEXT,created INTEGER NOT NULL,updated INTEGER NOT NULL,owner_id TEXT)')
        # 既存タスクは所有者なし（admin／共有資格のみ閲覧可）のまま残す。
        if 'owner_id' not in [r['name'] for r in c.execute('PRAGMA table_info(tasks)')]:
            c.execute('ALTER TABLE tasks ADD COLUMN owner_id TEXT')
        c.execute('CREATE INDEX IF NOT EXISTS tasks_owner_id ON tasks(owner_id)')
        c.execute("UPDATE tasks SET status='interrupted',error='Server restarted',updated=? WHERE status IN ('queued','running')",(int(time.time()),));c.commit()
    S.workers={}
    def task_update(id,**values):
        values['updated']=int(time.time())
        with closing(S.db()) as c:
            c.execute('UPDATE tasks SET '+','.join(k+'=?' for k in values)+' WHERE id=?',(*values.values(),id));c.commit()
    async def task_worker(id,p,scope=None):
        answer='';generation_cap=p.max_completion_tokens or p.max_tokens
        try:
            chat=Chat(chat_id=p.chat_id or '',text=p.messages[-1].content,mode=p.model,attachment_ids=p.attachment_ids,reasoning_effort=p.reasoning_effort,localai=p.localai)
            ext=None if p.persist and len(p.messages)==1 else [{'role':m.role,'content':m.content} for m in p.messages]
            # 投入時点の Scope を背景実行へ引き継ぐ。完了時の保存は
            # engine 側で所有者を再確認する。
            async for line in S.run_engine(chat,ext,persist=p.persist,generation_cap=generation_cap,scope=scope):
                e=json.loads(line)
                if e['type']=='stage':S.task_update(id,status='running',stage=e['model']+': '+e['text'])
                elif e['type']=='token':answer+=e['text']
                elif e['type']=='error':S.task_update(id,status='failed',error=e['text']);return
                elif e['type']=='done':S.task_update(id,status='completed',result=answer,stage='生成上限（未完了）' if e.get('finish_reason')=='length' else '完了');return
            S.task_update(id,status='failed',error='Incomplete response')
        except asyncio.CancelledError:S.task_update(id,status='cancelled',stage='停止');raise
        except Exception as e:S.task_update(id,status='failed',error=str(e))
    # 同時タスク上限（16）を超えたら 429。投入前に検証し、失敗する仕事をキューに溜めない。
    async def submit_task(p:Completion,scope=None):
        scope=normalize_scope(scope)
        S.validate_mode(p.model)
        if p.stream or p.messages[-1].role!='user' or not p.messages[-1].content.strip() or any(m.role not in ('system','user','assistant') for m in p.messages):raise HTTPException(400,'Invalid task request')
        if p.persist and not p.chat_id:raise HTTPException(400,'persist=true requires chat_id')
        with closing(S.db()) as c:S.selected(c,Chat(chat_id=p.chat_id or '',text=p.messages[-1].content,mode=p.model,attachment_ids=p.attachment_ids,reasoning_effort=p.reasoning_effort,localai=p.localai),scope)
        if len(S.workers)>=16:raise HTTPException(429,'Task queue full')
        if p.chat_id:
            with closing(S.db()) as c:S.get_chat(c,p.chat_id,scope)
        id=uuid.uuid4().hex;now=int(time.time())
        with closing(S.db()) as c:c.execute('INSERT INTO tasks(id,status,stage,created,updated,owner_id) VALUES (?,?,?,?,?,?)',(id,'queued','待機中',now,now,scope.new_owner_id));c.commit()
        t=asyncio.create_task(S.task_worker(id,p,scope));S.workers[id]=t;t.add_done_callback(lambda _:S.workers.pop(id,None))
        return {'id':id,'status':'queued'}
    @S.app.post('/api/v1/tasks',status_code=202)
    async def submit_task_route(p:Completion,request:Request):
        # §59共通判定: 永続タスク投入もmodel.inferのスイッチで止まる。
        require_operation_switch(S.CONFIG,'model.infer')
        return await submit_task(p,request_scope(request))
    def task_status(id,scope=None):
        scope=normalize_scope(scope)
        with closing(S.db()) as c:
            r=c.execute('SELECT * FROM tasks WHERE id=?',(id,)).fetchone()
            # 他人のタスクは存在しない扱い（結果本文を漏らさない）。
            if not r or not scope.can_access(r['owner_id']):raise HTTPException(404,'Task not found')
            return dict(r)
    @S.app.get('/api/v1/tasks/{id}')
    def task_status_route(id:str,request:Request):
        return task_status(id,request_scope(request))
    def queue_status(scope=None):
        scope=normalize_scope(scope)
        clause,args=scope.sql_filter('owner_id')
        with closing(S.db()) as c:return {'gpu_busy':S.lock.locked(),'tasks':[dict(r) for r in c.execute(f"SELECT id,status,stage,created,updated FROM tasks WHERE status IN ('queued','running') AND {clause} ORDER BY created",args)]}
    @S.app.get('/api/v1/queue')
    def queue_status_route(request:Request):
        return queue_status(request_scope(request))
    async def cancel_task(id,scope=None):
        r=S.task_status(id,scope)
        if r['status'] not in ('queued','running'):return {'id':id,'status':r['status']}
        t=S.workers.get(id)
        if t:t.cancel()
        S.task_update(id,status='cancelled',stage='停止');return {'id':id,'status':'cancelled'}
    @S.app.delete('/api/v1/tasks/{id}')
    async def cancel_task_route(id:str,request:Request):
        return await cancel_task(id,request_scope(request))

    S.list_models = list_models
    S.completion = completion
    S.task_update = task_update
    S.task_worker = task_worker
    S.submit_task = submit_task
    S.task_status = task_status
    S.queue_status = queue_status
    S.cancel_task = cancel_task
