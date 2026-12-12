"""Independent candidate Git history; never commits to the live workspace."""
import os, shutil, subprocess
from pathlib import Path

class History:
    def __init__(self, folder, enabled=True):
        self.root=folder/'history';self.exe=shutil.which('git') if enabled else None;self.error=None
        self.env={k:v for k,v in os.environ.items() if k.upper() in ('PATH','SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','TEMP','TMP','LANG','LC_ALL')}
        self.env.update(GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull,GIT_TERMINAL_PROMPT='0',GIT_AUTHOR_NAME='Local AI Studio',GIT_AUTHOR_EMAIL='local@localhost',GIT_COMMITTER_NAME='Local AI Studio',GIT_COMMITTER_EMAIL='local@localhost')
        if self.exe:
            try:
                self.root.mkdir();self.run('init','-q');self.run('config','core.hooksPath',os.devnull);self.run('config','commit.gpgsign','false');self.run('config','core.autocrlf','false')
            except (OSError,subprocess.SubprocessError) as e:self.error=type(e).__name__;self.exe=None
    def run(self,*args):
        return subprocess.run([self.exe,*args],cwd=self.root,env=self.env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=20,check=True).stdout
    def commit(self, source, names, message):
        if not self.exe:return
        try:
            for name in names:
                src=source/name;dst=self.root/name
                if src.is_file():dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst)
                elif dst.is_file():dst.unlink()
            # Stage only approved paths; include deleted paths that exist in index.
            paths=[n for n in names if (self.root/n).exists() or self.run('ls-files','--',n).strip()]
            if paths:self.run('add','--',*paths)
            if self.run('status','--porcelain').strip():self.run('commit','-q','-m',message)
        except (OSError,subprocess.SubprocessError) as e:self.error=type(e).__name__;self.exe=None
    def report(self):
        if not self.exe:return {'status':'unavailable','error':self.error or 'Git disabled or not installed','commits':[]}
        try:return {'status':'recorded','commits':self.run('log','--format=%h %s','-n','50').splitlines() if self.run('status','--porcelain') is not None and self.run('rev-list','--all').strip() else []}
        except (OSError,subprocess.SubprocessError) as e:return {'status':'error','error':type(e).__name__,'commits':[]}
