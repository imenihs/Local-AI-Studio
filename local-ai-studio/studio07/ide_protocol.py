"""IDE protocol normalization and context cost, independent of FastAPI."""
import re,json
from .textutil import estimate
def ide_latest(messages):
    return next((m['content'] for m in reversed(messages) if m['role']=='user' and isinstance(m.get('content'),str)), '')

def ide_cost(value):
    # Count actual text, not JSON escape sequences (source code contains many newlines).
    # Approximation only; reserve template overhead in context_cost.
    if value is None:return 0
    if isinstance(value,str):return estimate(value)
    if isinstance(value,list):return 2+sum(ide_cost(v)+1 for v in value)
    if isinstance(value,dict):return 2+sum(estimate(str(k))+ide_cost(v)+2 for k,v in value.items())
    return estimate(str(value))

def context_cost(messages,tools=None,format_schema=None):
    return {'messages':sum(ide_cost({k:v for k,v in m.items() if k!='images'})+12 for m in messages)+32,
            'tools':ide_cost(tools) if tools else 0,'schema':ide_cost(format_schema),
            'images':sum(2048*len(m.get('images',[])) for m in messages)}

def native_ide_messages(messages):
    native=[];names={};pending=set()
    for message in messages:
        m=dict(message)
        if m['role']!='tool' and pending:raise ValueError('Missing tool results before next message')
        if m.get('tool_calls'):
            converted=[]
            for call in m['tool_calls']:
                f=call['function'];args=f.get('arguments',{});cid=call.get('id')
                if isinstance(args,str):args=json.loads(args)
                if not isinstance(args,dict) or not cid or cid in names:raise ValueError('Invalid or duplicate tool call')
                names[cid]=f['name'];pending.add(cid);converted.append({'function':{'name':f['name'],'arguments':args}})
            m['tool_calls']=converted;m['content']=m.get('content') or ''
        if m['role']=='tool':
            cid=m.pop('tool_call_id',None)
            if cid not in pending:raise ValueError('Unknown or duplicate tool_call_id')
            pending.remove(cid);m['tool_name']=names[cid]
        native.append(m)
    if pending:raise ValueError('Missing tool results')
    return native

def compact_ide_results(messages):
    # Only completed historical read-only tool results, never the latest tool round.
    # Keep every call and matching result in place. Do not summarize code or invent facts.
    # Preserve errors, write/terminal outputs, user requests and all assistant messages.
    names={};rounds=[];active=None
    for i,m in enumerate(messages):
        if m.get('tool_calls'):
            active=[];rounds.append(active)
            for c in m['tool_calls']:names[c.get('id')]=c['function']
        elif m['role']=='tool' and active is not None:active.append(i)
    allowed={'read_file','read_currently_open_file','read_file_range','view_file','grep_search','file_search','search_files','search_code','glob_search','list_dir','list_files'}
    for group in rounds[:-1]:
        for i in group:
            m=messages[i];f=names.get(m.get('tool_call_id'),{});text=m.get('content','')
            if f.get('name') not in allowed or len(text)<1200:continue
            if re.search(r'(?im)^\s*(error|exception|failed|エラー|失敗)\b',text):continue
            marker='[Local AI Studio: 過去の読み取り結果を容量確保のため省略。内容は要約・改変していない。必要なら同じツールで再取得し、最新の内容を確認すること。元の文字数: '+str(len(text))+']'
            messages[i]={**m,'content':marker}
            yield i
