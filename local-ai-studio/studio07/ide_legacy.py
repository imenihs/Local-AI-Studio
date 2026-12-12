# 旧方式（OpenAI互換エンドポイント）への明示オプトイン用アダプタ。既定はネイティブ方式。
# 方式の自動切替やクライアント承認の迂回はしない。診断・A/B比較専用。
"""Opt-in v0.5-style Ollama OpenAI adapter for Continue A/B diagnosis.
Native remains default. Never silently switch transports or bypass client approval.
"""
import json,re

# 旧方式ではnum_ctxをリクエストで指定できないため、モデル側の固定値が必須値と一致するか事前に確認する。
# 不一致のまま流すと静かに文脈が切り捨てられるので、ここで明示的に失敗させる。
async def fixed_context(h,url,tag,required):
    response=await h.post(url+'/api/show',json={'model':tag});response.raise_for_status()
    text=response.json().get('parameters','')
    match=re.search(r'(?m)^\s*num_ctx\s+(\d+)\s*$',text) if isinstance(text,str) else None
    if not match:raise ValueError('Legacy adapter requires a model with explicit Ollama num_ctx (Modelfile PARAMETER num_ctx). Use native mode otherwise.')
    ctx=int(match.group(1))
    if ctx!=required:raise ValueError(f'Legacy adapter model num_ctx={ctx}; required fixed context={required}. Use native mode or configure matching context.')
    return ctx

# 許可リスト方式でフィールドを通し、未知の項目を上流へ素通ししない。生成上限は計画値で上書きする。
def openai_payload(payload,plan):
    # The legacy adapter owns wire encoding; Python still preflights and caps generation.
    allowed={'model','messages','stream','tools','temperature','top_p','stop','seed','response_format','stream_options','frequency_penalty','presence_penalty'}
    out={k:v for k,v in payload.items() if k in allowed}
    out['max_tokens']=plan['options']['num_predict']
    if not plan['think']:out['reasoning_effort']='none'
    return out

# SSEの終端（finish_reason付きの[DONE]）まで確認し、途中で切れた応答を正常完了として扱わない。
# 上流エラーや不正な形式は例外にし、呼び出し側で失敗として記録させる。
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
