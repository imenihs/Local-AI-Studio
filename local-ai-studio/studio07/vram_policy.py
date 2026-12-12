"""Selection of measured context limits. Short probes never certify a context."""
import math, time

def stress_prompt(ctx):
    # Digits are highly tokenized. Actual evaluated tokens, not this estimate, certify coverage.
    words=' '.join(str(i%997) for i in range(max(1,ctx//2-256)))
    return 'Read the following numeric data. After reading, output a numbered list from 1 to 500.\n'+words

def select_verified_context(records, *, model,digest,gpu_uuid,driver,now,manual_cap,min_free_mib=256,max_age_seconds=2592000,min_generation_tps=0.0):
    if not all(isinstance(v,str) and v for v in (model,digest,gpu_uuid,driver)):return None
    def number(v):return type(v) in (int,float) and math.isfinite(v)
    latest={}
    for r in records:
        if not isinstance(r,dict) or r.get('probe_kind')!='full_context_validation' or r.get('model')!=model:continue
        env=r.get('environment') or {}
        if (env.get('model_digest'),env.get('gpu_uuid'),env.get('driver'))!=(digest,gpu_uuid,driver):continue
        ctx=r.get('num_ctx');when=r.get('measured_at')
        if type(ctx)!=int or not 1024<=ctx<=manual_cap or not number(when) or when>now or now-when>max_age_seconds:continue
        if ctx not in latest or when>=latest[ctx]['measured_at']:latest[ctx]=r
    valid=[]
    for ctx,r in latest.items():
        p,g,free,tps=(r.get(k) for k in ('prompt_tokens','generation_tokens','sampled_min_free_mib','generation_tps'))
        if r.get('status')!='pass' or not r.get('environment_verified') or not all(number(v) for v in (p,g,free,tps)):continue
        if p>=ctx*.75 and g>0 and p+g>=ctx*.90 and free>=min_free_mib and tps>=min_generation_tps:valid.append(ctx)
    return max(valid,default=None)
