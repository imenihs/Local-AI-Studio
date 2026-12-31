# -*- coding: utf-8 -*-
"""推論配線（R-02機能分割）。

生成の振り分け本体は engine.run_engine が持ち、ここは文脈計画への
接続、ストリーム検品、クラウド送信、専門モデル呼び出しの土台を
S へ載せる install だけを提供する。
"""
import asyncio
import json
from contextlib import aclosing

import httpx

from .context import ceiling as _context_ceiling, plan as _context_plan
from .delegation import (count_inference_frame, finish_inference_attempt,
                         record_partial_answer, record_phase,
                         record_thinking, reset_partial_answer,
                         start_inference_attempt)
from .gpu_fit import LayerFit
from .ide_protocol import context_cost
from .inference import native_chat
from .ollama_servers import OllamaServers
from .runtime import Incomplete, URL
from .schemas import Policy
from .thinking_loop import REPEATING, LoopWatch
from .telemetry import current as development_trace
from .token_count import TokenCounts
from .vision_input import for_model, images_cost
from .web_sources import sources_for as web_sources_for


def install(S):
    # Web ページ取得（ユーザーが書いた URL のみ）。差し替え可能にするため S に載せる。
    S.web_sources_for = web_sources_for

    def event(kind,**kw):return json.dumps({'type':kind,**kw},ensure_ascii=False)+'\n'

    # 文脈計画（ctx・生成予算の配分）は studio.context に委譲し、ここでは設定と既定ポリシーを渡すだけ。
    def context_ceiling(model):
        return _context_ceiling(S.CONFIG,model)

    S.TOKENS=TokenCounts()

    # 画像は、このモデルへ渡す大きさで数える（AC-01）。
    def cost_for(model):
        tag=(S.CONFIG.get('models') or {}).get(model)
        def estimate(messages,tools=None,format_schema=None):
            return {**context_cost(messages,tools,format_schema),'images':images_cost(messages,tag)}
        # 前の推論で数えた分は実際の値を使い、増えた分だけを見積もる（§122）。
        def cost(messages,tools=None,format_schema=None):
            return S.TOKENS.cost(model,messages,tools,lambda m,t:estimate(m,t,format_schema if m is messages else None))
        cost.estimate=estimate
        return cost

    def policy_for(model,messages,stage='answer',request=None,attempt=0,tools=None,generation_cap=None,format_schema=None,fit_generation=False):
        return _context_plan(S.CONFIG,model,messages,stage,request or Policy(),cost_for(model),attempt,tools,generation_cap,format_schema,fit_generation)

    # reasoning_effort を thinking 有無／予算へ変換する。明示指定があれば上書きせず、未知の値は黙って無視せずエラーにする。
    def request_policy(p):
        r=p.localai.model_copy(deep=True)
        effort=p.reasoning_effort
        if effort is not None:
            levels={'none':0,'minimal':0,'low':1024,'medium':4096,'high':8192,'xhigh':16384}
            if effort not in levels:raise ValueError('Unsupported reasoning_effort')
            if r.thinking is None:r.thinking=levels[effort]>0
            if r.thinking_budget is None:r.thinking_budget=levels[effort]
        return r

    S.SERVERS=OllamaServers(S.CONFIG,URL)  # Qwen runs on its own q8_0-KV Ollama (config.json ollama_servers)

    S.LAYER_FIT=LayerFit(S.CONFIG)  # ほかのアプリが使う分をよけて層数を決める（§116）

    async def fit_layers(h,model,plan):
        tag=(S.CONFIG.get('models') or {}).get(model)
        if S.LAYER_FIT.rule(model,tag) is None:return plan
        layers=await S.LAYER_FIT.choose(h,S.SERVERS.url_for(model),model,tag,plan['options']['num_ctx'])
        return plan if layers is None else {**plan,'options':{**plan['options'],'num_gpu':layers}}

    # 文脈の大きさを変えると、モデルの載せ直しと、会話の読み直しになる。載っている大きさで
    # 足りるなら、そのまま使う（§122）。長く生成する委任は、生成の速い小さい方で載せる。
    async def keep_loaded(h,model,plan,stage):
        if stage in ('specialist','plan'):return plan
        size=await S.SERVERS.loaded_context(h,model,S.MODELS[model])
        if size is None or not plan['options']['num_ctx']<size<=plan.get('ceiling',0):return plan
        return {**plan,'options':{**plan['options'],'num_ctx':size}}

    # モデルごとの Ollama へ振り分ける。送信前に make_room で必要な VRAM を空ける。
    async def infer(h,model,messages,stream=False,**extra):
        await S.SERVERS.make_room(h,model)
        async with aclosing(native_chat(h,S.SERVERS.url_for(model),S.MODELS[model],messages,stream,**extra)) as frames:
            async for data in frames:yield data

    # 推論ストリームの検品。length 到達・異常終了・空応答は Incomplete にする。
    # 再試行はユーザーに見える出力が出る前だけ（見えた後の再試行は二重表示になるため）。
    # metrics_sink を渡すと、試行ごとの上限・終了理由・トークン数・速度を
    # 'inference_attempts' に積む（設計ID T。作り直しの頻度を記録で確かめるため）。
    async def checked(h,model,messages,stage='answer',request=None,buffered=False,allow_length=False,generation_cap=None,resolved_plan=None,partial_sink=None,metrics_sink=None,**extra):
        # Retry only before user-visible answer content or tool calls have escaped.
        request=request or Policy()
        last_length=None; repeated=0
        # 小さい画像は、読み間違えない大きさに拡大した写しを渡す（AC-01）。
        if any(m.get('images') for m in messages):
            messages=await asyncio.to_thread(for_model,messages,(S.CONFIG.get('models') or {}).get(model))
        for attempt in range(3 if request.auto_retry else 1):
            try:plan=resolved_plan if resolved_plan is not None else S.policy_for(model,messages,stage,request,attempt-repeated,extra.get('tools'),generation_cap,extra.get('format'))
            except ValueError:
                if allow_length and last_length is not None:
                    yield last_length;return
                raise
            plan=await fit_layers(h,model,await keep_loaded(h,model,plan,stage))
            opts={k:v for k,v in plan.items() if k in ('options','think','keep_alive')}
            if model not in S.CONFIG.get('thinking_models',['qwen','gemma']):opts.pop('think',None)
            trace=development_trace.get()
            if trace:trace.set_plan(plan,attempt)
            yield {'progress':'plan','plan':plan,'attempt':attempt}
            done=False; visible=False; thought=False; pending=[]; stuck=False; watch=LoopWatch()
            # 再試行時は前試行の部分回答を捨てる（新旧本文の混在・二重化防止）。
            reset_partial_answer(partial_sink)
            start_inference_attempt(metrics_sink,attempt,plan)
            # 途中でやめても、Ollama の生成を確実に止める。
            async with aclosing(S.infer(h,model,messages,True,**opts,**extra)) as frames:
                async for d in frames:
                    if trace:trace.frame(d)
                    msg=d.get('message',{}); thought=thought or bool(msg.get('thinking'))
                    count_inference_frame(metrics_sink,thinking=bool(msg.get('thinking')),content=bool(msg.get('content')))
                    if msg.get('thinking'):
                        yield {'progress':'thinking','chars':len(msg['thinking']),'text':msg['thinking'],'attempt':attempt+1}
                        if watch.feed(msg['thinking']):stuck=True;break
                    if msg.get('content') or msg.get('tool_calls'):
                        # bufferedでは本文フレームが完了まで届かないため、
                        # 本文生成へ移ったことをprogressで知らせる（§32）。
                        if buffered and not visible:
                            yield {'progress':'generating','attempt':attempt+1}
                        visible=True
                        # buffered でも到着時点で保持する。done 前の取消・失敗で
                        # pending ごと消えないようにするため（thinking は除く）。
                        record_partial_answer(partial_sink,msg.get('content'))
                        if buffered:pending.append(d)
                        else:yield d
                    if d.get('done'):
                        done=True
                        counted=d.get('prompt_eval_count')
                        if counted:S.TOKENS.remember(model,messages,extra.get('tools'),counted,sum(cost_for(model).estimate(messages,extra.get('tools')).values()))
                        finish_inference_attempt(metrics_sink,d.get('done_reason') or 'stop',d)
                        if d.get('done_reason')=='length':
                            last_length={**d,'message':{}}
                            if allow_length and (generation_cap is not None or visible or not request.auto_retry or attempt==2):
                                for item in pending:yield item
                                yield {**d,'message':{}};return
                            # 予算が決まっている頼みは、作り直しても同じ上限に当たる。
                            if (visible and not buffered) or not request.auto_retry or attempt==2 or resolved_plan is not None:raise Incomplete(f'{stage}: generation/context limit reached; partial output is not saved')
                            break
                        if d.get('done_reason') not in (None,'stop'):raise Incomplete(f'{stage}: abnormal finish {d.get("done_reason")}')
                        if not visible:raise Incomplete(f'{stage}: empty response')
                        for item in pending:yield item
                        yield {**d,'message':{}};return
            if stuck:
                finish_inference_attempt(metrics_sink,'repeating')
                # 考えたまま聞き直すと、また同じ所を回る。この推論だけ思考を外し、
                # 次の一手か答えを出させる（チャットエージェント設計 §124）。
                # 予算の決まった委任は、残り時間を超えないよう、理由を返して止める。
                if (visible and not buffered) or not request.auto_retry or attempt==2 or resolved_plan is not None:raise Incomplete(f'{stage}: {REPEATING}')
                request=request.model_copy(update={'thinking':False,'thinking_budget':0}); repeated+=1
                continue
            if not done:
                finish_inference_attempt(metrics_sink,'upstream_ended')
                raise Incomplete(f'{stage}: upstream stream ended without done')
        raise Incomplete(f'{stage}: retry exhausted')

    # バッファして全文を受け取る短い中間処理用（分類・要約など）。空応答は失敗として扱う。
    # partial_sink を渡すと、取消・失敗時にも生成途中の本文が sink に残る。
    async def complete(h,model,messages,stage='answer',request=None,partial_sink=None,phase_sink=None,**extra):
        # 思考中と回答生成中を回収側で区別できるようphaseへ通知する（§32）。
        # thinking本文は回答ではないためpartialへは含めない。
        out=''
        # 読込・入力処理中はloadingとし、thinking/本文開始で移す（§33）。
        record_phase(phase_sink,'loading')
        async for d in S.checked(h,model,messages,stage,request,buffered=True,partial_sink=partial_sink,metrics_sink=phase_sink,**extra):
            if phase_sink is not None:
                # thinkingは本文を保存せず文字数だけを進展として出す（§34）。
                if d.get('progress')=='thinking':record_thinking(phase_sink,d.get('chars'))
                elif d.get('progress')=='generating' or d.get('message',{}).get('content'):record_phase(phase_sink,'generating')
            out+=d.get('message',{}).get('content','')
        if not out.strip():raise Incomplete('Empty response')
        return out

    def thinking_event(model,frame,label):
        return S.event('thinking',model=model,chars=frame['chars'],text=frame['text'],stage=label,attempt=frame['attempt'])

    def fit_stage(model, messages, stage, policy, history_count, tools=None):
        # Only drop history between the protected system message and this turn.
        # Recount the real prompt, including images, tool schemas and stage instructions.
        fitted=list(messages)
        remaining=history_count
        current=policy
        while True:
            try:
                S.policy_for(model,fitted,stage,current,tools=tools)
                return fitted,current
            except ValueError as exc:
                if 'context budget insufficient' not in str(exc):
                    raise
                if remaining:
                    del fitted[1]
                    remaining-=1
                    while remaining and fitted[1].get('role')!='user':
                        del fitted[1]
                        remaining-=1
                elif current.thinking is not False:
                    current=current.model_copy(update={'thinking':False,'thinking_budget':0})
                else:
                    cap=min(S.context_ceiling(model),current.num_ctx or 131072)
                    available=cap-sum(cost_for(model)(fitted,tools).values())-256
                    if available<512 and stage=='integration':
                        # Only shorten the generated reference, never the original user request or rules.
                        from .textutil import fit_text, estimate
                        draft=fitted[-1]['content']
                        budget=estimate(draft)+available-1024
                        if budget>=256 and '…(抜粋)' not in draft:
                            fitted[-1]={**fitted[-1],'content':fit_text(draft,budget)}
                            continue
                    if available<512 or (current.answer_budget is not None and current.answer_budget<=available):
                        raise
                    current=current.model_copy(update={'answer_budget':available})

    async def intermediate_stage(h,model,messages,stage,policy,label,web_progress):
        parts=[]
        async for frame in S.checked(h,model,messages,stage,policy,buffered=True):
            if web_progress and frame.get('progress')=='thinking':
                yield S.thinking_event(model,frame,label),None
            content=frame.get('message',{}).get('content')
            if content:parts.append(content)
        result=''.join(parts)
        if not result.strip():raise Incomplete('Empty response')
        yield S.event('stage',model=model,text=label+'完了',detail=result),result
    # クラウドは設定・モデル・キーが揃った場合のみ有効。欠けたら黙ってローカルに落とさずエラーにする。
    def cloud_config():
        if not S.CLOUD.get('enabled',False) or not S.CLOUD_MODEL or not S.CLOUD_KEY:raise ValueError('Cloud is disabled or LOCALAI_CLOUD_MODEL / LOCALAI_CLOUD_API_KEY is missing')
        return S.CLOUD_MODEL,S.CLOUD_KEY

    # 外部送信は公式エンドポイント固定・リダイレクト追従なし（キー漏洩・送信先すり替え防止）。
    # [DONE] と終了理由が揃わない応答は未完了（Incomplete）として扱う。
    async def cloud_stream(messages,policy,generation_cap=None):
        model,key=S.cloud_config()
        payload={'model':model,'messages':messages,'stream':True,'max_completion_tokens':min(policy.answer_budget or 2048,int(S.CLOUD.get('max_completion_tokens',8192)))}
        if generation_cap is not None:payload['max_completion_tokens']=min(payload['max_completion_tokens'],generation_cap)
        # Only the official OpenAI HTTPS endpoint; no arbitrary destinations or redirects.
        async with httpx.AsyncClient(timeout=httpx.Timeout(900,connect=10),follow_redirects=False) as h:
            async with h.stream('POST','https://api.openai.com/v1/chat/completions',json=payload,headers={'Authorization':'Bearer '+key}) as r:
                r.raise_for_status();finish=None;done=False
                async for line in r.aiter_lines():
                    if not line.startswith('data:'):continue
                    raw=line[5:].strip()
                    if raw=='[DONE]':done=True;break
                    data=json.loads(raw)
                    if 'error' in data:raise RuntimeError('Cloud provider reported error')
                    for c in data.get('choices',[]):
                        if c.get('delta',{}).get('content'):yield c['delta']['content']
                        finish=c.get('finish_reason') or finish
                if not done or finish not in ('stop','length'):raise Incomplete(f'Cloud incomplete: {finish}')
                yield {'finish_reason':finish}

    @S.app.get('/api/inference/config')
    def inference_config():
        return {'profiles':S.CONFIG.get('profiles',{}),'model_context_limits':{m:S.context_ceiling(m) for m in S.MODELS},'cloud_enabled':bool(S.CLOUD.get('enabled') and S.CLOUD_KEY and S.CLOUD_MODEL),'cloud_model':S.CLOUD_MODEL,'budgets_are_estimates':True}

    async def empty_stream():
        if False:yield None
    S.event = event
    S.context_ceiling = context_ceiling
    S.policy_for = policy_for
    S.request_policy = request_policy
    S.infer = infer
    S.checked = checked
    S.complete = complete
    S.thinking_event = thinking_event
    S.fit_stage = fit_stage
    S.intermediate_stage = intermediate_stage
    S.cloud_config = cloud_config
    S.cloud_stream = cloud_stream
    S.inference_config = inference_config
    S.empty_stream = empty_stream
