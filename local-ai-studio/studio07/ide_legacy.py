"""Opt-in v0.5-style Ollama OpenAI adapter for Continue A/B diagnosis.
Native remains default. Never silently switch transports or bypass client approval.
"""
import json,re

async def fixed_context(h,url,tag,required):
    response=await h.post(url+'/api/show',json={'model':tag});response.raise_for_status()
    text=response.json().get('parameters','')
    match=re.search(r'(?m)^\s*num_ctx\s+(\d+)\s*$',text) if isinstance(text,str) else None
    if not match:raise ValueError('Legacy adapter requires a model with explicit Ollama num_ctx (Modelfile PARAMETER num_ctx). Use native mode otherwise.')
    ctx=int(match.group(1))
    if ctx!=required:raise ValueError(f'Legacy adapter model num_ctx={ctx}; required fixed context={required}. Use native mode or configure matching context.')
    return ctx

def openai_payload(payload,plan):
    # The legacy adapter owns wire encoding; Python still preflights and caps generation.
    allowed={'model','messages','stream','tools','temperature','top_p','stop','seed','response_format','stream_options','frequency_penalty','presence_penalty'}
    out={k:v for k,v in payload.items() if k in allowed}
    out['max_tokens']=plan['options']['num_predict']
    if not plan['think']:out['reasoning_effort']='none'
    return out

async def events(h,url,payload,mode):
    """Validate terminal SSE, keep Ollama tool IDs and native OpenAI delta format."""
    async with h.stream('POST',url+'/v1/chat/completions',json=payload) as r:
        r.raise_for_status();finished=False
        async for line in r.aiter_lines():
            if not line.startswith('data:'):continue
            raw=line[5:].strip()
            if raw=='[DONE]':
                if not finished:raise RuntimeError('Legacy stream missing finish_reason')
                yield None;return
            data=json.loads(raw)
            if not isinstance(data,dict) or data.get('error'):raise RuntimeError('Legacy adapter upstream error')
            data['model']=mode
            for c in data.get('choices',[]):finished=finished or c.get('finish_reason') is not None
            yield data
        raise RuntimeError('Legacy stream ended without DONE')
