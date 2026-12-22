# GPU・ロード済みモデルの読み取り専用計測。num_ctxやGPU割当そのものは変更しない。
# 計測失敗は例外で全体を落とさず、errorsに種類だけを残して部分結果を返す。
"""Read-only hardware measurements. Never changes num_ctx or GPU allocation."""
import asyncio, json, shutil, time
import httpx

from .gpu_share import ollama_vram_mib

def _urls(url):
    # One Ollama URL or a list (several servers share the GPU, see ollama_servers.py).
    return [url] if isinstance(url,str) else list(url)

# Ollamaの/api/psとnvidia-smiを突き合わせ、モデル占有とGPU全体の使用量を分けて見る。
# 外部コマンドは引数配列で直接実行し、タイムアウト時は確実に終了させる。
async def measure(url, gpu_index=0):
    out={'measured_at':time.time(),'gpu':None,'loaded_models':None,'errors':[]}
    # 性能: Ollama /api/ps (複数サーバ) と nvidia-smi は互いに独立なので
    # 直列に待たず並行に測る。loaded_models の順序 (URL順) と、片方が
    # 失敗しても他方を返す部分結果・errors の記録は従来どおり維持する。
    async def _ollama():
        async with httpx.AsyncClient(timeout=5,trust_env=False) as h:
            async def _ps(u):
                r=await h.get(u+'/api/ps');r.raise_for_status()
                payload=r.json();listed=payload.get('models',[]) if isinstance(payload,dict) else None
                if not isinstance(listed,list):raise ValueError('invalid /api/ps payload')
                return [{k:m.get(k) for k in ('name','digest','size','size_vram','context_length')} for m in listed if isinstance(m,dict)]
            # モデルファイルの大きさ（全サーバで同じモデル置き場を共有）。/api/ps の
            # 報告が欠けていないかの照合だけに使う。取得失敗は照合を省くだけで、
            # 計測全体は失敗させない（補助情報のため）。
            async def _tags(u):
                r=await h.get(u+'/api/tags');r.raise_for_status()
                payload=r.json();listed=payload.get('models',[]) if isinstance(payload,dict) else []
                return {m.get('name'):m.get('size') for m in listed if isinstance(m,dict)} if isinstance(listed,list) else {}
            # 1台の失敗で成功した他サーバのロード状況まで捨てない。
            # 全台失敗のときだけ loaded_models=None（不明）とし、部分成功は
            # 成功分＋errorsで返す（空リスト＝ロードなしと区別する）。
            models=[];errors=[];ok=0
            urls=_urls(url)
            *parts,file_sizes=await asyncio.gather(*(_ps(u) for u in urls),_tags(urls[0]) if urls else asyncio.sleep(0,{}),return_exceptions=True)
            if isinstance(file_sizes,asyncio.CancelledError):raise file_sizes
            if not isinstance(file_sizes,dict):file_sizes={}
            for i,part in enumerate(parts):
                if isinstance(part,asyncio.CancelledError):raise part
                # 単一サーバ時は従来のerrors文字列を維持し、複数台のときだけ台を特定する。
                if isinstance(part,BaseException):errors.append(f'Ollama /api/ps server{i}: '+type(part).__name__ if len(urls)>1 else 'Ollama /api/ps: '+type(part).__name__)
                else:ok+=1;models+=part
            if not ok and not errors:errors.append('Ollama /api/ps: no server configured')
            for m in models:
                if type(m['size']) is not int or type(m['size_vram']) is not int:continue
                # 設計ID I: gemma4 では /api/ps が補助部分だけの大きさ（ファイルの
                # 1割程度）を返し、GPU外が0と誤表示されていた。読み込み時の大きさは
                # ファイルより小さくならないため、半分未満なら報告不完全として
                # 推定を出さない（0と表示しない）。実使用量は gpu.used_mib を見る。
                file_size=file_sizes.get(m.get('name'))
                if type(file_size) is int and file_size>0 and m['size']<file_size*0.5:
                    m['file_size_bytes']=file_size;m['ps_report_incomplete']=True;m['non_gpu_bytes_estimate']=None
                else:m['non_gpu_bytes_estimate']=max(0,m['size']-m['size_vram'])
            return models,errors,ok
    async def _gpu():
        exe=shutil.which('nvidia-smi')
        if not exe:raise FileNotFoundError('nvidia-smi unavailable')
        proc=None
        try:
            proc=await asyncio.create_subprocess_exec(exe,'-i',str(int(gpu_index)),'--query-gpu=name,uuid,memory.total,memory.used,memory.free,driver_version','--format=csv,noheader,nounits',stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            stdout,_=await asyncio.wait_for(proc.communicate(),5)
            if proc.returncode:raise RuntimeError('nvidia-smi failed')
            # GPU名にカンマが含まれても壊れないよう右側5項目だけを切り分ける。
            name,uuid,total,used,free,driver=[x.strip() for x in stdout.decode().strip().rsplit(',',5)]
            return {'name':name,'uuid':uuid,'total_mib':int(total),'used_mib':int(used),'free_mib':int(free),'driver':driver}
        finally:
            if proc and proc.returncode is None:proc.kill();await proc.wait()
    ollama,gpu,ollama_mib=await asyncio.gather(_ollama(),_gpu(),asyncio.to_thread(ollama_vram_mib),return_exceptions=True)
    for _r in (ollama,gpu,ollama_mib):
        if isinstance(_r,asyncio.CancelledError):raise _r
    if isinstance(ollama,BaseException):out['errors'].append('Ollama /api/ps: '+type(ollama).__name__)
    else:
        models,errors,ok=ollama;out['errors']+=errors
        out['loaded_models']=models if ok else None
    if isinstance(gpu,FileNotFoundError):out['errors'].append('nvidia-smi unavailable')
    elif isinstance(gpu,BaseException):out['errors'].append('nvidia-smi: '+type(gpu).__name__)
    else:
        out['gpu']=gpu
        # 設計ID I: この GPU は画面表示や他アプリと共有する。/api/ps の報告は
        # 欠けることがあるため、プロセスごとの実測で分ける。未計測は None。
        measured=type(ollama_mib) is int
        gpu['ollama_used_mib']=ollama_mib if measured else None
        gpu['others_used_mib']=max(0,gpu['used_mib']-ollama_mib) if measured else None
    return out

# 明示実行のプローブ。実行中1秒間隔でVRAMを採取し、ピークと最小空きを記録する。
# 短時間プローブは疎通確認にすぎず、フルコンテキスト検証の合格証拠にはならない。
async def load_probe(url,model,ctx,run,gpu_index=0,kind="short",tag=None,timeout=300):
    """Explicit probe; only full mode with measured coverage and matching hardware can qualify."""
    # 不正なkindをshortとして黙って実行しpass表示しない。入口で明示エラーにする。
    if kind not in ('short','full'):raise ValueError('kind must be short or full')
    if type(ctx) is not int or ctx<=0:raise ValueError('num_ctx must be a positive integer')
    before=await measure(url,gpu_index);samples=[];finished=asyncio.Event()
    identity=await model_identity(url,tag) if kind=="full" else None
    async def sample():
        while not finished.is_set():
            point=await measure(url,gpu_index);samples.append(point)
            try:await asyncio.wait_for(finished.wait(),1)
            except asyncio.TimeoutError:pass
    watcher=asyncio.create_task(sample());last={};start=time.monotonic()
    try:
        last=await asyncio.wait_for(run(model,ctx,kind) if kind=='full' else run(model,ctx),timeout);status='pass' if last.get('done') and last.get('done_reason') in ('stop','length',None) and last.get('eval_count',0)>0 else 'fail';error=None
    except Exception as e:status='error';error=str(e)[:500]
    finally:
        finished.set();watcher.cancel()
        try:await watcher
        except asyncio.CancelledError:pass
    after=await measure(url,gpu_index);samples.append(after);gpu=[x['gpu']['used_mib'] for x in samples if x.get('gpu')]
    def speed(count,duration):return round(last[count]*1e9/last[duration],2) if last.get(duration) and last.get(count) is not None else None
    result={'model':model,'num_ctx':ctx,'status':status,'error':error,'probe_kind':'short_generation_not_full_context_validation','before':before,'after':after,'sampled_peak_mib':max(gpu) if gpu else None,'gpu_measured':bool(gpu),'certifies_context':False,'elapsed_seconds':time.monotonic()-start,'load_seconds':last.get('load_duration',0)/1e9 if last.get('load_duration') is not None else None,'prompt_tokens':last.get('prompt_eval_count'),'generation_tokens':last.get('eval_count'),'prompt_tps':speed('prompt_eval_count','prompt_eval_duration'),'generation_tps':speed('eval_count','eval_duration')}

    result['measured_at']=time.time()
    free=[x['gpu'].get('free_mib') for x in samples if x.get('gpu') and type(x['gpu'].get('free_mib'))==int]
    result['sampled_min_free_mib']=min(free,default=None)
    # フル検証は、モデルダイジェスト・GPU UUID・ドライバが前後で一致し、
    # 実測トークンがコンテキストの大半を覆った場合にのみ合格とする（タグ名だけでは同一性を保証しない）。
    if kind=='full':
        bg=before.get('gpu') or {};ag=after.get('gpu') or {}
        env={'model_digest':identity,'gpu_uuid':bg.get('uuid'),'driver':bg.get('driver')}
        # Tags establish identity only. VRAM must be measured with nvidia-smi and /api/ps.
        matching=[m for m in (after.get('loaded_models') or []) if m.get('digest')==identity and (m.get('context_length') or 0)>=ctx]
        same=bool(identity and env['gpu_uuid'] and env['driver'] and bg.get('uuid')==ag.get('uuid') and bg.get('driver')==ag.get('driver') and await model_identity(url,tag)==identity and matching and free)
        p,g=result.get('prompt_tokens') or 0,result.get('generation_tokens') or 0
        result.update(probe_kind='full_context_validation',environment=env,environment_verified=same)
        if not same or p<.75*ctx or g<=0 or p+g<.90*ctx:
            result['status']='fail' if status=='pass' else status;result['error']=error or 'Full context coverage or hardware identity not verified'
        # 表示側がpassだけ見て認定済みと誤読しないよう、認定可否を明示する。
        result['certifies_context']=result['status']=='pass' and same
    return result

# タグからダイジェストを引く。取得できない場合はNoneとし、検証側で不合格として扱わせる。
async def model_identity(url,tag):
    if not tag:return None
    try:
        async with httpx.AsyncClient(timeout=5,trust_env=False) as h:
            r=await h.get(_urls(url)[0]+'/api/tags');r.raise_for_status()  # all servers share one model store
        for m in r.json().get('models',[]):
            if tag in (m.get('name'),m.get('model')):return m.get('digest')
    except Exception:pass
    return None
