"""Offline upgrade from an extracted v0.7.3 ZIP into an existing installation.
Run from the new extracted directory; never ship or overwrite keys or databases.
"""
import argparse, hashlib, json, shutil, sqlite3, time, uuid
from contextlib import closing
from pathlib import Path, PurePosixPath
from merge_config import merge
from release_guard import stopped, atomic_copy

PROTECTED={'api-key.txt','chats.sqlite3','.venv','.localai-work','.git','secrets','uploads','attachments','ollama'}

def safe(root,name):
    p=PurePosixPath(name)
    if not p.parts or p.is_absolute() or '\\' in name or ':' in name or any(x in PROTECTED or x.startswith('.') or x in ('..','.') for x in p.parts):raise ValueError('Unexpected release path: '+name)
    out=root/p.as_posix()
    if not out.resolve().is_relative_to(root.resolve()) or any(x.is_symlink() for x in (out,*out.parents) if x!=root and x.is_relative_to(root)):
        raise ValueError('Unsafe destination: '+name)
    return out

def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def upgrade(source,target,model_logs=False,supervisor_patch=False,update_guard=False):
    source=Path(source).resolve();target=Path(target).resolve()
    if source==target or not (target/'app.py').is_file() or not (target/'config.json').is_file():raise ValueError('Choose the existing installation, not the extracted ZIP directory')
    manifest=json.loads((source/'RELEASE_MANIFEST.json').read_text(encoding='utf-8'));files=manifest['files']
    if manifest.get('version')!='0.7.3' or 'app.py' not in files or 'config.json' not in files:raise ValueError('Invalid release manifest')
    for name,expected in files.items():
        src=safe(source,name);safe(target,name)
        if digest(src)!=expected:raise ValueError('Release file hash mismatch: '+name)
    stopped()
    old=json.loads((target/'config.json').read_text(encoding='utf-8-sig'));default=json.loads((source/'config.json').read_text(encoding='utf-8'))
    config=merge(default,old);config.pop('_runtime_vram_policy',None)
    if not isinstance(config.get('models'),dict) or not all(isinstance(v,str) for v in config['models'].values()):raise ValueError('Invalid existing models config')
    dev=config.setdefault('development',{})
    if model_logs:dev['log_model_text']=True
    if supervisor_patch:dev['allow_supervisor_patch']=True
    backup=target.parent/(target.name+'-backup-before-073-'+time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6]);backup.mkdir()
    changed=[];new_files=[]
    for name in files:
        dst=safe(target,name)
        if dst.exists():
            if not dst.is_file():raise ValueError('Not a regular file: '+name)
            atomic_copy(dst,safe(backup,name))
        else:new_files.append(name)
    if (target/'chats.sqlite3').is_file():
        with closing(sqlite3.connect(target/'chats.sqlite3')) as src,closing(sqlite3.connect(backup/'chats.sqlite3')) as dst:src.backup(dst)
    guard=target.parent/'localai-supervisor'/'release_guard.py';guard_existed=guard.is_file()
    if update_guard and guard_existed:atomic_copy(guard,backup/'independent-release_guard.py')
    try:
        for name in files:
            dst=safe(target,name)
            if name=='config.json':
                temp=backup/'merged-config.json';temp.write_text(json.dumps(config,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');atomic_copy(temp,dst)
            else:atomic_copy(safe(source,name),dst)
            changed.append(name)
        if update_guard:atomic_copy(source/'release_guard.py',guard)
    except Exception:
        for name in reversed(changed):
            dst=safe(target,name)
            if name in new_files:dst.unlink(missing_ok=True)
            else:atomic_copy(safe(backup,name),dst)
        if update_guard:
            if guard_existed:atomic_copy(backup/'independent-release_guard.py',guard)
            elif guard.exists():guard.unlink()
        raise
    (backup/'upgrade-log.json').write_text(json.dumps({'version':'0.7.3','target':str(target),'installed':changed,'new_files':new_files,'guard_updated':update_guard},indent=2),encoding='utf-8')
    return backup

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--target',type=Path,required=True);p.add_argument('--enable-model-logs',action='store_true',help='Opt in to bounded redacted model text; confidential data may remain');p.add_argument('--enable-supervisor-patch',action='store_true',help='Allow authenticated exact candidate edits, not live writes');p.add_argument('--update-guard',action='store_true',help='Update independent guard after backing it up');a=p.parse_args()
    backup=upgrade(Path(__file__).resolve().parent,a.target,a.enable_model_logs,a.enable_supervisor_patch,a.update_guard);print('Updated to 0.7.3. Backup:',backup);print('Existing keys, DB, Ollama, tunnel and venv were preserved. Start using your existing launcher.')
if __name__=='__main__':main()
