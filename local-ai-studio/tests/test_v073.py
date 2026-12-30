"""Integrated development tests: real DB/candidate files/HTTP, mocked LLM and GPU."""
import asyncio, importlib.util, json, os, shutil, sqlite3, sys, tempfile, time, unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient
from tests.temp_dir import TempDir
from studio.context import plan, ceiling
from studio.vram_policy import select_verified_context
from studio.telemetry import Events, Trace, current, redact
from studio.jobs import Jobs
from studio.storage import open_db
from types import SimpleNamespace
from threading import Event
import release_guard

class TestIntegrated(unittest.TestCase):
    def setUp(self):
        self.tmp=TempDir();self.base=Path(self.tmp.name);src=Path(__file__).parents[1]
        for f in ('app.py','config.json'):shutil.copy2(src/f,self.base/f)
        (self.base/'sample.py').write_text('def value():\n    return 1\n',encoding='utf-8')
        spec=importlib.util.spec_from_file_location('v073_test_'+str(time.time_ns()),self.base/'app.py');self.m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=self.m;spec.loader.exec_module(self.m)
        self.m.CONFIG['development'].update(enabled=True,allow_source_read=True,allow_supervisor_patch=True,log_model_text=True)
        self.c=TestClient(self.m.app);self.c.__enter__();self.c.headers.update({'Authorization':'Bearer '+self.m.API_KEY});self.calls=[]
        async def fake(role,prompt):
            self.calls.append(role)
            if role=='code':return json.dumps({'edits':[{'old':'return 1','new':'return 2'}]})
            return 'plan'
        self.m.dev_jobs.ask=fake
    def tearDown(self):self.c.__exit__(None,None,None);self.tmp.cleanup()
    def post(self,path,p):
        r=self.c.post('/api/v1/dev/'+path,json=p);self.assertLess(r.status_code,300,r.text);return r.json()
    def get(self,path):
        r=self.c.get('/api/v1/dev/'+path);self.assertEqual(r.status_code,200,r.text);return r.json()
    def wait(self,path,active=('queued','running'),timeout=10):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            r=self.get(path)
            if r['status'] not in active:return r
            time.sleep(.02)
        self.fail('Timed out '+path)
    def direct(self,**kw):return {'goal':'Change value','files':['sample.py'],'mode':'direct','plan':'Replace value','acceptance':'Return 2, leave live code unchanged',**kw}
    def patch_request(self,old='return 1',new='return 2',**kw):return self.direct(mode='patch',patches={'sample.py':{'edits':[{'old':old,'new':new}]}},**kw)
    def test_direct_no_planning_or_review(self):
        id=self.post('jobs',self.direct())['id'];r=self.wait('jobs/'+id)
        self.assertEqual(r['status'],'needs_review',r);self.assertEqual(self.calls,['code']);self.assertEqual(r['result']['review_status'],'external_required');self.assertEqual(r['result']['verification']['status'],'partial');self.assertEqual(r['result']['verification']['regressions']['status'],'skipped')
        self.assertIn('return 2',self.get('jobs/'+id+'/diff')['text']);self.assertIn('return 1',(self.base/'sample.py').read_text())
    def test_patch_and_inherit_hashes(self):
        a=self.post('jobs',self.patch_request())['id'];r=self.wait('jobs/'+a);self.assertEqual(r['status'],'needs_review',r)
        b=self.post('jobs',self.patch_request('return 2','return 3',parent_job_id=a))['id'];r=self.wait('jobs/'+b);self.assertEqual(r['status'],'needs_review',r);self.assertEqual(self.calls,[])
        d=self.get('jobs/'+b+'/diff')['text'];self.assertIn('-    return 1',d);self.assertIn('+    return 3',d);self.assertNotIn('+    return 2',d)
        self.assertEqual(self.get('jobs/'+b)['result']['parent_job_id'],a)
        if shutil.which('git'):self.assertGreaterEqual(len(r['result']['git']['commits']),3,r['result']['git'])
        with patch('builtins.input',return_value='APPROVE'),patch('builtins.print'),patch.object(release_guard,'stopped'):
            release_guard.approve(self.base,b);release_guard.promote(self.base,b);self.assertIn('return 3',(self.base/'sample.py').read_text());release_guard.rollback(self.base,b)
        self.assertIn('return 1',(self.base/'sample.py').read_text())
    def test_candidate_mutation_rejected(self):
        a=self.post('jobs',self.patch_request())['id'];r=self.wait('jobs/'+a);(Path(r['result']['candidate'])/'sample.py').write_text('bad')
        p=self.patch_request('return 2','return 3',parent_job_id=a);r=self.c.post('/api/v1/dev/jobs',json=p);self.assertEqual(r.status_code,400,r.text)
    def test_idempotent_and_queue(self):
        async def fake(role,prompt):await asyncio.sleep(.3);return json.dumps({'edits':[{'old':'return 1','new':'return 2'}]})
        self.m.dev_jobs.ask=fake;req=self.direct(client_request_id='test-key');a=self.post('jobs',req);self.assertEqual(a['id'],self.post('jobs',req)['id']);self.assertEqual(self.c.post('/api/v1/dev/jobs',json={**req,'goal':'different'}).status_code,400)
        b=self.post('jobs',self.patch_request())['id'];self.assertEqual(self.get('jobs/'+b)['status'],'queued');self.assertEqual(self.wait('jobs/'+a['id'])['status'],'needs_review');self.assertEqual(self.wait('jobs/'+b)['status'],'needs_review')
    def test_direct_requires_range_for_large_file(self):
        (self.base/'large.py').write_text('def value():\n    return 1\n'+'# padding\n'*2000)
        p=self.direct(files=['large.py']);self.assertEqual(self.c.post('/api/v1/dev/jobs',json=p).status_code,400)
        id=self.post('jobs',{**p,'ranges':{'large.py':{'start':1,'end':2}}})['id'];self.assertEqual(self.wait('jobs/'+id)['status'],'needs_review');self.assertEqual(self.calls,['code'])
    def test_invalid_json_then_retry(self):
        async def fake(role,prompt):
            self.calls.append(role);return 'not json' if len(self.calls)==1 else json.dumps({'edits':[{'old':'return 1','new':'return 2'}]})
        self.m.dev_jobs.ask=fake;id=self.post('jobs',self.direct())['id'];r=self.wait('jobs/'+id);self.assertEqual(r['status'],'needs_review',r);self.assertEqual(self.calls,['code','code']);self.assertIn('edit_rejected',[e['kind'] for e in self.get('jobs/'+id+'/events')['events']])
    def test_empty_changes_rejected(self):
        self.m.dev_jobs.ask=AsyncMock(return_value='{"edits":[]}');id=self.post('jobs',self.direct())['id'];r=self.wait('jobs/'+id);self.assertEqual(r['status'],'failed');self.assertIn('No actual change',r['error'])
    def test_timeout_fallback_and_real_progress(self):
        async def fake(role,prompt):
            self.calls.append(role)
            if role=='test_design':await asyncio.sleep(5)
            if role=='code':return json.dumps({'edits':[{'old':'return 1','new':'return 2'}]})
            return 'plan'
        self.m.dev_jobs.ask=fake
        with patch.object(self.m.dev_jobs,'step_deadline',return_value=.1):
            id=self.post('jobs',{'goal':'test','files':['sample.py'],'local_review':False})['id'];r=self.wait('jobs/'+id)
        self.assertEqual(r['status'],'needs_review',r);self.assertEqual([s['status'] for s in r['steps']],['completed','timeout','completed']);self.assertTrue(r['result']['degraded_steps']);self.assertIn('fallback',[e['kind'] for e in self.get('jobs/'+id+'/events')['events']])
    def test_live_input_output_and_metrics(self):
        finish = Event()
        async def fake(role,prompt):
            t=current.get();t.model_start('mellum','mellum:test',[{'content':'Bearer test-secret-1234'}],False);t.set_plan({'input_estimate':10,'options':{'num_ctx':4096,'num_predict':100},'ceiling':16384,'think':False},0);t.frame({'message':{'content':'partial'}})
            await asyncio.to_thread(finish.wait, 10)
            t.frame({'message':{'content':' finished'},'done':True,'done_reason':'stop','prompt_eval_count':12,'eval_count':6,'eval_duration':1000000000});return json.dumps({'edits':[{'old':'return 1','new':'return 2'}]})
        self.m.dev_jobs.ask=fake;id=self.post('jobs',self.direct())['id'];end=time.monotonic()+3
        try:
            while time.monotonic()<end:
                e=self.get('jobs/'+id+'/events')['events']
                if any(x['kind']=='model_output' for x in e):break
                time.sleep(.02)
            self.assertTrue(any(x['kind']=='model_output' for x in e))
            r=self.get('jobs/'+id)
            self.assertEqual(r['status'],'running');self.assertEqual(r['steps'][-1]['status'],'running');self.assertNotIn('test-secret-1234',json.dumps(e))
        finally:
            finish.set()
        self.assertEqual(self.wait('jobs/'+id)['status'],'needs_review');e=self.get('jobs/'+id+'/events')['events'];self.assertTrue(any(x['kind']=='model_metrics' and x['payload']['generation_tps']==6 for x in e));self.assertTrue(any(x['kind']=='model_output' and 'finished' in str(x['payload']) for x in e))
    def test_cancel_running_and_retry_patch(self):
        async def fake(role,prompt):await asyncio.sleep(5)
        self.m.dev_jobs.ask=fake;id=self.post('jobs',self.direct())['id'];end=time.monotonic()+2
        while time.monotonic()<end and not self.get('jobs/'+id)['steps']:time.sleep(.02)
        self.c.delete('/api/v1/dev/jobs/'+id).raise_for_status();self.assertEqual(self.wait('jobs/'+id)['status'],'cancelled')
        r=self.post('jobs/'+id+'/retry',{'mode':'patch','patches':self.patch_request()['patches']});self.assertEqual(self.wait('jobs/'+r['id'])['status'],'needs_review')
    def test_workflow_fallback_chain(self):
        self.m.dev_jobs.ask=AsyncMock(return_value='bad json')
        step=self.direct();step['fallback']={'mode':'patch','patches':self.patch_request()['patches']};second=self.patch_request('return 2','return 3')
        w=self.post('workflows',{'title':'Two-stage chain','steps':[step,second]})['id'];r=self.wait('workflows/'+w,timeout=15);self.assertEqual(r['status'],'completed',r);self.assertEqual(r['completed_steps'],2);self.assertEqual(len(r['state']['stages'][0]['attempts']),2);self.assertTrue(r['state']['stages'][0]['fallback_used']);self.assertIn('+    return 3',self.get('jobs/'+r['final_candidate_job_id']+'/diff')['text']);self.assertIn('return 1',(self.base/'sample.py').read_text())
    def test_workflow_blocks_without_fallback(self):
        self.m.dev_jobs.ask=AsyncMock(return_value='bad json');w=self.post('workflows',{'title':'Fail','steps':[self.direct(),self.patch_request('return 2','return 3')]})['id'];r=self.wait('workflows/'+w);self.assertEqual(r['status'],'blocked',r);self.assertEqual(r['state']['stages'][1]['status'],'pending');self.assertEqual(r['completed_steps'],0)
    def test_mcp_discovery_and_call(self):
        def rpc(method,params):return self.c.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':method,'params':params}).json()['result']
        names={t['name'] for t in rpc('tools/list',{})['tools']};self.assertTrue({'get_development_events','list_development_jobs','get_development_workflow','benchmark_vram','get_vram_policy','read_candidate_source'}<=names)
        response=rpc('tools/call',{'name':'submit_development_job','arguments':self.patch_request()});self.assertFalse(response['isError'],response);id=json.loads(response['content'][0]['text'])['id'];self.assertEqual(self.wait('jobs/'+id)['status'],'needs_review');self.assertEqual(self.get('jobs?q=Change')[0]['id'],id)
    def test_legacy_transport_ab(self):
        import httpx
        self.m.CONFIG.update(ide_transport='ollama_openai',ide_legacy_context=4096)
        requests=[]
        def upstream(req):
            requests.append(req.url.path)
            if req.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})  # make_room checks the other Ollama server
            body=json.loads(req.content)
            if req.url.path=='/api/show':return httpx.Response(200,json={'parameters':'num_ctx 4096\n'})
            self.assertEqual(req.url.path,'/v1/chat/completions');self.assertEqual(body['max_tokens'],256)
            if body['stream']:
                parts=[{'choices':[{'index':0,'delta':{'role':'assistant'},'finish_reason':None}]},{'choices':[{'index':0,'delta':{'content':'ok'},'finish_reason':None}]},{'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}]
                return httpx.Response(200,text=''.join('data: '+json.dumps(p)+'\n\n' for p in parts)+'data: [DONE]\n\n')
            return httpx.Response(200,json={'choices':[{'index':0,'message':{'role':'assistant','content':'ok'},'finish_reason':'stop'}]})
        self.m.ide_client=lambda:httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        id=self.c.post('/api/chats',json={}).json()['id'];url='/ide/'+id+'/v1/chat/completions'
        for stream in (False,True):
            r=self.c.post(url,json={'model':'qwen','messages':[{'role':'user','content':'test'}],'max_tokens':256,'stream':stream});r.raise_for_status();self.assertIn('ok',r.text);self.assertEqual(r.headers['X-LocalAI-IDE-Transport'],'ollama_openai')
        self.assertEqual(requests,['/api/ps','/api/show','/v1/chat/completions']*2)
        self.m.CONFIG['ide_legacy_context']=16384;r=self.c.post(url,json={'model':'qwen','messages':[{'role':'user','content':'test'}],'max_tokens':256});self.assertEqual(r.status_code,502);self.assertIn('required fixed context',r.text)
    def test_workflow_resume_after_block(self):
        self.m.dev_jobs.ask=AsyncMock(return_value='bad json');w=self.post('workflows',{'title':'Resume','steps':[self.direct()]})['id'];r=self.wait('workflows/'+w);self.assertEqual(r['status'],'blocked');old=r['state']['stages'][0]['attempts'][0]['id']
        self.m.dev_jobs.ask=AsyncMock(return_value=json.dumps({'edits':[{'old':'return 1','new':'return 2'}]}));self.post('workflows/'+w+'/resume',{});r=self.wait('workflows/'+w);self.assertEqual(r['status'],'completed',r);self.assertEqual(r['state']['stages'][0]['attempts'][0]['id'],old);self.assertEqual(len(r['state']['stages'][0]['attempts']),2)
    def test_patch_scope_and_auth(self):
        p=self.patch_request();p['patches']['other.py']={'content':'x=1'};self.assertEqual(self.c.post('/api/v1/dev/jobs',json=p).status_code,400)
        self.m.CONFIG['development']['allow_supervisor_patch']=False;self.assertEqual(self.c.post('/api/v1/dev/jobs',json=self.patch_request()).status_code,400)
        self.c.headers['Authorization']='Bearer wrong';self.assertEqual(self.c.get('/api/v1/dev/jobs').status_code,401);self.assertEqual(self.c.get('/api/v1/dev/health').status_code,401)
    def test_only_real_regression_tests_are_protected(self):
        for name in ('tools/test_helper.py','tests/test_x.py','test_root.py'):
            (self.base/name).parent.mkdir(exist_ok=True);(self.base/name).write_text('def value():\n    return 1\n',encoding='utf-8')
        self.m.CONFIG['development']['allow_existing_test_edits']=False
        for name in ('tests/test_x.py','test_root.py'):
            r=self.c.post('/api/v1/dev/jobs',json=self.direct(files=[name]));self.assertEqual(r.status_code,400,name);self.assertIn('protected',r.text)
        id=self.post('jobs',self.direct(files=['tools/test_helper.py']))['id'];self.assertEqual(self.wait('jobs/'+id)['status'],'needs_review')
    def test_health_reports_host_test_execution(self):
        from unittest import mock
        dev=self.m.CONFIG['development']
        with mock.patch.dict('os.environ',{'LOCALAI_ENABLE_UNSANDBOXED_TESTS':'1'}):
            dev['allow_host_test_execution']=False;self.assertFalse(self.c.get('/api/v1/dev/health').json()['host_test_execution_enabled'])
            dev['allow_host_test_execution']=True;self.assertTrue(self.c.get('/api/v1/dev/health').json()['host_test_execution_enabled'])
        with mock.patch.dict('os.environ',{'LOCALAI_ENABLE_UNSANDBOXED_TESTS':''}):
            self.assertFalse(self.c.get('/api/v1/dev/health').json()['host_test_execution_enabled'])

class TestPolicyAndRecovery(unittest.TestCase):
    def test_verified_context_selection(self):
        now=1000000;env={'model_digest':'abc','gpu_uuid':'gpu1','driver':'123'}
        def record(ctx,**kw):return {'probe_kind':'full_context_validation','model':'qwen','environment':env,'environment_verified':True,'num_ctx':ctx,'measured_at':now-100,'status':'pass','prompt_tokens':int(ctx*.85),'generation_tokens':int(ctx*.10),'sampled_min_free_mib':300,'generation_tps':5,**kw}
        params={'model':'qwen','digest':'abc','gpu_uuid':'gpu1','driver':'123','now':now,'manual_cap':32768,'min_generation_tps':2}
        r=[record(8192),record(16384),record(32768,probe_kind='short_generation_not_full_context_validation')];self.assertEqual(select_verified_context(r,**params),16384)
        r.append(record(16384,measured_at=now-10,status='fail'));self.assertEqual(select_verified_context(r,**params),8192)
        self.assertIsNone(select_verified_context(r,**{**params,'driver':'456'}));self.assertIsNone(select_verified_context([record(8192,prompt_tokens=2)],**params));self.assertIsNone(select_verified_context([record(8192,sampled_min_free_mib=10)],**params));self.assertIsNone(select_verified_context([record(8192,measured_at=1)],**{**params,'max_age_seconds':30}));self.assertIsNone(select_verified_context([record(8192,generation_tps=1)],**params))
    def test_context_retry_and_limits(self):
        cfg={'num_ctx':4096,'max_context':16384,'models':{'qwen':'qwen'},'thinking_models':['qwen']};r=SimpleNamespace(thinking=None,thinking_budget=None,answer_budget=None,num_ctx=None)
        cost=lambda *a:{'messages':2514,'tools':0,'schema':0,'images':0}
        p=plan(cfg,'qwen',[],'specialist',r,cost,attempt=1);self.assertLessEqual(p['input_estimate']+p['options']['num_predict']+p['margin'],16384);self.assertEqual(p['options']['num_ctx'],16384)
        cfg['_runtime_vram_policy']={'limits':{'qwen':8192},'expires':time.time()+60};self.assertEqual(ceiling(cfg,'qwen'),8192);cfg['_runtime_vram_policy']['expires']=time.time()-1;self.assertEqual(ceiling(cfg,'qwen'),16384)
    def test_restart_marks_jobs_interrupted(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);db=lambda:open_db(base);cfg={'development':{}}
            j=Jobs(db,base,cfg,None)
            with closing(db()) as c:
                c.execute('INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)',('old','running','code','{"goal":"old"}',None,None,time.time(),time.time()));c.execute('INSERT INTO agent_steps(job_id,role,status,elapsed,created) VALUES (?,?,?,?,?)',('old','code','running',0,time.time()));c.commit()
            j=Jobs(db,base,cfg,None);r=j.get('old');self.assertEqual(r['status'],'interrupted');self.assertEqual(r['steps'][0]['status'],'interrupted');self.assertIn('retry',r['next_action'])
    def test_redaction_and_bounded_events(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);db=lambda:open_db(base);e=Events(db,{'development':{'log_model_text':True}},base);t=Trace(e,'j','code');t.model_start('mellum','m',[{'content':'Bearer abcdefghijk'}],False);t.frame({'message':{'content':'あ'*15000,'thinking':'い'*15000},'done':True,'eval_duration':None});page=e.page('j');self.assertNotIn('abcdefghijk',json.dumps(page));out=[x for x in page['events'] if x['kind']=='model_output'][-1]['payload'];self.assertEqual(out['answer']['chars'],15000);self.assertTrue(out['answer']['truncated']);self.assertTrue(out['thinking']['truncated'])
            self.assertEqual(e.page('j',after=page['next_after'])['events'],[])
    def test_upgrade_preserves_live_settings(self):
        from upgrade073 import upgrade,digest
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);src=root/'release';dst=root/'installed';src.mkdir();dst.mkdir()
            (src/'app.py').write_text('new');(src/'config.json').write_text(json.dumps({'models':{'qwen':'default'},'development':{'enabled':False,'log_model_text':False}}));(src/'extra.py').write_text('x=1')
            manifest={'version':'0.7.3','files':{n:digest(src/n) for n in ('app.py','config.json','extra.py')}};(src/'RELEASE_MANIFEST.json').write_text(json.dumps(manifest))
            (dst/'app.py').write_text('old');(dst/'config.json').write_text(json.dumps({'models':{'qwen':'custom'},'development':{'enabled':True}}));(dst/'api-key.txt').write_text('test key');(dst/'.venv').mkdir()
            with closing(sqlite3.connect(dst/'chats.sqlite3')) as c:c.execute('CREATE TABLE test(a)');c.execute('INSERT INTO test VALUES (1)');c.commit()
            with patch('upgrade073.stopped'):
                b=upgrade(src,dst,True,True)
            self.assertEqual((dst/'app.py').read_text(),'new');self.assertEqual((b/'app.py').read_text(),'old');self.assertEqual((dst/'api-key.txt').read_text(),'test key');self.assertTrue((dst/'.venv').is_dir())
            cfg=json.loads((dst/'config.json').read_text());self.assertEqual(cfg['models']['qwen'],'custom');self.assertTrue(cfg['development']['enabled']);self.assertTrue(cfg['development']['log_model_text']);self.assertTrue(cfg['development']['allow_supervisor_patch'])
            with closing(sqlite3.connect(b/'chats.sqlite3')) as c:self.assertEqual(c.execute('SELECT a FROM test').fetchone()[0],1)
    def test_windows_guard_time_wait(self):
        from types import SimpleNamespace
        response=SimpleNamespace(returncode=0,stdout='  TCP  127.0.0.1:8765  127.0.0.1:12345  TIME_WAIT  0\n  TCP  127.0.0.1:12345  127.0.0.1:8765  SYN_SENT  99')
        with patch.object(release_guard.os,'name','nt'),patch.object(release_guard.subprocess,'run',return_value=response):release_guard.stopped()
        response.stdout='  TCP  127.0.0.1:8765  0.0.0.0:0  LISTENING  99'
        with patch.object(release_guard.os,'name','nt'),patch.object(release_guard.subprocess,'run',return_value=response),self.assertRaises(RuntimeError):release_guard.stopped()

if __name__=='__main__':unittest.main()
