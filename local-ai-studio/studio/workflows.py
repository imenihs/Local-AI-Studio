"""Persistent, bounded sequential development plans. Never promotes live sources.

Each successful stage becomes the next stage's parent candidate. A failed stage
may use ONE explicitly supplied fallback. No model can add stages, paths or
permissions. After interruption, recovery is explicit; successful stages are
not repeated. Job submission has a deterministic request ID for deduplication.
"""
# 複数段階の開発ジョブを直列に束ねる永続ワークフロー。
# 各段階の成功候補が次段階の親候補になり、最終段階まで実ソースへは
# 反映しない（候補方式の連鎖）。段階・対象ファイル・権限は投入時に
# 固定され、モデルが途中で段階やパスを追加することはできない。
# 中断後の再開は明示操作のみで、成功済み段階は繰り返さない。
import asyncio
import json
import threading
import time
import uuid
from contextlib import closing
from . import request_trace, work_link
from .capability_resources import resource_ids_for_workflow_request
from .jobs import safe_name
from .project_instructions import check_decisions
from .jobs.remote_verify import normalize_remote_spec
from .tool_lanes import admission, cancel_task, spawn
from .works import Works

# 終端状態の集合。blocked は「失敗して人間の判断待ち」であり、
# 自動で先へ進まないことを状態名の時点で表す。
TERMINAL = {'completed', 'blocked', 'cancelled', 'interrupted'}
REQUEST_FIELDS = {'goal','files','new_files','deleted_files','workspace','mode','plan','acceptance','ranges','patches','local_review','test_profile','remote'}

class Workflows:
    def __init__(self, jobs):
        self.jobs = jobs
        self.db = jobs.db
        self.active = {}
        self._admission = threading.Lock()
        with closing(self.db()) as c:
            c.execute('''CREATE TABLE IF NOT EXISTS dev_workflows(
                id TEXT PRIMARY KEY,title TEXT NOT NULL,status TEXT NOT NULL,
                request TEXT NOT NULL,state TEXT NOT NULL,error TEXT,
                created REAL NOT NULL,updated REAL NOT NULL)''')
            c.execute("UPDATE dev_workflows SET status='interrupted',error='Server restarted; inspect stage jobs and resume explicitly',updated=? WHERE status IN ('queued','running')",(time.time(),))
            c.commit()

    @staticmethod
    # 段階定義の事前検証。未知フィールド・ファイル数・モード・計画の有無を
    # 投入時点で固定し、実行途中で前提が変わる余地をなくす。
    # deterministic_patch はワークフロー段階では受け付けない（単発専用）。
    def _validate_job(spec):
        if not isinstance(spec,dict) or set(spec)-REQUEST_FIELDS:
            raise ValueError('Invalid workflow stage fields')
        if not isinstance(spec.get('goal'),str) or not spec['goal'].strip() or len(spec['goal'])>8000:
            raise ValueError('Every stage requires a bounded goal')
        files=spec.get('files',[]);new=spec.get('new_files',[]);deleted=spec.get('deleted_files',[])
        if any(not isinstance(names,list) for names in (files,new,deleted)) or not 1<=len(files)+len(new)+len(deleted)<=8:
            raise ValueError('Every stage requires 1–8 explicit files')
        if any(not isinstance(n,str) or not n.strip() for n in files+new+deleted):
            raise ValueError('Stage files must be non-empty paths')
        names=[safe_name(n) for n in files+new+deleted]
        if len(set(n.casefold() for n in names))!=len(names):raise ValueError('Duplicate stage file')
        mode=spec.get('mode','auto')
        if mode not in ('auto','direct','patch'):raise ValueError('Invalid stage mode')
        # 削除は、名指しできる patch だけで受ける（§82）。途中の段階で初めて
        # 断られて計画が止まらないよう、単発ジョブと同じ条件を先に見る。
        if deleted and mode!='patch':raise ValueError('deleted_files は patch の段階だけで使えます。代替経路も patch にしてください')
        if deleted and spec.get('remote') is not None:raise ValueError('deleted_files のある段階では remote を使えません')
        # 任意フィールドも投入時点で型を固定する。型違いをDBへ入れて
        # 段階実行時（モデル呼出後）に初めて落ちる形にしない。
        if 'workspace' in spec and (not isinstance(spec['workspace'],str) or not 1<=len(spec['workspace'].strip())<=64):
            raise ValueError('Invalid stage workspace')
        if 'local_review' in spec and not isinstance(spec['local_review'],bool):
            raise ValueError('local_review must be a boolean')
        if spec.get('test_profile') is not None and (not isinstance(spec['test_profile'],str) or len(spec['test_profile'])>64):
            raise ValueError('Invalid test_profile')
        for k in ('plan','acceptance'):
            if spec.get(k) is not None and (not isinstance(spec[k],str) or len(spec[k])>8000):
                raise ValueError('Plan and acceptance must be bounded text')
        for k in ('ranges','patches'):
            if spec.get(k) is not None and not isinstance(spec[k],dict):
                raise ValueError(f'{k} must be an object')
        if mode!='auto' and any(not isinstance(spec.get(k),str) or not 1<=len(spec[k])<=8000 for k in ('plan','acceptance')):
            raise ValueError('Direct and patch stages require a plan and acceptance criteria')
        if mode=='patch' and (not isinstance(spec.get('patches'),dict) or set(spec['patches'])!=set(files+new)):
            raise ValueError('Patch stage must supply all declared edits')
        return spec

    # ワークフロー全体の受付。段階数・同時実行数・総量に上限を置き、
    # 全段階が単一ワークスペースであることを要求する（親候補の
    # 引き継ぎ先が途中で変わると基準管理が破綻するため）。
    def submit(self, request, owner_id=None, rules_for=None):
        # owner_id は認証済みの主体から渡す（§91）。本文からは受け取らない。
        if not self.jobs.config.get('development',{}).get('enabled',False):raise ValueError('Development disabled locally')
        if not isinstance(request,dict) or set(request)-{'title','steps','parent_job_id','instruction_decisions'}:raise ValueError('Invalid workflow fields')
        title=request.get('title');steps=request.get('steps')
        if not isinstance(title,str) or not title.strip() or len(title)>200 or not isinstance(steps,list) or not 1<=len(steps)<=12:
            raise ValueError('Title and 1–12 explicit stages required')
        if len(json.dumps(request,ensure_ascii=False).encode('utf-8'))>1_500_000:raise ValueError('Workflow request too large')
        if len(self.active)>=2:raise ValueError('Workflow limit reached')
        # 指示書の判断（§84）は計画で1つ。全段階が同じワークスペースを使い、
        # 同じ指示書に従うため。
        check_decisions(request.get('instruction_decisions',[]))
        workspace=None
        for stage in steps:
            if not isinstance(stage,dict):raise ValueError('Invalid stage')
            main={k:v for k,v in stage.items() if k!='fallback'}
            self._validate_job(main)
            ws=main.get('workspace','self');self.jobs.workspace_root(ws)
            # リモート固定操作列は段階ごとに任意指定できる。形と対象・
            # プロファイルの登録はワークフロー投入時点で検証し、段階
            # 実行時まで前提不足を持ち越さない。fallbackでは変更できない。
            if main.get('remote') is not None:
                self.jobs.remote_service.validate_remote_job(
                    normalize_remote_spec(main['remote']))
            if workspace is None:workspace=ws
            if ws!=workspace:raise ValueError('A workflow must use one workspace')
            if main.get('deleted_files'):self.jobs._check_deletion('patch',ws)
            # フォールバックはモード・計画・範囲・パッチの差し替えだけを許し、
            # 目的・ワークスペース・許可パスの変更は禁止する。失敗を口実に
            # 対象範囲を広げる経路を作らないため。auto への後退も不可。
            if 'fallback' in stage:
                fallback=stage['fallback']
                if not isinstance(fallback,dict) or set(fallback)-{'mode','plan','acceptance','ranges','patches','local_review'}:
                    raise ValueError('Fallback cannot change goal, workspace or authorised paths')
                combined={**main,**fallback};self._validate_job(combined)
                if combined.get('mode','auto')=='auto':raise ValueError('Fallback must be direct or patch')
        parent=request.get('parent_job_id')
        if parent is not None and (not isinstance(parent,str) or not 1<=len(parent.strip())<=128):
            raise ValueError('Invalid parent_job_id')
        # 親候補が指定された場合は投入時点で検証し、引き継げない候補を
        # 抱えたまま段階実行へ進まないようにする。
        if parent:self.jobs.parent(parent,self.jobs.workspace_root(workspace))
        if owner_id:request={**request,'owner_id':owner_id}
        if rules_for:request={**request,'local_rules_for':rules_for}
        request=request_trace.stamp({**request})
        id=uuid.uuid4().hex;now=time.time()
        state={'index':0,'parent_job_id':parent,'stages':[{'status':'pending','attempts':[],'next_attempt':0} for _ in steps]}
        with admission(self._admission,'開発計画'):
          if len(self.active)>=2:raise ValueError('Workflow limit reached')
          with closing(self.db()) as c:
            c.execute('INSERT INTO dev_workflows VALUES (?,?,?,?,?,?,?,?)',(id,title,'queued',json.dumps(request,ensure_ascii=False),json.dumps(state),None,now,now));c.commit()
          work_link.created('workflow',id)
          self._launch(id)
        return {'id':id,'status':'queued'}

    def _raw(self,id):
        with closing(self.db()) as c:row=c.execute('SELECT * FROM dev_workflows WHERE id=?',(id,)).fetchone()
        if not row:raise KeyError('Unknown workflow')
        out=dict(row);out['request']=json.loads(out['request']);out['state']=json.loads(out['state']);return out

    # 認可判定用（§71）。各段階の対象を実行前に確定するために使う。
    def recorded_request(self,id):
        return self._raw(id)['request']

    # 表示用読み取り。壊れたrequest/state JSONで照会・一覧全体を
    # 落とさず、data_corruptを明示して劣化表示する（ジョブ表示と同方針）。
    # 実行系（_run/resume/cancel）は従来通り_rawの明示エラーで止まる。
    def _raw_display(self,id):
        with closing(self.db()) as c:row=c.execute('SELECT * FROM dev_workflows WHERE id=?',(id,)).fetchone()
        if not row:raise KeyError('Unknown workflow')
        out=dict(row);corrupt=[]
        for key,fallback in (('request',{}),('state',{'index':0,'parent_job_id':None,'stages':[]})):
            try:value=json.loads(out[key])
            except (TypeError,ValueError):value=None
            if not isinstance(value,dict):corrupt.append(key);value=fallback
            out[key]=value
        if corrupt:out['data_corrupt']=corrupt
        return out

    # 状態照会ではパッチ本文とフォールバック本文を返さない。
    # 構造と進捗だけを示し、大きな本文や秘密の再送を避ける。
    def get(self,id):
        out=self._raw_display(id);req=out.pop('request');state=out['state']
        steps=req.get('steps') if isinstance(req.get('steps'),list) else []
        stages=state.get('stages') if isinstance(state.get('stages'),list) else []
        state['stages']=stages
        # Return structure and conditions, not full patch bodies.
        out['steps']=[{**{k:v for k,v in s.items() if k not in ('patches','fallback')},'fallback_available':'fallback' in s} if isinstance(s,dict) else {'invalid_stage':True,'fallback_available':False} for s in steps]
        if req.get('instruction_decisions'):out['instruction_decisions']=req['instruction_decisions']
        out['completed_steps']=sum(isinstance(s,dict) and s.get('status')=='completed' for s in stages);out['total_steps']=len(steps);out['final_candidate_job_id']=state.get('parent_job_id') if out['status']=='completed' else None
        out['active_in_process']=id in self.active
        out['next_action']={'queued':'Waiting for workflow worker','running':'Inspect current stage and child job','completed':'Review final cumulative diff and required tests; approve locally','blocked':'Inspect failed child; resume explicitly or supply a corrected new workflow','interrupted':'Inspect recorded child jobs and resume explicitly','cancelled':'Inspect retained candidates; no live source changed'}.get(out['status'],'Unknown workflow status; inspect the stored record before resuming')
        return out

    def list(self,limit=30,offset=0,hidden=None):
        if type(limit)!=int or type(offset)!=int or not 1<=limit<=100 or offset<0:raise ValueError('Invalid workflow page')
        with closing(self.db()) as c:
            if hidden:
                # 止めた対象を1段階でも含む計画は出さない（§86）。除いた後で
                # ページに分ける。壊れた記録は対象が分からないので出す。
                rows=[r for r in c.execute('SELECT id FROM dev_workflows ORDER BY created DESC').fetchall()
                      if not hidden(resource_ids_for_workflow_request(self._raw_display(r[0])['request']))][offset:offset+limit]
            else:rows=c.execute('SELECT id FROM dev_workflows ORDER BY created DESC LIMIT ? OFFSET ?',(limit,offset)).fetchall()
        return [{k:v for k,v in self.get(r[0]).items() if k in ('id','title','status','error','created','updated','completed_steps','total_steps','final_candidate_job_id','data_corrupt')} for r in rows]

    # 状態遷移のたびにDBへ保存する。再起動や異常終了の後でも、
    # どの段階のどの試行まで進んだかを正確に復元できるようにするため。
    def _save(self,id,state,status='running',error=None,from_statuses=('queued','running')):
        # 状態遷移は遷移元を条件にした単一UPDATEで原子的に行う。
        # キャンセル済み・完了済みの終端を、実行中ループの保存が
        # 後勝ちで上書きして復活させることを防ぐ。戻り値は遷移が
        # 実際に起きたかどうか。
        with closing(self.db()) as c:
            cur=c.execute('UPDATE dev_workflows SET status=?,state=?,error=?,updated=? WHERE id=? AND status IN ('+','.join('?'*len(from_statuses))+')',(status,json.dumps(state,ensure_ascii=False),error,time.time(),id,*from_statuses));c.commit();return cur.rowcount==1

    # state列（証跡）は保持したままstatus/errorだけをblockedへ遷移する。
    # state自体が壊れていて_saveで書き戻せない場合の出口。
    def _mark_blocked(self,id,error):
        with closing(self.db()) as c:
            cur=c.execute("UPDATE dev_workflows SET status='blocked',error=?,updated=? WHERE id=? AND status IN ('queued','running')",(error,time.time(),id));c.commit();return cur.rowcount==1

    # 計画が「作業」に入っていれば、段階のジョブもその分として数える（§114）。
    def _submit_stage(self,id,spec,submit):
        works=getattr(self.jobs,'works',None)
        return works.run_stage(id,spec,submit) if isinstance(works,Works) else submit(spec)

    def _launch(self,id):
        # 起動失敗（実行中ループなし等）でqueuedのまま詰まらせない。
        # blockedへ落としてから例外を返し、一覧・照会で発見可能にする。
        def register(task):
            self.active[id]=task;task.add_done_callback(lambda _:self.active.pop(id,None))
        try:spawn(lambda:self._run(id),register)
        except RuntimeError as e:
            self._mark_blocked(id,f'Workflow worker could not start: {e}'[:2000]);raise

    # 実行ループ。子ジョブの終端を待ってから次段階へ進む直列実行で、
    # needs_review（検証通過）だけが成功として親候補を更新する。
    async def _run(self,id):
        # 冒頭の読み取り・claim失敗でもqueuedのまま残さない。
        # stateが壊れている場合は証跡を保持してblockedへ落とす。
        try:
            data=self._raw(id);req=data['request'];state=data['state'];steps=req['steps']
            if not isinstance(steps,list) or not isinstance(state.get('stages'),list):raise ValueError('Corrupt workflow record')
            # 開始前に終端化（キャンセル等）されていたら子ジョブを
            # 投入せずに戻る。queued/running からの遷移だけが実行権。
            if not self._save(id,state):return
        except asyncio.CancelledError:raise
        except Exception as e:
            self._mark_blocked(id,self.jobs.events_store.clean(str(e))[:2000]);return
        try:
            while state['index']<len(steps):
                i=state['index'];spec=steps[i];stage=state['stages'][i];stage['status']='running'
                self._save(id,state)
                # If a prior run was interrupted after submit, reuse the recorded ID.
                # 中断前に投入済みの子ジョブがあれば再利用する。決定的な
                # client_request_id と合わせ、二重投入を防ぐ冪等設計。
                active=next((a for a in reversed(stage['attempts']) if a['status'] in ('queued','running')),None)
                if active is None:
                    attempt=stage['next_attempt'];use_fallback=bool(stage.get('fallback_used'))
                    main={k:v for k,v in spec.items() if k!='fallback'}
                    if use_fallback:main.update(spec['fallback'])
                    if req.get('instruction_decisions'):main['instruction_decisions']=req['instruction_decisions']
                    main['parent_job_id']=state['parent_job_id'];main['client_request_id']=f'wf:{id}:{i}:{attempt}'
                    # Queue pressure is transient, but must not become an indefinite hidden wait.
                    # キュー満杯は一時的な圧力として最大60秒だけ待つ。
                    # 無期限に隠れて待ち続けると、止まった理由が見えなくなる。
                    until=time.monotonic()+60
                    while True:
                        try:job=self._submit_stage(id,main,lambda spec:self.jobs.submit(spec,owner_id=req.get('owner_id'),reserve=False,rules_for=req.get('local_rules_for')));break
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
                # フォールバックは失敗時に一度だけ。繰り返し試行で偶然の
                # 成功を狙う形にせず、二度目の失敗は blocked で止める。
                if row['status'] in ('failed','interrupted') and 'fallback' in spec and not stage.get('fallback_used'):
                    stage['fallback_used']=True;stage['status']='retrying';self._save(id,state);continue
                stage['status']='blocked';self._save(id,state,'blocked',row['error'] or row['status']);return
            self._save(id,state,'completed')
        # キャンセル時は実行中の子ジョブへも伝播し、親だけ止まって
        # 子が裏で走り続ける状態を作らない。候補自体は残す。
        except asyncio.CancelledError:
            if isinstance(state.get('index'),int) and state['index']<len(steps) and state['index']<len(state['stages']):
                stage=state['stages'][state['index']]
                for a in stage['attempts'][-1:]:
                    if a['status'] in ('queued','running'):self.jobs.cancel(a['id']);a['status']='cancelled'
                stage['status']='cancelled'
            self._save(id,state,'cancelled',from_statuses=('queued','running','cancelled'));raise
        except Exception as e:
            if isinstance(state.get('index'),int) and state['index']<len(state['stages']) and isinstance(state['stages'][state['index']],dict):state['stages'][state['index']]['status']='blocked'
            self._save(id,state,'blocked',self.jobs.events_store.clean(str(e))[:2000])

    # 再開は blocked / interrupted からの明示操作のみ。再開は新たな
    # 人間の許可として扱い、過去の試行履歴は証跡として消さない。
    # 開発機能が無効化されていれば再開も拒否する（権限ゲート再確認）。
    def resume(self,id):
        data=self._raw(id)
        if id in self.active or data['status'] not in ('blocked','interrupted'):raise ValueError('Only blocked/interrupted workflows may resume')
        if not self.jobs.config.get('development',{}).get('enabled',False):raise ValueError('Development disabled locally')
        if len(self.active)>=2:raise ValueError('Workflow limit reached')
        state=data['state'];stage=state['stages'][state['index']] if state['index']<len(state['stages']) else None
        if stage:
            # One explicit resume is a new user-authorised attempt. Never erase prior evidence.
            stage['status']='pending'
        # 再開は blocked/interrupted→queued の原子遷移でclaimする。
        # 同時再開・再送が競合しても実行ループは1つだけ起動する。
        with admission(self._admission,'開発計画'):
            if len(self.active)>=2:raise ValueError('Workflow limit reached')
            if not self._save(id,state,'queued',from_statuses=('blocked','interrupted')):raise ValueError('Only blocked/interrupted workflows may resume')
            self._launch(id)
        return {'id':id,'status':'queued'}

    # 実行中タスクへキャンセルを通知し状態を記録する。実ソースは
    # そもそも変更されていないため、巻き戻し処理は不要。
    def cancel(self,id):
        data=self._raw(id);task=self.active.get(id)
        # 先に終端をclaimしてから通知する。実行ループ側の保存は
        # 遷移元条件で弾かれ、cancelled を running へ戻さない。
        if self._save(id,data['state'],'cancelled') and task:
            cancel_task(task)
        return self.get(id)
