"""Optional, locally opted-in test runner. A subprocess is NOT a security sandbox."""
import asyncio, json, os, shutil, sys, tempfile
from pathlib import Path

def host_execution_enabled(config):
    """Both local opt-ins: the config flag and LOCALAI_ENABLE_UNSANDBOXED_TESTS=1 at server start."""
    return bool(config.get('development',{}).get('allow_host_test_execution',False)) and os.getenv('LOCALAI_ENABLE_UNSANDBOXED_TESTS')=='1'

async def run_regressions(candidate,config,timeout=180):
    if not host_execution_enabled(config):
        return {'status':'skipped','detail':'Host execution requires explicit local opt-in; run in a disposable VM for untrusted changes.'}
    # Isolated database and config; no credentials in the copied environment.
    env={k:v for k,v in os.environ.items() if k.upper() in ('PATH','SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','TEMP','TMP','LANG','LC_ALL','USERPROFILE','HOME','APPDATA','LOCALAPPDATA','SYSTEMDRIVE','HOMEDRIVE','HOMEPATH')}
    env['PYTHONIOENCODING']='utf-8';env['PYTHONUNBUFFERED']='1'
    env['PYTHONPATH']=str(Path(candidate).resolve())
    # The candidate is a source snapshot, but this process still has host user privileges.
    with tempfile.TemporaryFile() as output:
        proc=await asyncio.create_subprocess_exec(sys.executable,'-m','unittest','discover','-v',cwd=str(candidate),env=env,stdout=output,stderr=asyncio.subprocess.STDOUT)
        state='error'
        try:
            await asyncio.wait_for(proc.wait(),max(10,min(600,int(timeout))))
            state='pass' if proc.returncode==0 else 'fail'
        except asyncio.TimeoutError:state='timeout'
        finally:
            if proc.returncode is None:
                if os.name=='nt':
                    # Best effort process-tree termination. This is not containment.
                    try:
                        killer=await asyncio.create_subprocess_exec('taskkill','/PID',str(proc.pid),'/T','/F',stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
                        await asyncio.wait_for(killer.wait(),5)
                    except Exception:pass
                if proc.returncode is None:
                    try:proc.kill()
                    except ProcessLookupError:pass
                await proc.wait()
        size=output.tell();output.seek(max(0,size-12000));log=output.read().decode('utf-8',errors='replace')
    # unittest returns 0 if it found no tests: don't report that as successful verification.
    import re
    m=re.findall(r'Ran (\d+) tests? in',log)
    count=int(m[-1]) if m else None
    if state=='pass' and (count is None or count<30):state='fail'
    return {'status':state,'returncode':proc.returncode,'test_count':count,'log_tail':log,'output_truncated':size>12000,'scope':'candidate Python unittest suite; host execution explicitly enabled'}


def snapshot_self(root,candidate,config):
    """Copy only the known application sources required by the existing suite."""
    names=['app.py','local_config.py','cli.py','dev_cli.py','mcp_bridge.py','mcp_gateway.py',
           'failure_limit.py','login_code.py','ide_relay.py','oauth_server.py',
           'release_guard.py','upgrade073.py','merge_config.py','requirements.txt','start.bat','stop.bat']
    names += [p.name for p in root.glob('test_*.py') if p.is_file() and not p.is_symlink()]
    for dirname in ('studio07','static','tests','tools'):
        path=root/dirname
        if path.is_dir() and not path.is_symlink():
            names += [p.relative_to(root).as_posix() for p in path.glob('*') if p.is_file() and not p.is_symlink() and (p.suffix in ('.py','.html','.js','.css','.txt','.bat','.ps1','.sh') or p.name=='MATHJAX-LICENSE')]
    for name in names:
        src=root/name
        if not src.is_file() or src.is_symlink() or not src.resolve().is_relative_to(root.resolve()):continue
        dst=candidate/name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dst)
    # Preserve model aliases; reset test expectations to the shipped default limits.
    defaults=json.loads((root/'config.json').read_text(encoding='utf-8-sig'))
    servers=defaults.get('ollama_servers', [])
    if not isinstance(servers, list):
        raise ValueError('Invalid shipped ollama_servers')
    safe={'num_ctx':4096,'max_context':16384,'model_context_limits':{m:16384 for m in config['models']},'models':config['models'],'max_output_tokens':1024,'ide_max_output_tokens':4096,'ide_memory_tokens':700,'thinking_models':['qwen','gemma'],'profiles':{},'cloud':{'enabled':False},'development':{'enabled':False,'allow_host_test_execution':False,'allow_source_read':False},'vram_management':{'gpu_index':0,'verified_context_limits':{}},'auto_delegate':{'enabled':True}}
    safe['ollama_servers']=servers
    (candidate/'config.json').write_text(json.dumps(safe,ensure_ascii=False,indent=2),encoding='utf-8')
