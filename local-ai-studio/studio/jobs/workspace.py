# -*- coding: utf-8 -*-
"""ワークスペース解決・ソース読み取り・親候補引き継ぎ（Jobs の mixin）。

対象はローカル設定に登録済みのワークスペースだけに限り、読み取りは
allow_source_read の明示許可が前提。親候補の引き継ぎ判定（parent_plan）は
「実ソースが進んだファイルを古い候補で巻き戻さない」ための要であり、
候補ハッシュ照合とドリフト判定をここに集約する。
"""
import json, os
from pathlib import Path
from .paths import ACTIVE, DENY, MAX_FILE, JobInProgress, digest, require_editable_file, safe_name, source_path
from ..remote_ops.masking import mask_secrets
from ..permission_status import effective_permission

# 1回の返事に入れる行数と文字数。探索全体の上限ではなく、続きは next_start で読む。
MAX_LINES=400
MAX_TEXT=24000


def line_range(start,end):
    """行の範囲を確かめる。直せない指定だけを、直し方と一緒に断る。

    モデルは0から数えて頼むことが多い。0は「先頭から」としか読めないので、
    1行目からとして扱い、返事の start に実際の行番号を入れる。
    """
    if type(start)!=int or type(end)!=int:
        raise ValueError('start と end は整数の行番号で指定する')
    first=1 if start==0 else start
    if not 1<=first<=end:
        raise ValueError('行番号は1から数える。start は1以上、end は start 以上にする'
                         '（例: start=1, end=400。受け取った値: start=%d, end=%d）'%(start,end))
    return first,end


def take_lines(lines,start,end):
    """範囲のうち、1回の返事に入る分と、続きの行番号を返す（黙って切らない）。"""
    last=min(end,len(lines));text='';actual=start-1
    for i in range(start-1,min(last,start-1+MAX_LINES)):
        if text and len(text)+len(lines[i])>MAX_TEXT:break
        text+=lines[i];actual=i+1
    return text,actual,(actual+1 if actual<last else None)


class JobWorkspaceMixin:
    # 候補ソースの読み取りも設定で明示許可された場合のみ。対象はそのジョブの
    # manifest に記録された範囲内に限り、行数・文字数にも上限を設ける。
    def candidate_source(self,id,name,start=1,end=120):
        row=self.get(id)
        if not effective_permission(self.config.get('development',{}),'allow_source_read'):raise ValueError('Source reading disabled')
        start,end=line_range(start,end)
        folder=self.base/'.localai-work'/id;active=row['status'] in ACTIVE
        if active and not (folder/'manifest.json').is_file():raise JobInProgress(id,row['status'])
        manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        name=safe_name(name)
        if name not in manifest['files']:raise ValueError('File outside candidate scope')
        path=source_path(folder/'candidate',name)
        if name in manifest.get('deleted',[]):raise ValueError('この候補で消すファイルです。元の内容は差分で確認してください: '+name)
        lines=path.read_text(encoding='utf-8').splitlines(keepends=True);text,actual_end,more=take_lines(lines,start,end)
        # 作っている途中の候補には、直す前の中身がそのまま入っていることがある（§98）。
        state={'status':row['status'],**({'note':'候補を作っている途中。直す前の中身のことがある'} if active else {})}
        return {'id':id,**state,'file':name,'start':start,'end':actual_end,'total_lines':len(lines),'text':text,
                'truncated':more is not None,'next_start':more}
    def deterministic_patch_enabled(self):
        return effective_permission(self.config.get('development',{}),'allow_deterministic_patch')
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
        # 消すと宣言したファイルだけは、候補に無いのが正しい（A-02）。
        deleted=manifest.get('deleted',[])
        if not isinstance(deleted,list) or any(n not in files for n in deleted):raise ValueError('Parent manifest mismatch')
        hashes={};inherit=[];superseded=[];dropped=[]
        for n,old in files.items():
            dest=source_path(root,n);src=source_path(candidate,n)
            if n in deleted and src.exists():raise ValueError('Parent candidate changed: '+n)
            if n not in deleted and not src.is_file():raise ValueError('Parent candidate incomplete, missing file: '+n)
            candidate_hash=None if n in deleted else digest(src.read_bytes())
            if recorded is not None and candidate_hash!=recorded[n]:raise ValueError('Parent candidate changed: '+n)
            hashes[n]=candidate_hash
            actual=digest(dest.read_bytes()) if dest.is_file() else None
            drifted=actual!=old or (old is None and dest.exists())
            if not drifted:inherit.append(n)
            elif not deterministic:raise ValueError('Source changed since parent: '+n)
            elif n in edit_files:superseded.append(n)
            # 削除だけを黙って落とすと、改名の新しい側だけが残る。止めて知らせる。
            elif n in deleted:raise ValueError('親候補で消したファイルが、元の場所で変わっています。新しいジョブで作り直してください: '+n)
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
        if not isinstance(workspace,str) or workspace not in roots:raise ValueError('Workspace not registered locally: workspace は登録名で指定する（フォルダ名ではない）。省略すると Local AI Studio 自身（self）が対象になる')
        registered=Path(roots[workspace])
        root=(registered if registered.is_absolute() else self.base/registered).resolve()
        if not root.is_dir():raise ValueError('Workspace unavailable')
        return root
    # 一覧・読み取りは allow_source_read の明示許可が前提。隠しディレクトリ、
    # 拒否名、リンク先が外へ出るディレクトリは辿らず、件数にも上限を置く。
    # excluded に list を渡すと、許可範囲のフォルダにあるのに読ませない
    # ファイル（名前・種類・大きさによる）も集める。名前は外へ出さないこと。
    def _all_workspace_files(self,root,excluded=None):
        # 許可範囲の全ファイル名を決定的順序で集める。走査自体は資源
        # 予算（20000件）で有界化し、超過は truncated として明示する。
        names=[];truncated=False
        for dirname,dirs,files in os.walk(root,followlinks=False):
            dirs[:]=sorted(d for d in dirs if not d.startswith('.') and d.lower() not in DENY and not (Path(dirname)/d).is_symlink() and (Path(dirname)/d).resolve().is_relative_to(root) and not (root==self.base.resolve().parent and Path(dirname)==root and d==self.base.name))
            for name in sorted(files):
                path=Path(dirname)/name;relative=path.relative_to(root).as_posix()
                try:
                    allowed=source_path(root,relative).is_file() and path.stat().st_size<=MAX_FILE
                except (ValueError,OSError):allowed=False
                if not allowed:
                    if excluded is not None:excluded.append(relative)
                    continue
                names.append(relative)
                if len(names)>=20000:truncated=True;break
            if truncated:break
        return sorted(names),truncated
    def workspace_files(self,workspace='self',cursor=None,limit=500):
        # E/V: 一覧はカーソルで続きを取得できる。固定500件で調査対象
        # 全体を切らない。総数と続き位置を明示する。
        root=self.workspace_root(workspace)
        if not effective_permission(self.config.get('development',{}),'allow_source_read'):raise ValueError('Source listing/reading disabled; enable locally')
        if type(limit)!=int or not 1<=limit<=500:raise ValueError('limit must be an integer 1-500')
        if cursor is not None and not isinstance(cursor,str):raise ValueError('cursor must be a string')
        names,scan_truncated=self._all_workspace_files(root)
        rest=[n for n in names if cursor is None or n>cursor]
        page=rest[:limit]
        next_cursor=page[-1] if len(rest)>limit else None
        return {'workspace':workspace,'files':page,'total':len(names),
                'truncated':bool(next_cursor or scan_truncated),
                'scan_truncated':scan_truncated,'next_cursor':next_cursor}
    def search_workspace(self,workspace='self',terms=None,directory=None,max_hits=50,cursor=None):
        # E/V: 許可範囲のリテラル全文検索。一致行・位置・続きカーソルを
        # 返し、秘密・許可外は既存の読取境界（source_path/DENY）で拒否する。
        root=self.workspace_root(workspace)
        if not effective_permission(self.config.get('development',{}),'allow_source_read'):raise ValueError('Source listing/reading disabled; enable locally')
        if not isinstance(terms,list) or not 1<=len(terms)<=4 or any(not isinstance(t,str) or not 2<=len(t.strip())<=64 or not t.isprintable() for t in terms):
            raise ValueError('terms requires 1-4 literal strings of 2-64 characters')
        if type(max_hits)!=int or not 1<=max_hits<=50:raise ValueError('max_hits must be an integer 1-50')
        cur_path,cur_line=None,0
        if cursor:
            cur_path,_,cur_l=str(cursor).rpartition(':')
            try:cur_line=int(cur_l)
            except ValueError:raise ValueError('Invalid cursor')
        names,scan_truncated=self._all_workspace_files(root)
        if directory:
            prefix=directory.strip('/')+'/'
            names=[n for n in names if n.startswith(prefix)]
        matches=[];scanned=0;skipped=0;truncated=scan_truncated
        for rel in names:
            if scanned>=4000:truncated=True;break
            scanned+=1
            try:
                body=source_path(root,rel).read_text(encoding='utf-8')
            except (ValueError,OSError,UnicodeError):
                skipped+=1;continue
            for i,line in enumerate(body.splitlines(),1):
                if cur_path is not None and (rel<cur_path or (rel==cur_path and i<=cur_line)):continue
                for term in terms:
                    if term in line:
                        matches.append({'path':rel,'line':i,'term':term,'excerpt':mask_secrets(line.strip())[:300]})
                        break
                if len(matches)>=max_hits:truncated=True;break
            if len(matches)>=max_hits:break
        next_cursor=None
        if truncated and matches:
            last=matches[-1];next_cursor='%s:%d'%(last['path'],last['line'])
        return {'workspace':workspace,'matches':matches,'scanned_files':scanned,
                'skipped':skipped,'truncated':truncated,'next_cursor':next_cursor}
    def read_source(self,workspace,name,start=1,end=120):
        root=self.workspace_root(workspace)
        if not effective_permission(self.config.get('development',{}),'allow_source_read'):raise ValueError('Source reading disabled; enable locally')
        path=source_path(root,name)
        if not path.is_file():
            # フォルダ名を落とした指定が多い。探し直さずに済むよう、読める中から
            # 同じ名前の場所を返す（読ませないファイルの名前は出さない）。
            last=name.rsplit('/',1)[-1].lower()
            same=[n for n in self._all_workspace_files(root)[0] if n.rsplit('/',1)[-1].lower()==last][:5]
            if same:raise ValueError('File not found: '+name+' (a file with this name exists in this workspace at: '+', '.join(same)+' — read that path)')
        require_editable_file(path,name)
        start,end=line_range(start,end)
        lines=path.read_text(encoding='utf-8').splitlines(keepends=True)
        # E/V: 文字数上限で拒否せず、収まる行まで供給して続き位置を
        # 明示する（黙った切り捨てはしない）。
        text,actual_end,more=take_lines(lines,start,end)
        return {'workspace':workspace,'file':name,'start':start,'end':actual_end,
                'total_lines':len(lines),'text':text,'truncated':more is not None,
                'next_start':more}
