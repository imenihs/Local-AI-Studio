# -*- coding: utf-8 -*-
"""ワークスペース解決・ソース読み取り・親候補引き継ぎ（Jobs の mixin）。

対象はローカル設定に登録済みのワークスペースだけに限り、読み取りは
allow_source_read の明示許可が前提。親候補の引き継ぎ判定（parent_plan）は
「実ソースが進んだファイルを古い候補で巻き戻さない」ための要であり、
候補ハッシュ照合とドリフト判定をここに集約する。
"""
import json, os
from pathlib import Path
from .paths import DENY, MAX_FILE, digest, safe_name, source_path


class JobWorkspaceMixin:
    # 候補ソースの読み取りも設定で明示許可された場合のみ。対象はそのジョブの
    # manifest に記録された範囲内に限り、行数・文字数にも上限を設ける。
    def candidate_source(self,id,name,start=1,end=120):
        row=self.get(id)
        if not self.config.get('development',{}).get('allow_source_read',False):raise ValueError('Source reading disabled')
        if type(start)!=int or type(end)!=int or not 1<=start<=end or end-start>399:raise ValueError('Read at most 400 lines')
        folder=self.base/'.localai-work'/id;manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        name=safe_name(name)
        if name not in manifest['files']:raise ValueError('File outside candidate scope')
        path=source_path(folder/'candidate',name)
        lines=path.read_text(encoding='utf-8').splitlines(keepends=True);text=''.join(lines[start-1:end])
        if len(text)>24000:raise ValueError('Line range too large')
        return {'id':id,'file':name,'start':start,'end':min(end,len(lines)),'total_lines':len(lines),'text':text}
    def deterministic_patch_enabled(self):
        return bool(self.config.get('development',{}).get('allow_deterministic_patch',False))
    def supervisor_patch_max_files(self):
        try:value=int(self.config.get('development',{}).get('supervisor_patch_max_files',32))
        except (TypeError,ValueError):raise ValueError('development.supervisor_patch_max_files must be an integer')
        return max(1,min(64,value))
    def parent(self,id,root):
        plan=self.parent_plan(id,root)
        return plan['candidate'],plan['files'],plan['hashes']
    # 親候補の引き継ぎ判定。詳細は下のdocstringの通りで、要点は
    # 「実ソースが進んだファイルを古い候補で巻き戻さない」こと。
    # 候補ハッシュが記録と一致しない場合は改竄・破損として即拒否する。
    def parent_plan(self,id,root,deterministic=False,edit_files=()):
        """Verify a parent candidate and decide, per file, what is inherited.

        Strict mode (default) is unchanged: only a needs_review candidate whose
        live source still matches the manifest baseline may be inherited.
        Deterministic supervisor patches may also inherit a failed candidate
        that is still on disk, and reconcile baseline drift per file without
        ever rolling live source back:
        - live unchanged since the parent baseline: inherit candidate content;
        - live drifted and the file is in the edit scope: the edit applies to
          the current live content (anchor must match it exactly once, checked
          by the caller); the parent change to that file is superseded;
        - live drifted and not edited: inheritance is dropped, so promotion
          cannot overwrite the newer live content with the stale candidate.
        """
        row=self.get(id)
        if deterministic:
            if row['status'] not in ('needs_review','failed'):raise ValueError('Parent must be a review or failed candidate with a retained candidate')
        elif row['status']!='needs_review' or not row['result']:raise ValueError('Parent must be a completed review candidate')
        folder=self.base/'.localai-work'/id;candidate=folder/'candidate'
        manifest_file=folder/'manifest.json'
        if not manifest_file.is_file() or not candidate.is_dir():raise ValueError('Parent candidate not retained: '+id)
        try:manifest=json.loads(manifest_file.read_text(encoding='utf-8'))
        except (OSError,ValueError):raise ValueError('Parent candidate manifest unreadable: '+id)
        if Path(manifest.get('root','')).resolve()!=root.resolve():raise ValueError('Parent workspace mismatch')
        files=manifest.get('files')
        if not isinstance(files,dict) or not files:raise ValueError('Parent manifest mismatch')
        recorded=(row['result'] or {}).get('candidate_hashes') if isinstance(row['result'],dict) else None
        if recorded is not None and set(files)!=set(recorded):raise ValueError('Parent manifest mismatch')
        hashes={};inherit=[];superseded=[];dropped=[]
        for n,old in files.items():
            dest=source_path(root,n);src=source_path(candidate,n)
            if not src.is_file():raise ValueError('Parent candidate incomplete, missing file: '+n)
            candidate_hash=digest(src.read_bytes())
            if recorded is not None and candidate_hash!=recorded[n]:raise ValueError('Parent candidate changed: '+n)
            hashes[n]=candidate_hash
            actual=digest(dest.read_bytes()) if dest.is_file() else None
            drifted=actual!=old or (old is None and dest.exists())
            if not drifted:inherit.append(n)
            elif not deterministic:raise ValueError('Source changed since parent: '+n)
            elif n in edit_files:superseded.append(n)
            else:dropped.append(n)
        return {'candidate':candidate,'files':files,'hashes':hashes,'inherit':inherit,'superseded':superseded,'dropped':dropped,'status':row['status']}
    # ワークスペースはローカル設定に登録済みの名前だけを受け付ける。
    # 任意パスをリクエストから受け取らないことで、対象範囲の拡大を防ぐ。
    # 開発機能自体も設定で有効化されていなければここで止まる（権限ゲート）。
    def workspace_root(self,workspace):
        cfg=self.config.get('development',{})
        if not cfg.get('enabled',False):raise ValueError('Development disabled; enable locally')
        roots=cfg.get('workspaces',{'self':str(self.base)})
        if not isinstance(roots,dict):raise ValueError('development.workspaces must be an object')
        if not isinstance(workspace,str) or workspace not in roots:raise ValueError('Workspace not registered locally')
        registered=Path(roots[workspace])
        root=(registered if registered.is_absolute() else self.base/registered).resolve()
        if not root.is_dir():raise ValueError('Workspace unavailable')
        return root
    # 一覧・読み取りは allow_source_read の明示許可が前提。隠しディレクトリ、
    # 拒否名、リンク先が外へ出るディレクトリは辿らず、件数にも上限を置く。
    def workspace_files(self,workspace='self'):
        root=self.workspace_root(workspace)
        if not self.config.get('development',{}).get('allow_source_read',False):raise ValueError('Source listing/reading disabled; enable locally')
        names=[]
        for dirname,dirs,files in os.walk(root,followlinks=False):
            dirs[:]=sorted(d for d in dirs if not d.startswith('.') and d.lower() not in DENY and not (Path(dirname)/d).is_symlink() and (Path(dirname)/d).resolve().is_relative_to(root) and not (root==self.base.resolve().parent and Path(dirname)==root and d==self.base.name))
            for name in sorted(files):
                path=Path(dirname)/name;relative=path.relative_to(root).as_posix()
                try:
                    if source_path(root,relative).is_file() and path.stat().st_size<=MAX_FILE:names.append(relative)
                except (ValueError,OSError):continue
                if len(names)>=500:return {'workspace':workspace,'files':names,'truncated':True}
        return {'workspace':workspace,'files':names,'truncated':False}
    def read_source(self,workspace,name,start=1,end=120):
        root=self.workspace_root(workspace)
        if not self.config.get('development',{}).get('allow_source_read',False):raise ValueError('Source reading disabled; enable locally')
        path=source_path(root,name)
        if not path.is_file() or path.stat().st_size>MAX_FILE:raise ValueError('File missing or too large')
        if type(start)!=int or type(end)!=int or not 1<=start<=end or end-start>399:raise ValueError('Read at most 400 lines')
        lines=path.read_text(encoding='utf-8').splitlines(keepends=True);text=''.join(lines[start-1:end])
        if len(text)>24000:raise ValueError('Line range too large; narrow the request')
        return {'workspace':workspace,'file':name,'start':start,'end':min(end,len(lines)),'total_lines':len(lines),'text':text}
