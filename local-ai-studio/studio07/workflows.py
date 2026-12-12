"""Persistent, bounded sequential development plans. Never promotes live sources.

Each successful stage becomes the next stage's parent candidate. A failed stage
may use ONE explicitly supplied fallback. No model can add stages, paths or
permissions. After interruption, recovery is explicit; successful stages are
not repeated. Job submission has a deterministic request ID for deduplication.
"""
import asyncio
import json
import time
import uuid
from contextlib import closing
from .jobs import safe_name

TERMINAL = {'completed', 'blocked', 'cancelled', 'interrupted'}
REQUEST_FIELDS = {'goal','files','new_files','workspace','mode','plan','acceptance','ranges','patches','local_review','test_profile'}

class Workflows:
    def __init__(self, jobs):
        self.jobs = jobs
        self.db = jobs.db
        self.active = {}
        with closing(self.db()) as c:
            c.execute('''CREATE TABLE IF NOT EXISTS dev_workflows(
                id TEXT PRIMARY KEY,title TEXT NOT NULL,status TEXT NOT NULL,
                request TEXT NOT NULL,state TEXT NOT NULL,error TEXT,
                created REAL NOT NULL,updated REAL NOT NULL)''')
            c.execute("UPDATE dev_workflows SET status='interrupted',error='Server restarted; inspect stage jobs and resume explicitly',updated=? WHERE status IN ('queued','running')",(time.time(),))
            c.commit()

    @staticmethod
    def _validate_job(spec):
        if not isinstance(spec,dict) or set(spec)-REQUEST_FIELDS:
            raise ValueError('Invalid workflow stage fields')
        if not isinstance(spec.get('goal'),str) or not 1<=len(spec['goal'])<=8000:
            raise ValueError('Every stage requires a bounded goal')
        files=spec.get('files',[]);new=spec.get('new_files',[])
        if not isinstance(files,list) or not isinstance(new,list) or not 1<=len(files)+len(new)<=8:
            raise ValueError('Every stage requires 1–8 explicit files')
        names=[safe_name(n) for n in files+new]
        if len(set(n.casefold() for n in names))!=len(names):raise ValueError('Duplicate stage file')
        mode=spec.get('mode','auto')
        if mode not in ('auto','direct','patch'):raise ValueError('Invalid stage mode')
        if mode!='auto' and any(not isinstance(spec.get(k),str) or not 1<=len(spec[k])<=8000 for k in ('plan','acceptance')):
            raise ValueError('Direct and patch stages require a plan and acceptance criteria')
        if mode=='patch' and (not isinstance(spec.get('patches'),dict) or set(spec['patches'])!=set(files+new)):
            raise ValueError('Patch stage must supply all declared edits')
        return spec

    def submit(self, request):
        if not self.jobs.config.get('development',{}).get('enabled',False):raise ValueError('Development disabled locally')
        if not isinstance(request,dict) or set(request)-{'title','steps','parent_job_id'}:raise ValueError('Invalid workflow fields')
        title=request.get('title');steps=request.get('steps')
        if not isinstance(title,str) or not 1<=len(title)<=200 or not isinstance(steps,list) or not 1<=len(steps)<=12:
            raise ValueError('Title and 1–12 explicit stages required')
        if len(json.dumps(request,ensure_ascii=False).encode('utf-8'))>1_500_000:raise ValueError('Workflow request too large')
        if len(self.active)>=2:raise ValueError('Workflow limit reached')
        workspace=None
        for stage in steps:
            if not isinstance(stage,dict):raise ValueError('Invalid stage')
            main={k:v for k,v in stage.items() if k!='fallback'}
            self._validate_job(main)
            ws=main.get('workspace','self');self.jobs.workspace_root(ws)
            if workspace is None:workspace=ws
            if ws!=workspace:raise ValueError('A workflow must use one workspace')
            if 'fallback' in stage:
                fallback=stage['fallback']
                if not isinstance(fallback,dict) or set(fallback)-{'mode','plan','acceptance','ranges','patches','local_review'}:
                    raise ValueError('Fallback cannot change goal, workspace or authorised paths')
                combined={**main,**fallback};self._validate_job(combined)
                if combined.get('mode','auto')=='auto':raise ValueError('Fallback must be direct or patch')
        parent=request.get('parent_job_id')
        if parent:self.jobs.parent(parent,self.jobs.workspace_root(workspace))
        id=uuid.uuid4().hex;now=time.time()
        state={'index':0,'parent_job_id':parent,'stages':[{'status':'pending','attempts':[],'next_attempt':0} for _ in steps]}
        with closing(self.db()) as c:
            c.execute('INSERT INTO dev_workflows VALUES (?,?,?,?,?,?,?,?)',(id,title,'queued',json.dumps(request,ensure_ascii=False),json.dumps(state),None,now,now));c.commit()
        self._launch(id)
        return {'id':id,'status':'queued'}

    def _raw(self,id):
        with closing(self.db()) as c:row=c.execute('SELECT * FROM dev_workflows WHERE id=?',(id,)).fetchone()
        if not row:raise KeyError('Unknown workflow')
        out=dict(row);out['request']=json.loads(out['request']);out['state']=json.loads(out['state']);return out

    def get(self,id):
        out=self._raw(id);req=out.pop('request');state=out['state']
        # Return structure and conditions, not full patch bodies.
        out['steps']=[{**{k:v for k,v in s.items() if k not in ('patches','fallback')},'fallback_available':'fallback' in s} for s in req['steps']]
        out['completed_steps']=sum(s['status']=='completed' for s in state['stages']);out['total_steps']=len(req['steps']);out['final_candidate_job_id']=state['parent_job_id'] if out['status']=='completed' else None
        out['active_in_process']=id in self.active
        out['next_action']={'queued':'Waiting for workflow worker','running':'Inspect current stage and child job','completed':'Review final cumulative diff and required tests; approve locally','blocked':'Inspect failed child; resume explicitly or supply a corrected new workflow','interrupted':'Inspect recorded child jobs and resume explicitly','cancelled':'Inspect retained candidates; no live source changed'}[out['status']]
        return out

    def list(self,limit=30,offset=0):
        if type(limit)!=int or type(offset)!=int or not 1<=limit<=100 or offset<0:raise ValueError('Invalid workflow page')
        with closing(self.db()) as c:rows=c.execute('SELECT id FROM dev_workflows ORDER BY created DESC LIMIT ? OFFSET ?',(limit,offset)).fetchall()
        return [{k:v for k,v in self.get(r[0]).items() if k in ('id','title','status','error','created','updated','completed_steps','total_steps','final_candidate_job_id')} for r in rows]

    def _save(self,id,state,status='running',error=None):
        with closing(self.db()) as c:c.execute('UPDATE dev_workflows SET status=?,state=?,error=?,updated=? WHERE id=?',(status,json.dumps(state,ensure_ascii=False),error,time.time(),id));c.commit()

    def _launch(self,id):
        task=asyncio.create_task(self._run(id));self.active[id]=task;task.add_done_callback(lambda _:self.active.pop(id,None))

    async def _run(self,id):
        data=self._raw(id);req=data['request'];state=data['state'];steps=req['steps']
        self._save(id,state)
        try:
            while state['index']<len(steps):
                i=state['index'];spec=steps[i];stage=state['stages'][i];stage['status']='running'
                self._save(id,state)
                # If a prior run was interrupted after submit, reuse the recorded ID.
                active=next((a for a in reversed(stage['attempts']) if a['status'] in ('queued','running')),None)
                if active is None:
                    attempt=stage['next_attempt'];use_fallback=bool(stage.get('fallback_used'))
                    main={k:v for k,v in spec.items() if k!='fallback'}
                    if use_fallback:main.update(spec['fallback'])
                    main['parent_job_id']=state['parent_job_id'];main['client_request_id']=f'wf:{id}:{i}:{attempt}'
                    # Queue pressure is transient, but must not become an indefinite hidden wait.
                    until=time.monotonic()+60
                    while True:
                        try:job=self.jobs.submit(main);break
                        except ValueError as e:
                            if str(e)!='Development queue full' or time.monotonic()>=until:raise
                            stage['status']='waiting_queue';self._save(id,state);await asyncio.sleep(1)
                    active={'id':job['id'],'status':'queued','attempt':attempt,'mode':main.get('mode','auto')};stage['attempts'].append(active);stage['next_attempt']=attempt+1;stage['status']='running';self._save(id,state)
                while True:
                    row=self.jobs.get(active['id']);active['status']=row['status']
                    if row['status'] not in ('queued','running'):break
                    self._save(id,state);await asyncio.sleep(.5)
                active['error']=row['error'];active['stage']=row['stage']
                if row['status']=='needs_review':
                    stage['status']='completed';state['parent_job_id']=row['id'];state['index']+=1;self._save(id,state);continue
                if row['status'] in ('failed','interrupted') and 'fallback' in spec and not stage.get('fallback_used'):
                    stage['fallback_used']=True;stage['status']='retrying';self._save(id,state);continue
                stage['status']='blocked';self._save(id,state,'blocked',row['error'] or row['status']);return
            self._save(id,state,'completed')
        except asyncio.CancelledError:
            if state['index']<len(steps):
                stage=state['stages'][state['index']]
                for a in stage['attempts'][-1:]:
                    if a['status'] in ('queued','running'):self.jobs.cancel(a['id']);a['status']='cancelled'
                stage['status']='cancelled'
            self._save(id,state,'cancelled');raise
        except Exception as e:
            if state['index']<len(steps):state['stages'][state['index']]['status']='blocked'
            self._save(id,state,'blocked',self.jobs.events_store.clean(str(e))[:2000])

    def resume(self,id):
        data=self._raw(id)
        if id in self.active or data['status'] not in ('blocked','interrupted'):raise ValueError('Only blocked/interrupted workflows may resume')
        if not self.jobs.config.get('development',{}).get('enabled',False):raise ValueError('Development disabled locally')
        if len(self.active)>=2:raise ValueError('Workflow limit reached')
        state=data['state'];stage=state['stages'][state['index']] if state['index']<len(state['stages']) else None
        if stage:
            # One explicit resume is a new user-authorised attempt. Never erase prior evidence.
            stage['status']='pending'
        self._save(id,state,'queued');self._launch(id);return {'id':id,'status':'queued'}

    def cancel(self,id):
        data=self._raw(id);task=self.active.get(id)
        if task and data['status'] in ('queued','running'):
            task.cancel();self._save(id,data['state'],'cancelled')
        return self.get(id)
