# 添付資料と関連チャットから、質問に関連する断片を語彙ベースで拾う検索層。
# DBと対象範囲の決定は注入され、ここはスコアリングと出典付き整形に専念する。
"""Scoped lexical retrieval and summary access. Injected DB and scope functions."""
import math
from contextlib import closing
from .textutil import terms

# どの発言より後ろの番号（SQLite の整数の上限）。
LAST=2**63-1
# 資料を重なり付きの小片に割り、語の一致度で順位付けする。明示選択された資料は加点する。
# 検索範囲は自チャットと同一プロジェクト・同一所有者のリンク先に限り、
# 他プロジェクト・他人の内容を混ぜない。owner_scope は所有者分離の
# 判定用で、HTTP 入口から引き継がれた Scope を渡す。
# before を渡すと、このチャットの発言は、それより前だけを探す（後ろは本文で渡る）。
def retrieve(p,db,selected,get_chat,owner_scope=None,before=None):
    query=terms(p.text); candidates=[]
    with closing(db()) as c:
        rows,ids=selected(c,p,owner_scope)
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
            ch=get_chat(c,p.chat_id,owner_scope);linked=[(r[0],f'別のチャット「{r[1]}」（最終更新 {str(r[2])[:10]}）') for r in c.execute('SELECT chats.id,chats.title,chats.updated FROM links JOIN chats ON chats.id=links.source WHERE target=? AND chats.project_id=? AND chats.owner_id IS ?',(p.chat_id,ch['project_id'],ch['owner_id']))]
            for cid,name in [(p.chat_id,'このチャット')]+linked:
                for row in c.execute('SELECT id,role,content FROM messages WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT 400',(cid,min(p.edit_message_id or LAST,before or LAST) if cid==p.chat_id else LAST)):
                    part=row['content'];
                    for i in range(0,min(len(part),30000),650):
                        chunk=part[i:i+850];t=terms(chunk);score=sum(min(t[k],3)*(1+math.log(1+v)) for k,v in query.items())/math.sqrt(max(1,sum(t.values())))
                        if score>0:candidates.append((score,name+'の'+('本人' if row['role']=='user' else 'AI')+'の発言 '+str(row['id']),i,chunk))
    # 上位断片だけを総文字数の上限内で採用し、出典（資料名・文字位置）を付けて返す。
    candidates.sort(key=lambda x:x[0],reverse=True)
    # 別のチャットの断片は後ろにまとめ、ここで話したことと混ぜない（§92）。
    result=[];remaining=3000;other=False
    for _,name,i,part in sorted(candidates[:5],key=lambda x:x[1].startswith('別のチャット')):
        if remaining<150:break
        if not other and name.startswith('別のチャット'):
            other=True;result.append('＜ここからは別のチャットで話したこと。使うときは、そのチャットの名前を書く＞')
        snippet=f'[出典: {name} / 文字位置 {i}]\n'+part
        result.append(snippet[:remaining]);remaining-=len(result[-1])
    return '\n\n'.join(result)

# 要約とその到達位置（カーソル）の取得。無ければ空として扱い、呼び出し側で分岐させる。
def summary_text(c,id):
    r=c.execute('SELECT content FROM summaries WHERE chat_id=?',(id,)).fetchone();return r[0] if r else ''
def summary_cursor(c,id):
    r=c.execute('SELECT through_id FROM summaries WHERE chat_id=?',(id,)).fetchone();return r[0] if r else 0
