import importlib.util,sys,tempfile,shutil,unittest,json
from pathlib import Path
from fastapi.testclient import TestClient
from tests.temp_dir import TempDir

class TestV062(unittest.TestCase):
    def setUp(self):
        self.tmp=TempDir();base=Path(self.tmp.name)
        for name in ('app.py','config.json'):shutil.copy(Path(__file__).parents[1]/name,base/name)
        spec=importlib.util.spec_from_file_location('studio_v062_test',base/'app.py');self.m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=self.m;spec.loader.exec_module(self.m)
        self.m.CONFIG.update(ide_memory_tokens=0,max_context=32768,model_context_limits={'qwen':32768,'gemma':16384,'mellum':16384})
        self.c=TestClient(self.m.app);self.c.__enter__();self.c.headers.update({'Authorization':'Bearer '+self.m.API_KEY});self.id=self.c.post('/api/chats',json={}).json()['id'];self.url=f'/ide/{self.id}/v1/chat/completions';self.sent=[]
        async def fake(h,model,messages,stream=False,**extra):
            self.sent.append((messages,extra));yield {'message':{'content':'OK'},'done':True,'done_reason':'stop'}
        self.m.infer=fake
        # このPCで今載っているモデルとGPUの空きに、結果を左右させない（§116・§122）。
        async def nothing_loaded(*_args):return None
        self.m.S.SERVERS.loaded_context=nothing_loaded;self.m.S.LAYER_FIT.rule=lambda *_args:None
    def tearDown(self):self.c.__exit__(None,None,None);self.tmp.cleanup()
    def body(self,messages,**kw):return {'model':'qwen','messages':messages,'max_tokens':4096,**kw}
    def read(self,cid,text):
        return [{'role':'assistant','content':None,'tool_calls':[{'id':cid,'type':'function','function':{'name':'read_file','arguments':'{"path":"app.py"}'}}]},{'role':'tool','tool_call_id':cid,'content':text}]
    def test_large_ide_exact_plan(self):
        # Approximate the screenshot's large IDE input, including many line breaks.
        source='def function():\n    return {"value": 123}\n'*982
        msgs=[{'role':'user','content':'Review app.py'}]+self.read('a',source)
        original=self.m.policy_for;calls=[]
        def planner(*a,**kw):
            result=original(*a,**kw);calls.append(result);return result
        self.m.policy_for=planner
        r=self.c.post(self.url,json=self.body(msgs));self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(len(calls),1);self.assertEqual(self.sent[-1][0][-1]['content'],source)
        self.assertEqual(self.sent[-1][1]['options'],calls[0]['options']);self.assertGreater(int(r.headers['X-LocalAI-Context']),4096)
        self.assertEqual(r.headers['X-LocalAI-Compacted-Results'],'0')
    def test_old_read_compaction(self):
        self.m.CONFIG['max_context']=16384
        old='x'*45000;latest='y'*12000
        msgs=[{'role':'user','content':'Review files'}]+self.read('a',old)+self.read('b',latest)
        r=self.c.post(self.url,json=self.body(msgs));self.assertEqual(r.status_code,200,r.text)
        native=self.sent[-1][0];self.assertEqual(r.headers['X-LocalAI-Compacted-Results'],'1');self.assertEqual(native[-1]['content'],latest)
        self.assertIn('省略',native[-3]['content']);self.assertEqual(native[-3]['tool_name'],'read_file');self.assertEqual(native[-4]['tool_calls'][0]['function']['arguments'],{'path':'app.py'});self.assertEqual(msgs[2]['content'],old)
    def test_adaptive_generation(self):
        self.m.CONFIG['max_context']=8192
        msgs=[{'role':'user','content':'a'*15000}]
        r=self.c.post(self.url,json=self.body(msgs));self.assertEqual(r.status_code,200,r.text)
        options=self.sent[-1][1]['options'];self.assertGreaterEqual(options['num_predict'],512);self.assertLess(options['num_predict'],4096);self.assertEqual(options['num_ctx'],8192)
    def test_protected_latest_and_errors(self):
        self.m.CONFIG['max_context']=8192
        msgs=[{'role':'user','content':'read'}]+self.read('a','z'*30000)
        r=self.c.post(self.url,json=self.body(msgs));self.assertEqual(r.status_code,400);self.assertIn('messages=',r.text);self.assertIn('limit=8192',r.text);self.assertEqual(self.sent,[])
        msgs=[{'role':'user','content':'read'}]+self.read('a','Error: '+'z'*30000)+self.read('b','ok')
        r=self.c.post(self.url,json=self.body(msgs));self.assertEqual(r.status_code,400);self.assertEqual(self.sent,[])
    def test_invalid_tool_id_and_schema(self):
        msgs=[{'role':'user','content':'read'}]+self.read('a','ok');msgs[-1]['tool_call_id']='unknown'
        r=self.c.post(self.url,json=self.body(msgs));self.assertEqual(r.status_code,400);self.assertEqual(self.sent,[])
        self.m.CONFIG['max_context']=8192
        r=self.c.post(self.url,json=self.body([{'role':'user','content':'test'}],response_format={'type':'json_schema','json_schema':{'schema':{'description':'x'*30000}}}));self.assertEqual(r.status_code,400);self.assertIn('schema=',r.text)
    def test_per_model_limits_and_stream_headers(self):
        r=self.c.get(f'/api/chats/{self.id}/ide');self.assertEqual(r.json()['model_context_lengths'],{'qwen':32768,'gemma':16384,'mellum':16384})
        r=self.c.post(self.url,json=self.body([{'role':'user','content':'test'}],stream=True,max_tokens=256));self.assertEqual(r.status_code,200);self.assertEqual(r.headers['X-LocalAI-Generation'],'256');self.assertIn('data: [DONE]',r.text)
