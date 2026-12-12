"""Scoped lexical retrieval and summary access. Injected DB and scope functions."""
import math
from contextlib import closing
from .textutil import terms
def retrieve(p,db,selected,get_chat):
    query=terms(p.text); candidates=[]
    with closing(db()) as c:
        rows,ids=selected(c,p)
        for r in rows:
            if r['kind'] not in ('text','pdf'):continue
            text=c.execute('SELECT extracted FROM attachments WHERE id=?',(r['id'],)).fetchone()[0]
            for i in range(0,len(text),650):
                part=text[i:i+850];t=terms(part)
                score=sum(min(t[k],3)*(1+math.log(1+v)) for k,v in query.items())/math.sqrt(max(1,sum(t.values())))
                explicit=r['id'] in ids
                if score>0 or explicit:candidates.append((score+(2 if explicit else 0),r['name'],i,part))
        if p.chat_id:
            # Search only own chat and explicitly linked chats in the same project.
            ch=get_chat(c,p.chat_id);linked=[r[0] for r in c.execute('SELECT chats.id FROM links JOIN chats ON chats.id=links.source WHERE target=? AND chats.project_id=?',(p.chat_id,ch['project_id']))]
            for cid in [p.chat_id]+linked:
                for row in c.execute('SELECT id,content FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 400',(cid,)):
                    part=row['content'];
                    for i in range(0,min(len(part),30000),650):
                        chunk=part[i:i+850];t=terms(chunk);score=sum(min(t[k],3)*(1+math.log(1+v)) for k,v in query.items())/math.sqrt(max(1,sum(t.values())))
                        if score>0:candidates.append((score,'チャット '+cid[:8]+' / 発言 '+str(row['id']),i,chunk))
    candidates.sort(key=lambda x:x[0],reverse=True)
    result=[];remaining=3000
    for _,name,i,part in candidates[:5]:
        if remaining<150:break
        snippet=f'[出典: {name} / 文字位置 {i}]\n'+part
        result.append(snippet[:remaining]);remaining-=len(result[-1])
    return '\n\n'.join(result)

def summary_text(c,id):
    r=c.execute('SELECT content FROM summaries WHERE chat_id=?',(id,)).fetchone();return r[0] if r else ''
def summary_cursor(c,id):
    r=c.execute('SELECT through_id FROM summaries WHERE chat_id=?',(id,)).fetchone();return r[0] if r else 0
