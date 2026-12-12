import importlib.util,sys,tempfile,shutil,unittest,json,asyncio,sqlite3
from contextlib import closing
from pathlib import Path
from fastapi.testclient import TestClient

class TestV061(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.base=Path(self.tmp.name)
        for name in ('app.py','config.json'):shutil.copy(Path(__file__).parents[1]/name,self.base/name)
        with closing(sqlite3.connect(self.base/'chats.sqlite3')) as db:
            db.execute('CREATE TABLE chats(id TEXT PRIMARY KEY,title TEXT,updated TEXT DEFAULT CURRENT_TIMESTAMP)')
            db.execute('INSERT INTO chats(id,title) VALUES (?,?)',('old','  CLAUDE.md\n\t 設計 "rule"  '))
            db.commit()
        spec=importlib.util.spec_from_file_location('studio_v061_test',self.base/'app.py');self.m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=self.m;spec.loader.exec_module(self.m)
        self.c=TestClient(self.m.app);self.c.__enter__();self.c.headers.update({'Authorization':'Bearer '+self.m.API_KEY})
        self.id=self.c.post('/api/chats',json={}).json()['id'];self.url=f'/ide/{self.id}/v1/chat/completions';self.calls=[]
    def tearDown(self):self.c.__exit__(None,None,None);self.tmp.cleanup()
    def fake(self,kind='text',finish='length'):
        async def infer(h,model,messages,stream=False,**extra):
            self.calls.append(extra['options']['num_predict'])
            msg={'text':{'content':'partial'},'thinking':{'thinking':'thinking only'},'tool':{'tool_calls':[{'function':{'name':'read_file','arguments':'{"path":'}}]}}[kind]
            yield {'message':msg,'done':False};yield {'done':True,'done_reason':finish}
        self.m.infer=infer
    def body(self,**kw):return {'model':'qwen','messages':[{'role':'user','content':'test'}],'max_tokens':256,**kw}
    def test_ide_length(self):
        self.fake()
        for stream in (False,True):
            r=self.c.post(self.url,json=self.body(stream=stream,reasoning_effort='high',localai={'answer_budget':4096}));self.assertEqual(r.status_code,200,r.text)
            if stream:
                self.assertIn('data: [DONE]',r.text);self.assertIn('"finish_reason": "length"',r.text);self.assertIn('partial',r.text)
            else:
                c=r.json()['choices'][0];self.assertEqual(c['finish_reason'],'length');self.assertEqual(c['message']['content'],'partial')
        self.assertEqual(self.calls,[256,256])
    def test_thinking_only(self):
        self.fake('thinking')
        for url in (self.url,'/v1/chat/completions'):
            r=self.c.post(url,json=self.body(reasoning_effort='high'));self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['choices'][0]['finish_reason'],'length');self.assertFalse(r.json()['choices'][0]['message']['content'])
        self.assertEqual(self.calls,[256,256])
    def test_partial_tool(self):
        self.fake('tool');tools=[{'type':'function','function':{'name':'read_file','parameters':{'type':'object'}}}]
        for stream in (False,True):
            r=self.c.post(self.url,json=self.body(tools=tools,stream=stream));self.assertEqual(r.status_code,200,r.text);self.assertNotIn('tool_calls',r.text);self.assertIn('length',r.text)
        self.fake('tool','stop');self.assertEqual(self.c.post(self.url,json=self.body(tools=tools)).status_code,502)
    def test_rest_and_web(self):
        self.fake()
        for stream in (False,True):
            r=self.c.post('/v1/chat/completions',json=self.body(stream=stream));self.assertEqual(r.status_code,200,r.text);self.assertIn('length',r.text);self.assertIn('partial',r.text)
        r=self.c.post('/api/chat',json={'chat_id':self.id,'mode':'normal','text':'  hello\n\t world  '});self.assertIn('"finish_reason": "length"',r.text);self.assertIn('warning',r.text)
        self.assertEqual(next(x['title'] for x in self.c.get('/api/chats').json() if x['id']==self.id),'hello world')
        self.assertIn('回答未完了',self.c.get('/api/chats/'+self.id).json()[-1]['content'])
    def test_web_thinking_is_live_and_separate_from_history(self):
        async def infer(*args,**kwargs):
            yield {'message':{'thinking':'first '}}
            yield {'message':{'thinking':'second','content':'answer'}}
            yield {'done':True,'done_reason':'stop'}
        self.m.infer=infer
        response=self.c.post('/api/chat',json={'chat_id':self.id,'mode':'review','text':'question'})
        frames=[json.loads(line) for line in response.text.splitlines()]
        thoughts=[f for f in frames if f['type']=='thinking']
        self.assertEqual([f['stage'] for f in thoughts],['一次検討']*2+['専門処理']*2+['最終回答']*2)
        self.assertEqual([f['text'] for f in thoughts],['first ','second']*3)
        self.assertEqual([f['text'] for f in frames if f['type']=='token'],['answer'])
        self.assertEqual(frames[-1]['type'],'done')
        self.assertEqual(self.c.get('/api/chats/'+self.id).json()[-1]['content'],'answer')
    def test_title(self):
        self.assertEqual(self.c.get('/api/chats/old/ide').json()['title'],'CLAUDE.md 設計 "rule"')
        self.c.patch('/api/chats/'+self.id,json={'title':'  new\n title\t"ok"  ','project_id':None}).raise_for_status()
        self.assertEqual(self.c.get('/api/chats/'+self.id+'/ide').json()['title'],'new title "ok"')
        self.assertEqual(self.m.normalize_chat_title('a'*50,36),'a'*36)

    def test_history_pages_and_saved_ids(self):
        url=f'/api/chats/{self.id}/messages'
        self.assertEqual(self.c.get(url).json(),{'messages':[],'older':None,'newer':None})
        with closing(self.m.db()) as db:
            for i in range(25):
                for role in ('user','assistant'):
                    db.execute('INSERT INTO messages(chat_id,role,content) VALUES (?,?,?)',(self.id,role,str(i)))
                db.execute("INSERT INTO messages(chat_id,role,content) VALUES ('old','user','other')")
            db.commit()
        latest=self.c.get(url).json()
        self.assertEqual(len(latest['messages']),20)
        self.assertIsNone(latest['newer'])
        middle=self.c.get(url,params={'before':latest['older']}).json()
        first=self.c.get(url,params={'before':middle['older']}).json()
        self.assertIsNone(first['older'])
        self.assertEqual(self.c.get(url,params={'after':first['newer']}).json(),middle)
        self.assertEqual(self.c.get(url,params={'after':middle['newer']}).json(),latest)
        all_messages=self.c.get(f'/api/chats/{self.id}').json()
        self.assertEqual([m['id'] for p in (first,middle,latest) for m in p['messages']],[m['id'] for m in all_messages])
        self.assertEqual(len(all_messages),50)
        self.fake('text','stop')
        frames=self.c.post('/api/chat',json={'chat_id':self.id,'mode':'qwen','text':'next'}).text.splitlines()
        done=json.loads(frames[-1])
        saved=self.c.get(url).json()['messages'][-2:]
        self.assertEqual([m['id'] for m in saved],[done['user_id'],done['assistant_id']])
    def test_internal_strict(self):
        self.fake()
        async def go():return await self.m.complete(None,'qwen',[{'role':'user','content':'test'}],stage='summary',request=self.m.Policy(auto_retry=False))
        with self.assertRaises(self.m.Incomplete):asyncio.run(go())
    def test_missing_done(self):
        async def fake(*args,**kw):yield {'message':{'content':'partial'},'done':False}
        self.m.infer=fake
        self.assertEqual(self.c.post(self.url,json=self.body()).status_code,502)
