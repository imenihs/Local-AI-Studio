import unittest, tempfile, shutil, importlib.util, sys, sqlite3, json, time
from contextlib import closing
from pathlib import Path
from fastapi.testclient import TestClient
class TestStudio(unittest.TestCase):
    def test_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); src=Path(__file__).parents[1]
            for n in ('app.py','config.json'):shutil.copy(src/n,base/n)
            with closing(sqlite3.connect(base/'chats.sqlite3')) as c:
                c.executescript("CREATE TABLE chats(id TEXT PRIMARY KEY,title TEXT,updated TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE messages(id INTEGER PRIMARY KEY,chat_id TEXT,role TEXT,content TEXT); INSERT INTO chats(id,title) VALUES ('old','旧履歴'); INSERT INTO messages(chat_id,role,content) VALUES ('old','user','旧データ');")
            spec=importlib.util.spec_from_file_location('studio_test',base/'app.py');m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m)
            seen=[]
            async def fake(h,model,messages,stream=False,**extra):
                seen.append((model,messages)); content='{"mode":"normal"}' if 'format' in extra else 'test answer';yield {'message':{'content':content},'done':True,'eval_count':2,'eval_duration':1000000000}
            m.infer=fake
            with TestClient(m.app,client=('127.0.0.1',50000)) as c:
                self.assertEqual(c.get('/api/chats').status_code,401);c.headers.update({'Authorization':'Bearer '+m.API_KEY})
                self.assertEqual(c.get('/api/chats/old').json()[0]['content'],'旧データ')
                project=c.post('/api/projects',json={'name':'A','rules':'PROJECT_RULE'}).json()['id']; other=c.post('/api/projects',json={'name':'B'}).json()['id']
                c.patch('/api/chats/old',json={'title':'old','project_id':project}).raise_for_status()
                target=c.post('/api/chats',json={'project_id':project}).json()['id']; unrelated=c.post('/api/chats',json={'project_id':other}).json()['id']
                self.assertEqual(c.put(f'/api/chats/{target}/links',json={'source_ids':[unrelated]}).status_code,400)
                c.put(f'/api/chats/{target}/links',json={'source_ids':['old']}).raise_for_status();c.put('/api/settings/rules',json={'rules':'GLOBAL_RULE'}).raise_for_status()
                r=c.post('/api/chat',json={'chat_id':target,'text':'question','mode':'review'});self.assertIn('"type": "done"',r.text);self.assertEqual([x[0] for x in seen],['qwen','gemma','qwen']); self.assertTrue(all('GLOBAL_RULE' in x[1][0]['content'] and 'PROJECT_RULE' in x[1][0]['content'] and '旧データ' in x[1][0]['content'] for x in seen)); self.assertEqual(len(c.get(f'/api/chats/{target}').json()),2)
                p={'model':'normal','messages':[{'role':'user','content':'api'}],'chat_id':target};r=c.post('/v1/chat/completions',json=p);self.assertEqual(r.json()['choices'][0]['message']['content'],'test answer');self.assertEqual(len(c.get(f'/api/chats/{target}').json()),2)
                p['stream']=True;r=c.post('/v1/chat/completions',json=p);self.assertIn('data: [DONE]',r.text);self.assertIn('test answer',r.text)
                self.assertEqual(len(c.get('/v1/models').json()['data']),9)
                p['stream']=False; tid=c.post('/api/v1/tasks',json=p).json()['id']
                for i in range(50):
                    task=c.get('/api/v1/tasks/'+tid).json()
                    if task['status'] not in ('queued','running'):break
                    time.sleep(.02)
                self.assertEqual(task['status'],'completed');self.assertEqual(task['result'],'test answer')
                self.assertFalse(c.get('/api/v1/queue').json()['tasks'])
                c.patch(f'/api/chats/{target}',json={'title':'moved','project_id':other}).raise_for_status();self.assertEqual(c.get(f'/api/chats/{target}/links').json(),[])
                c.delete(f'/api/projects/{other}').raise_for_status();self.assertIsNone(next(x for x in c.get('/api/chats').json() if x['id']==target)['project_id'])
if __name__=='__main__':unittest.main()
