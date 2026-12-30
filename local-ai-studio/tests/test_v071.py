"""Tests use fake model outputs; no GPU or network calls."""
import asyncio, importlib.util, json, os, shutil, sqlite3, tempfile, time, unittest, sys
from pathlib import Path
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient
from tests.temp_dir import TempDir
from studio.delegation import apply_edits,model_for
from studio.jobs import safe_name
from studio.verification import verify_text
from studio.test_runner import run_regressions
import release_guard

class TestV071(unittest.TestCase):
    def setUp(self):
        self.tmp=TempDir();self.base=Path(self.tmp.name);src=Path(__file__).parents[1]
        for f in ('app.py','config.json'):shutil.copy2(src/f,self.base/f)
        self.source=self.base/'sample.py';self.source.write_text('def value():\n    return 1\n',encoding='utf-8')
        spec=importlib.util.spec_from_file_location('v071_test_'+str(time.time_ns()),self.base/'app.py');self.m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=self.m;spec.loader.exec_module(self.m)
        self.m.CONFIG['development']['enabled']=True;self.m.CONFIG['development']['allow_source_read']=True
        self.c=TestClient(self.m.app);self.c.__enter__();self.c.headers.update({'Authorization':'Bearer '+self.m.API_KEY})
        self.calls=[]
        async def fake(role,prompt):
            self.calls.append(role)
            if role=='code':
                if '対象新規ファイル:' in prompt:return json.dumps({'content':'def extra():\n    return 3\n'})
                return json.dumps({'edits':[{'old':'return 1','new':'return 2'}]})
            return 'plan/review'
        self.m.dev_jobs.ask=fake
    def tearDown(self):self.c.__exit__(None,None,None);self.tmp.cleanup()
    def rpc(self,method,params=None):
        r=self.c.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':method,'params':params or {}});r.raise_for_status();return r.json()
    def submit(self,**kw):
        p={'goal':'Update value','files':['sample.py'],**kw};r=self.c.post('/api/v1/dev/jobs',json=p);r.raise_for_status();return r.json()['id']
    def wait(self,id):
        for _ in range(200):
            r=self.c.get('/api/v1/dev/jobs/'+id).json()
            if r['status'] not in ('queued','running'):return r
            time.sleep(.01)
        self.fail('job timed out')
    def test_job_isolated_and_roles(self):
        id=self.submit(new_files=['extra.py']);r=self.wait(id);self.assertEqual(r['status'],'needs_review',r)
        self.assertEqual(self.calls,['planning','test_design','code','code','review']);candidate=Path(r['result']['candidate'])
        self.assertIn('return 1',self.source.read_text());self.assertFalse((self.base/'extra.py').exists());self.assertIn('return 2',(candidate/'sample.py').read_text());self.assertIn('return 3',(candidate/'extra.py').read_text())
        self.assertEqual(r['result']['verification']['status'],'partial');self.assertEqual(r['result']['verification']['regressions']['status'],'skipped');self.assertFalse((candidate/'api-key.txt').exists());self.assertFalse((candidate/'chats.sqlite3').exists())
        self.assertIn('return 2',self.c.get(f'/api/v1/dev/jobs/{id}/diff').json()['text']);self.assertEqual(len(r['steps']),5)
    def test_mcp_auth_and_scoped_read(self):
        self.assertEqual(self.rpc('initialize',{'protocolVersion':'2025-06-18'})['result']['protocolVersion'],'2025-06-18');self.assertIn('submit_development_job',[t['name'] for t in self.rpc('tools/list')['result']['tools']]);r=self.rpc('tools/call',{'name':'read_workspace_source','arguments':{'file':'sample.py','start':1,'end':2}});self.assertIn('return 1',r['result']['content'][0]['text']);self.assertFalse(r['result']['isError'])
        self.m.CONFIG['development']['allow_source_read']=False;self.assertTrue(self.rpc('tools/call',{'name':'read_workspace_source','arguments':{'file':'sample.py'}})['result']['isError'])
        with patch.dict(os.environ,{'LOCALAI_MCP_API_KEY':'only-mcp'}):
            self.c.headers['Authorization']='Bearer only-mcp';self.assertEqual(self.c.get('/api/chats').status_code,401);self.assertEqual(self.c.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':'ping'}).status_code,200)
        self.c.headers['Authorization']='Bearer wrong';self.assertEqual(self.c.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':'ping'}).status_code,401)
    def test_paths_and_enabled(self):
        for name in ('../outside.py','C:/foo.py','api-key.txt','config.json','dir/secret.py','.venv/a.py','CON.py','dir /a.py'):
            with self.assertRaises(ValueError):safe_name(name)
        self.assertEqual(self.c.post('/api/v1/dev/jobs',json={'goal':'x','files':['config.json']}).status_code,400)
        self.m.CONFIG['development']['enabled']=False;self.assertEqual(self.c.post('/api/v1/dev/jobs',json={'goal':'x','files':['sample.py']}).status_code,400)
    def test_static_retry_and_no_false_pass(self):
        count=0
        async def fake(role,prompt):
            nonlocal count
            if role=='code':
                count+=1;return json.dumps({'edits':[{'old':'return 1','new':'return (' if count==1 else 'return 9'}]})
            return 'plan'
        self.m.dev_jobs.ask=fake;id=self.submit();r=self.wait(id);self.assertEqual(r['status'],'needs_review',r);self.assertEqual(count,2);self.assertIn('return 9',self.c.get(f'/api/v1/dev/jobs/{id}/diff').json()['text']);self.assertEqual(verify_text('x.cs','bad')['status'],'unavailable');self.assertEqual(verify_text('x.py','return (')['status'],'fail')
    def test_cancellation_and_budget(self):
        async def sleepy(role,prompt):await asyncio.sleep(20);return 'x'
        self.m.dev_jobs.ask=sleepy;id=self.submit();self.c.delete('/api/v1/dev/jobs/'+id).raise_for_status();self.assertEqual(self.wait(id)['status'],'cancelled');self.assertIn('return 1',self.source.read_text())
    def test_guard_promote_rollback_and_new_files(self):
        id=self.submit(new_files=['extra.py']);r=self.wait(id);self.assertEqual(r['status'],'needs_review',r)
        with patch('builtins.input',return_value='APPROVE'),patch('builtins.print'),patch.object(release_guard,'stopped'):
            release_guard.approve(self.base,id);release_guard.promote(self.base,id);self.assertIn('return 2',self.source.read_text());self.assertTrue((self.base/'extra.py').exists());release_guard.rollback(self.base,id);self.assertIn('return 1',self.source.read_text());self.assertFalse((self.base/'extra.py').exists())
    def test_guard_reject_modified_candidate(self):
        id=self.submit();r=self.wait(id);self.assertEqual(r['status'],'needs_review',r);(Path(r['result']['candidate'])/'sample.py').write_text('changed')
        with patch('builtins.print'), self.assertRaises(RuntimeError):release_guard.approve(self.base,id)
    def test_vram_limits_and_probe(self):
        self.m.CONFIG['vram_management']['verified_context_limits']={'qwen':8192};self.assertEqual(self.m.context_ceiling('qwen'),8192);self.assertEqual(self.c.post('/api/v1/vram/benchmark',json={'model':'qwen','num_ctx':16384}).status_code,400)
        sample={'gpu':{'used_mib':1000},'loaded_models':[],'errors':[]}
        async def fake(h,model,messages,stream=False,**extra):
            yield {'done':True,'done_reason':'stop','eval_count':10,'eval_duration':1000000000,'prompt_eval_count':8,'prompt_eval_duration':1000000000,'load_duration':1000000000}
        self.m.infer=fake
        with patch('studio.vram.measure',new=AsyncMock(return_value=sample)):
            r=self.c.post('/api/v1/vram/benchmark',json={'model':'qwen','num_ctx':4096});r.raise_for_status();self.assertEqual(r.json()['generation_tps'],10);self.assertEqual(r.json()['sampled_peak_mib'],1000);self.assertIn('not_full_context',r.json()['probe_kind']);self.assertTrue(self.c.get('/api/v1/vram/history').json())
    def test_role_and_exact_edit(self):
        self.assertEqual(model_for('code',self.m.CONFIG),'qwen');self.assertEqual(model_for('design',self.m.CONFIG),'gemma');self.assertEqual(apply_edits('abc',[{'old':'b','new':'d'}]),'adc')
        with self.assertRaises(ValueError):apply_edits('abcabc',[{'old':'abc','new':'d'}])
    def test_regression_execution_requires_opt_in(self):
        with patch.dict(os.environ,{'LOCALAI_ENABLE_UNSANDBOXED_TESTS':'1'}):self.assertEqual(asyncio.run(run_regressions(self.base,self.m.CONFIG))['status'],'skipped')

    def test_functional_repair(self):
        async def fake(role,prompt):
            if role=='planning' and 'テスト失敗ログ' in prompt:return json.dumps({'file':'sample.py','start':1,'end':2,'reason':'bad value'})
            if role=='code':return json.dumps({'edits':[{'old':'return 2' if '失敗ログ（参考情報）' in prompt else 'return 1','new':'return 3' if '失敗ログ（参考情報）' in prompt else 'return 2'}]})
            return 'plan/review'
        self.m.dev_jobs.ask=fake
        with patch('studio.jobs.run_regressions',new=AsyncMock(side_effect=[{'status':'fail','log_tail':'Expected 3'},{'status':'pass','test_count':29}])):
            id=self.submit();r=self.wait(id)
        self.assertEqual(r['status'],'needs_review',r);self.assertEqual(r['result']['verification']['regressions']['status'],'pass');self.assertIn('return 3',self.c.get(f'/api/v1/dev/jobs/{id}/diff').json()['text']);self.assertIn('return 1',self.source.read_text())
