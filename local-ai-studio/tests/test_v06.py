import importlib.util,sys,tempfile,shutil,unittest,json,asyncio
from pathlib import Path
from fastapi.testclient import TestClient
from tests.temp_dir import TempDir

class TestV06(unittest.TestCase):
    def setUp(self):
        self.tmp=TempDir(); base=Path(self.tmp.name)
        for name in ('app.py','config.json'):shutil.copy(Path(__file__).parents[1]/name,base/name)
        spec=importlib.util.spec_from_file_location('studio_v06_test',base/'app.py');self.m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=self.m;spec.loader.exec_module(self.m)
    def tearDown(self):self.tmp.cleanup()
    def test_policy(self):
        m=self.m;msgs=[{'role':'user','content':'test'}]
        self.assertFalse(m.policy_for('qwen',msgs,'route',m.Policy(thinking=True))['think'])
        p=m.policy_for('qwen',msgs,'answer',m.Policy(thinking_budget=6341,answer_budget=2048));self.assertTrue(p['think']);self.assertEqual(p['options']['num_predict'],8389);self.assertEqual(p['options']['num_ctx'],16384)
        with self.assertRaises(ValueError):m.policy_for('qwen',msgs,'answer',m.Policy(num_ctx=4096))
    def test_retry(self):
        m=self.m;calls=[]
        async def fake(h,model,messages,stream,**extra):
            calls.append(extra['options']['num_predict'])
            if len(calls)==1:yield {'message':{'thinking':'thought'},'done':False};yield {'done':True,'done_reason':'length'}
            else:yield {'message':{'content':'OK'},'done':True,'done_reason':'stop'}
        m.infer=fake
        async def go():return [x async for x in m.checked(None,'qwen',[{'role':'user','content':'test'}],request=m.Policy(thinking_budget=100,answer_budget=200))]
        out=asyncio.run(go());self.assertEqual(calls,[300,600]);self.assertTrue(any(x.get('progress')=='thinking' for x in out));self.assertEqual(out[-1]['done_reason'],'stop')
    def test_cloud_permission(self):
        m=self.m;m.CLOUD={'enabled':True};m.CLOUD_KEY='test';m.CLOUD_MODEL='test';sent=[]
        async def fake(messages,policy):sent.extend(messages);yield 'OK'
        m.cloud_stream=fake
        with TestClient(m.app,client=('127.0.0.1',50000)) as c:
            c.headers.update({'Authorization':'Bearer '+m.API_KEY});c.put('/api/settings/rules',json={'rules':'PRIVATE_RULE'}).raise_for_status();id=c.post('/api/chats',json={}).json()['id']
            body={'model':'cloud','messages':[{'role':'user','content':'PUBLIC'}],'chat_id':id}
            self.assertEqual(c.post('/v1/chat/completions',json=body).status_code,502);self.assertEqual(sent,[])
            body['localai']={'allow_cloud':True};c.post('/v1/chat/completions',json=body).raise_for_status();self.assertEqual(sent,[{'role':'user','content':'PUBLIC'}])
            self.assertNotIn('PRIVATE_RULE',str(sent))
