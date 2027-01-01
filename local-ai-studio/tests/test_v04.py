import unittest, tempfile, shutil, importlib.util, sys, io, sqlite3
from pathlib import Path
from fastapi.testclient import TestClient
from PIL import Image
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pypdf import PdfWriter
class TestV04(unittest.TestCase):
 def test_features(self):
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp);src=Path(__file__).parents[1]
        for n in ('app.py','config.json'):shutil.copy(src/n,base/n)
        spec=importlib.util.spec_from_file_location('v04_test',base/'app.py');m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m)
        seen=[]
        async def fake(h,model,messages,stream=False,**extra):
            seen.append((model,messages)); text='要約: 確定仕様 100mA' if '会話記録の要約担当' in messages[0]['content'] else 'test answer';yield {'message':{'content':text},'done':True}
        m.infer=fake
        with TestClient(m.app) as c:
            c.headers.update({'Authorization':'Bearer '+m.API_KEY})
            p=c.post('/api/projects',json={'name':'A'}).json()['id'];q=c.post('/api/projects',json={'name':'B'}).json()['id'];a=c.post('/api/chats',json={'project_id':p}).json()['id'];b=c.post('/api/chats',json={'project_id':p}).json()['id'];z=c.post('/api/chats',json={'project_id':q}).json()['id']
            def upload(id,name,body,scope='chat'):
                r=c.post(f'/api/chats/{id}/attachments',files={'file':(name,body)},data={'scope':scope});r.raise_for_status();return r.json()
            f=upload(a,'spec.md','電流検出の確定仕様は100mA UNIQUE_SENSE'.encode(),'project');aid=f['id'];self.assertEqual(len(c.get(f'/api/chats/{b}/attachments').json()),1);self.assertEqual(c.get(f'/api/chats/{z}/attachments').json(),[])
            self.assertEqual(c.post('/api/chat',json={'chat_id':z,'text':'電流検出','attachment_ids':[aid]}).status_code,400)
            r=c.post('/api/chat',json={'chat_id':b,'text':'電流検出の仕様は？','mode':'normal','attachment_ids':[aid]});self.assertIn('"type": "done"',r.text);self.assertIn('UNIQUE_SENSE',seen[-1][1][-1]['content']);self.assertEqual(c.get(f'/api/chats/{b}').json()[0]['attachments'][0]['id'],aid)
            for i in range(3):c.post('/api/chat',json={'chat_id':b,'text':f'質問 {i}','mode':'normal'}).raise_for_status()
            # 直近の発言は本文で渡すので、8発言では自動の要約を作らない（§125）。手動の更新は全部をまとめる。
            self.assertEqual(c.get(f'/api/chats/{b}/summary').json()['content'],'');c.post(f'/api/chats/{b}/summary').raise_for_status()
            summary=c.get(f'/api/chats/{b}/summary').json();self.assertIn('100mA',summary['content']);self.assertGreater(summary['through_id'],0);self.assertEqual(len(c.get(f'/api/chats/{b}').json()),8)
            c.put(f'/api/chats/{b}/summary',json={'rules':'EDITED_MEMORY'}).raise_for_status();c.put(f'/api/chats/{a}/links',json={'source_ids':[b]}).raise_for_status();c.post('/api/chat',json={'chat_id':a,'text':'仕様確認','mode':'normal'}).raise_for_status();self.assertIn('EDITED_MEMORY',seen[-1][1][0]['content'])
            image=io.BytesIO();Image.new('RGB',(50,50),'white').save(image,'PNG');pic=upload(a,'diagram.png',image.getvalue());r=c.post('/api/chat',json={'chat_id':a,'text':'回路図を見て','mode':'normal','attachment_ids':[pic['id']]});self.assertIn('"type": "done"',r.text);self.assertTrue(seen[-1][1][-1]['images']);self.assertEqual(c.get(f'/api/chats/{a}/attachments/{pic["id"]}/download').status_code,200)
            doc=Document();doc.add_paragraph('DOCX test');buf=io.BytesIO();doc.save(buf);self.assertGreater(upload(a,'a.docx',buf.getvalue())['indexed_chars'],0)
            w=Workbook();w.active['A1']='XLSX test';buf=io.BytesIO();w.save(buf);self.assertGreater(upload(a,'a.xlsx',buf.getvalue())['indexed_chars'],0)
            ppt=Presentation();sl=ppt.slides.add_slide(ppt.slide_layouts[0]);sl.shapes.title.text='PPTX test';buf=io.BytesIO();ppt.save(buf);self.assertGreater(upload(a,'a.pptx',buf.getvalue())['indexed_chars'],0)
            w=PdfWriter();w.add_blank_page(width=300,height=200);buf=io.BytesIO();w.write(buf);pdf=upload(a,'a.pdf',buf.getvalue());self.assertEqual(pdf['kind'],'pdf');r=c.post(f'/api/chats/{a}/attachments/{pdf["id"]}/page-image',json={'page':1});r.raise_for_status();self.assertEqual(r.json()['kind'],'image')
            r=c.post('/api/render',json={'text':'# heading\n\n<script>alert(1)</script>\n\n```c\nint x=1;\n```\n\n$V=IR$ and \\(\\frac{a}{b}\\)'}).json()['html'];self.assertIn('<h3>heading</h3>',r);self.assertNotIn('<script>',r);self.assertIn('class="kt"',r);self.assertIn('\\frac',r)
            c.post('/v1/chat/completions',json={'model':'normal','chat_id':a,'persist':True,'messages':[{'role':'user','content':'api test'}]}).raise_for_status();self.assertTrue(any(x['content']=='api test' for x in c.get(f'/api/chats/{a}').json()))
            c.patch(f'/api/chats/{a}',json={'title':'moved','project_id':q}).raise_for_status();self.assertEqual(c.get(f'/api/chats/{z}/attachments').json(),[]);self.assertEqual(c.get(f'/api/chats/{b}/attachments').json(),[])
            c.delete(f'/api/chats/{a}').raise_for_status();self.assertEqual(c.get(f'/api/chats/{a}/summary').status_code,404)
if __name__=='__main__':unittest.main()
