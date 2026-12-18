# 推論予算（num_ctx・生成トークン・思考可否）を決める唯一の計画層。
# ハードウェア由来の上限は入力として受け取り、ここで二重に推定しない。
"""Single inference-budget planner; hardware limits are inputs, not a second planner."""
import time

# 上限は全体設定・モデル別上限・実測検証済み上限・有効期限内の実行時ポリシーの最小値。
# 未検証の大きな値は採用せず、検証済み情報がある場合にだけ上限を下げる方向に働く。
def ceiling(config,model,include_runtime=True):
    cap=min(int(config.get('max_context',16384)),int(config.get('model_context_limits',{}).get(model,config.get('max_context',16384))))
    # Optional locally validated limit, never inferred merely from the model file size.
    verified=config.get('vram_management',{}).get('verified_context_limits',{}).get(model)
    if verified is not None:cap=min(cap,int(verified))
    runtime=config.get("_runtime_vram_policy",{})
    if include_runtime and config.get("vram_management",{}).get("auto_select_verified",True) and runtime.get("expires",0)>time.time():
        value=runtime.get("limits",{}).get(model)
        if type(value)==int and value>0:cap=min(cap,value)
    return cap

# ステージ別プロファイル（思考・回答の予算）を土台に、設定とリクエスト指定で上書きする。
# ルーティングと要約は内部処理なので、利用者指定の思考予算では膨らませない。
# 再試行では生成予算を倍増させるが、コンテキスト上限を超える分は切り詰める。
def plan(config,model,messages,stage,request,cost,attempt=0,tools=None,generation_cap=None,format_schema=None,fit_generation=False):
    profiles={'route':(False,0,128),'summary':(False,0,1100),'plan':(True,4096,2048),'specialist':(True,4096,4096),'answer':(True,4096,2048),'integration':(True,4096,4096),'ide':(False,0,2048)}
    think,t,a=profiles[stage];defaults=config.get('profiles',{}).get(stage,{})
    think=defaults.get('thinking',think);t=defaults.get('thinking_budget',t);a=defaults.get('answer_budget',a)
    if stage not in ('route','summary'):
        if request.thinking is not None:think=request.thinking
        if request.thinking_budget is not None:t=request.thinking_budget
        if request.answer_budget is not None:a=request.answer_budget
    think=bool(think and model in config.get('thinking_models',['qwen','gemma']));t=int(t) if think else 0;a=int(a);total=(t+a)*(2**attempt)
    if generation_cap is not None:total=min(total,generation_cap)
    breakdown=cost(messages,tools,format_schema);inp=sum(breakdown.values());cap=ceiling(config,model);floor=int(config.get('num_ctx',4096))
    if request.num_ctx is not None:cap=min(cap,request.num_ctx)
    # テンプレートや見積もり誤差の吸収用マージン。入力＋生成＋マージンが上限に収まることを必須とする。
    margin=256
    # Retry growth must fit the remaining context, including explicit generation caps.
    if attempt>0 and stage=='specialist':
        total=min(total,cap-inp-margin)
        if total>0:
            t=min(t,max(0,total-1));a=min(a,total-t)
    if fit_generation and not think:total=min(total,max(min(total,int(config.get('ide_min_output_tokens',512))),cap-inp-margin))
    # num_ctxは必要量を満たす最小の段階値を選び、収まらなければ内訳付きで失敗させる（黙って切り捨てない）。
    need=inp+total+margin;sizes=sorted(set([1024,2048,4096,8192,16384,24576,32768,65536,131072,cap]))
    ctx=next((n for n in sizes if n>=max(min(floor,cap),need) and n<=cap),None)
    if ctx is None or total<=0:raise ValueError(f'{stage}: context budget insufficient: input≈{inp}, messages={breakdown["messages"]}, tools={breakdown["tools"]}, schema={breakdown["schema"]}, images={breakdown["images"]}, generation={total}, margin={margin}, limit={cap}. Reduce input/budgets or verify and raise model_context_limits.')
    return {'options':{'num_ctx':ctx,'num_predict':total,'temperature':(request.temperature if getattr(request,'temperature',None) is not None else 0.2)},'think':think,'keep_alive':'5m','thinking_budget':t,'answer_budget':a,'input_estimate':inp,'breakdown':breakdown,'margin':margin,'ceiling':cap}
