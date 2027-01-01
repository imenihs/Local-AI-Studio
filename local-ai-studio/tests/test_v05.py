import importlib.util, json, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient

class TestV05(unittest.TestCase):
    def test_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);src=Path(__file__).parents[1]
            for name in ('app.py','config.json'):shutil.copy(src/name,base/name)
            spec=importlib.util.spec_from_file_location('studio_v05_test',base/'app.py');m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m)
            requests=[]
            def upstream(req):
                body=json.loads(req.content);requests.append(body)
                assert req.url.path=='/api/chat'
                tool_round=bool(body.get('tools') and body['messages'][-1]['role']!='tool')
                msg={'role':'assistant','content':'' if tool_round else 'result'}
                if tool_round:msg['tool_calls']=[{'function':{'name':'read_file','arguments':{'path':'main.c'}}}]
                chunks=[{'message':msg,'done':False},{'message':{},'done':True,'done_reason':'stop'}]
                return httpx.Response(200,text=''.join(json.dumps(c)+'\n' for c in chunks))
            m.ide_client=lambda:httpx.AsyncClient(transport=httpx.MockTransport(upstream))
            original=m.infer
            async def fake(h,model,messages,stream=False,**extra):
                if 'IDEが提供するツール' in messages[0]['content']:
                    async for d in original(h,model,messages,stream,**extra):yield d
                else:yield {'message':{'content':'SUMMARY_OK' if '会話記録の要約担当' in messages[0]['content'] else 'team reply'},'done':True,'done_reason':'stop'}
            m.infer=fake
            with TestClient(m.app,client=('127.0.0.1',50000)) as c:
                self.assertEqual(c.get('/ide/any/v1/models').status_code,401)
                c.headers.update({'Authorization':'Bearer '+m.API_KEY})
                proj=c.post('/api/projects',json={'name':'A','rules':'PROJECT_A'}).json()['id'];other=c.post('/api/projects',json={'name':'B','rules':'PRIVATE_B'}).json()['id']
                a=c.post('/api/chats',json={'project_id':proj}).json()['id'];b=c.post('/api/chats',json={'project_id':proj}).json()['id'];z=c.post('/api/chats',json={'project_id':other}).json()['id']
                c.put('/api/settings/rules',json={'rules':'GLOBAL'}).raise_for_status()
                c.put(f'/api/chats/{b}/summary',json={'rules':'LINKED_MEMORY'}).raise_for_status()
                c.put(f'/api/chats/{a}/links',json={'source_ids':[b]}).raise_for_status()
                c.post(f'/api/chats/{b}/attachments',files={'file':('spec.md',b'current sensor 100mA')},data={'scope':'project'}).raise_for_status()
                c.post(f'/api/chats/{z}/attachments',files={'file':('secret.md',b'current sensor PRIVATE_B')},data={'scope':'project'}).raise_for_status()
                base=f'/ide/{a}/v1';url=base+'/chat/completions'
                self.assertEqual(c.get(base+'/models').status_code,200);self.assertEqual(c.get('/ide/nonexistent/v1/models').status_code,404)
                self.assertFalse(c.get(f'/api/chats/{a}/ide').json()['record'])
                body={'model':'qwen','messages':[{'role':'system','content':'IDE instruction'},{'role':'user','content':'current sensor'}],'max_tokens':400}
                self.assertEqual(c.post(url,json=body).json()['choices'][0]['message']['content'],'result')
                sent=requests[-1];self.assertEqual(sent['model'],m.MODELS['qwen']);self.assertEqual(sent['options']['num_predict'],400);self.assertEqual(sent['think'],False);self.assertEqual(sent['messages'][1:-1],body['messages'][:-1])
                # 規則は指示文、参考情報は質問の前に入る（§127）。質問の文は変えない。
                sysmsg=sent['messages'][0]['content'];asked=sent['messages'][-1]['content'];self.assertIn('GLOBAL',sysmsg);self.assertIn('PROJECT_A',sysmsg);self.assertIn('LINKED_MEMORY',asked);self.assertIn('100mA',asked);self.assertTrue(asked.endswith('current sensor'));self.assertNotIn('PRIVATE_B',sysmsg+asked)
                self.assertEqual(c.get(f'/api/chats/{a}').json(),[])
                c.put(f'/api/chats/{a}/ide',json={'record':True}).raise_for_status()
                tools=[{'type':'function','function':{'name':'read_file','parameters':{'type':'object','properties':{'path':{'type':'string'}}}}}]
                body['tools']=tools;body['stream']=True
                r=c.post(url,json=body);self.assertIn('call_',r.text);self.assertIn('tool_calls',r.text);self.assertIn('data: [DONE]',r.text);self.assertEqual(requests[-1]['tools'],tools);self.assertEqual(c.get(f'/api/chats/{a}').json(),[])
                body['stream']=False;reply=c.post(url,json=body).json()['choices'][0]['message'];body['messages'] += [reply,{'role':'tool','tool_call_id':reply['tool_calls'][0]['id'],'content':'int main(void) {}'}]
                body['stream']=True;r=c.post(url,json=body);self.assertIn('result',r.text);self.assertIn('data: [DONE]',r.text);self.assertEqual(requests[-1]['messages'][-1],{'role':'tool','tool_name':'read_file','content':'int main(void) {}'});self.assertEqual(len(c.get(f'/api/chats/{a}').json()),2)
                c.post(url,json=body).raise_for_status();self.assertEqual(len(c.get(f'/api/chats/{a}').json()),2)
                bad=dict(body,model='mellum');self.assertEqual(c.post(url,json=bad).status_code,400)
                with patch.dict(m.CONFIG, {'max_context': 16384}):
                    bad=dict(body,messages=[{'role':'user','content':'長'*20000}]);self.assertEqual(c.post(url,json=bad).status_code,400)
                bad=dict(body,tool_choice='required');self.assertEqual(c.post(url,json=bad).status_code,400)
                # Text content blocks; structured output and token cap.
                clean={'model':'mellum','messages':[{'role':'user','content':[{'type':'text','text':'C code'}]}],'max_tokens':99999,'response_format':{'type':'json_object'}}
                c.post(url,json=clean).raise_for_status();self.assertTrue(requests[-1]['messages'][-1]['content'].endswith('C code'));self.assertEqual(requests[-1]['options']['num_predict'],m.CONFIG['ide_max_output_tokens']);self.assertEqual(requests[-1]['format'],'json')
                c.put(f'/api/chats/{a}/ide',json={'record':False}).raise_for_status()
                r=c.post(url,json={'model':'code','messages':[{'role':'user','content':'small code'}]});r.raise_for_status();self.assertIn('team reply',r.json()['choices'][0]['message']['content'])
                c.post(f'/api/chats/{a}/summary').raise_for_status();self.assertIn('SUMMARY_OK',c.get(f'/api/chats/{a}/summary').json()['content'])
                c.delete(f'/api/chats/{a}').raise_for_status();self.assertEqual(c.get(base+'/models').status_code,404)

if __name__=='__main__':unittest.main()
