"""Standalone offline release guard. Copy outside the application before self-editing.
Local approval only: interactive CLI, or the Web UI on an allowed network
(localhost/LAN/VPN, no proxy) which calls approve(confirmed=True) after the
human reviewed the diff. Never exposed via MCP. Python standard library.
"""
import argparse, hashlib, json, shutil, sqlite3, sys, time, uuid, socket, os, subprocess, re
from pathlib import Path, PurePosixPath

# 役割: 候補(自己改修・外部プロジェクト改修)を正式反映する最後の門番。本体とは別に置き、
# ローカルの対話コマンド、または許可ネットワーク上のWeb UI承認からだけ使う。MCPからは到達できず、リモートのAIが自分の変更を
# 自分で承認・反映することはできない。承認は人が差分を見てAPPROVEと打つ行為に結び付ける。
# ハッシュは「承認した中身」と「反映する中身」が同一であることの証明に使う。
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

# コンソールへの安全な出力。Windowsのcp932コンソールではen-dash等cp932に無い文字を
# printできずUnicodeEncodeErrorになる。差分や検証結果のような任意テキストの表示で
# 正式反映自体を失敗させないよう、出力先の符号化で表せない文字は置換して出す。
# 置換されるのは画面表示だけで、差分ファイルとハッシュ照合には影響しない。
def safe_print(text=''):
    stream=sys.stdout;encoding=getattr(stream,'encoding',None) or 'utf-8'
    data=(str(text)+'\n').encode(encoding,errors='replace');buffer=getattr(stream,'buffer',None)
    if buffer is not None:buffer.write(data);buffer.flush()
    else:stream.write(data.decode(encoding,errors='replace'))

# 対象パスの検証。絶対パス・親参照・隠し要素・設定/鍵/DB等の保護対象・シンボリックリンク経由の
# 脱出をすべて拒否する。候補が触れてよいのは通常のソースファイルだけ。
def safe_path(root,name):
    if not isinstance(name,str) or not name or any(c in name for c in ('\\',':','\x00')):raise ValueError('Invalid path')
    p=PurePosixPath(name)
    if p.is_absolute() or any(x in ('..','.') or x.startswith('.') or x.rstrip(' .')!=x or x.lower() in ('config.json','config.local.json','start.local.bat','api-key.txt','chats.sqlite3','ollama','venv','secrets','credentials') for x in p.parts):raise ValueError('Protected path: '+name)
    dest=root/p.as_posix()
    if not dest.resolve().is_relative_to(root.resolve()) or any(x.is_symlink() for x in [dest,*dest.parents] if x!=root and x.is_relative_to(root)):raise ValueError('Invalid source path')
    return dest

# 自己反映の前に本体が停止しているか確認する。稼働中に差し替えると、旧コードと新コードが
# 混ざった状態で動き続ける恐れがある。確認できない場合は安全側に倒して止める(fail-closed)。
def stopped():
    if os.name=='nt':
        # A connect timeout can be caused by TIME_WAIT / SYN_SENT, not a listener.
        result=subprocess.run(['netstat','-ano','-p','tcp'],capture_output=True,text=True,errors='replace',timeout=10)
        if result.returncode!=0:raise RuntimeError('Cannot confirm listener stopped: netstat failed')
        for line in result.stdout.splitlines():
            fields=line.split()
            if len(fields)>=5 and fields[0].upper()=='TCP' and fields[1].endswith(':8765'):
                # Windows netstat state is LISTENING; a wildcard remote is also fail-closed.
                if fields[3].upper()=='LISTENING' or fields[2].endswith(':0') and fields[3].upper() not in ('TIME_WAIT','SYN_SENT'):
                    raise RuntimeError('Stop Local AI Studio before apply or rollback')
        return
    try:
        with socket.create_connection(('127.0.0.1',8765),timeout=2):pass
    except ConnectionRefusedError:return
    except OSError as e:
        if getattr(e,'winerror',None)==10061:return
        raise RuntimeError('Cannot confirm listener stopped') from e
    raise RuntimeError('Stop Local AI Studio before apply or rollback')

# ジョブのマニフェスト読み込み。ID形式と対象ファイルの安全性をここでも再検証する
# (マニフェスト自体が改竄されていても保護対象へは届かないように)。
def load(base,id):
    if len(id)!=32 or any(c not in '0123456789abcdef' for c in id):raise ValueError('Invalid job ID')
    folder=base/'.localai-work'/id;manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'));root=Path(manifest['root']).resolve();files=manifest['files'];candidate=folder/'candidate'
    if not root.is_dir() or not candidate.is_dir() or not isinstance(files,dict):raise ValueError('Invalid manifest')
    for name in files:safe_path(root,name);safe_path(candidate,name)
    return folder,root,files,candidate

# 候補が「消す」と宣言したファイル。宣言の無い欠落は、消す意図ではなく壊れた候補とみなす。
def load_deleted(folder,files):
    names=json.loads((folder/'manifest.json').read_text(encoding='utf-8')).get('deleted',[])
    if not isinstance(names,list) or any(n not in files for n in names):raise ValueError('Invalid manifest')
    return set(names)

# 候補を作った後に変わった指示書（自律作業設計 §84）。古い規約で書いた候補を、
# 新しい規約の上へそのまま反映しないため。記録の無い旧版の候補では確かめられない。
def changed_rules(folder):
    manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'));top=manifest.get('instruction_root');files=manifest.get('project_instructions')
    if not top or not isinstance(files,list):return []
    known={str(f.get('path')).casefold() for f in files}
    changed=[f['path'] for f in files if f.get('sha256') and digest(Path(top)/f['path'])!=f['sha256']]
    for directory in manifest.get('instruction_directories',[]):
        for name in ('CLAUDE.md','AGENTS.md','Agents.md'):
            added=(Path(directory)/name).as_posix()
            if added.casefold() not in known and (Path(top)/added).is_file():known.add(added.casefold());changed.append(added)
    return changed

# 候補の中身。残すファイルはハッシュ、消すファイルは None。どちらでもなければ None を返す。
def candidate_state(candidate,files,deleted):
    hashes={n:digest(safe_path(candidate,n)) for n in files}
    if any((v is None)!=(n in deleted) for n,v in hashes.items()) or any(safe_path(candidate,n).exists() for n in deleted):return None
    return hashes

# 承認できるのは検証を終えてレビュー待ちになった候補だけ。未完了ジョブの先行承認を防ぐ。
def completed(base,id):
    db=sqlite3.connect(base/'chats.sqlite3')
    try:
        row=db.execute('SELECT status,result FROM dev_jobs WHERE id=?',(id,)).fetchone()
        # 却下の記録は全ての反映経路（CLI・画面・チャット）で効かせるため、ここで見る。
        known=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dev_job_rejections'").fetchone()
        rejected=known and db.execute('SELECT 1 FROM dev_job_rejections WHERE job_id=?',(id,)).fetchone()
    finally:db.close()
    if rejected:raise RuntimeError('却下済みの候補は正式反映できません。候補を継承して新しいジョブを作ってください')
    if not row or row[0]!='needs_review' or not row[1]:raise RuntimeError('Only a completed review candidate can be approved')
    return json.loads(row[1])

# 一時ファイル経由の置換で、途中失敗しても宛先が半端な内容にならないようにする。
def atomic_copy(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True);temp=dst.with_name(dst.name+'.localai-'+uuid.uuid4().hex+'.tmp')
    try:shutil.copy2(src,temp);temp.replace(dst)
    finally:
        if temp.exists():temp.unlink()

# ローカル承認。差分全文を表示し、差分ハッシュと候補ハッシュがジョブ記録と一致する場合のみ、
# 人のAPPROVE入力を受け付ける。承認記録はそのハッシュ群に結び付け、後のすり替えを検出する。
def approve(base,id,confirmed=False):
    result=completed(base,id);folder,root,files,candidate=load(base,id)
    if result['verification']['status']=='fail':raise RuntimeError('Verification failed')
    safe_print(f"Diff: {folder/'changes.diff'}");safe_print('Verification: '+json.dumps(result['verification'],ensure_ascii=False))
    safe_print(f'Candidate: {candidate}')
    for name in sorted(load_deleted(folder,files)):safe_print('消すファイル: '+name)
    # Display the full diff, then bind approval to hashes of the reviewed files.
    # 差分全文はcp932に無い文字を含み得るため、表示はsafe_print経由にする。
    diff=(folder/'changes.diff').read_text(encoding='utf-8');safe_print(diff)
    if hashlib.sha256(diff.encode('utf-8')).hexdigest()!=result.get('diff_hash'):raise RuntimeError('Diff changed after job')
    # 承認対象を内容ハッシュで固定する。承認後に候補が変われば反映時に不一致で止まる。
    deleted=load_deleted(folder,files);hashes=candidate_state(candidate,files,deleted)
    if hashes is None or hashes!=result.get('candidate_hashes'):raise RuntimeError('Candidate changed since job')
    # confirmed=True は許可ネットワーク上のWeb UIで人が差分確認後に承認した場合のみ。
    if not confirmed and input('After reviewing changes and required tests, type APPROVE: ')!='APPROVE':raise RuntimeError('Not approved')
    if hashes!=candidate_state(candidate,files,deleted):raise RuntimeError('Candidate changed during review')
    (folder/'approved-result.json').write_text(json.dumps({'job_id':id,'candidate_hashes':hashes},indent=2),encoding='utf-8')

# 反映先がアプリ本体に触れるか。本体そのもの・本体の親(プロジェクトルート)だけでなく、
# 本体配下のサブディレクトリ(studio/・static/等)をワークスペースにした場合も本体の
# コード差し替えになるため、どちら向きの包含でも停止確認の対象にする。
def touches_app(base,root):
    base=base.resolve();root=root.resolve()
    return root.is_relative_to(base) or base.is_relative_to(root)

# 反映の記録。書きかけの記録が残ると復旧の手がかりを失うので、一時ファイルに書き、
# ディスクへ届いてから置き換える。
def write_journal(folder,journal):
    target=folder/'promotion.json';temp=folder/('promotion.json.'+uuid.uuid4().hex+'.tmp')
    try:
        with open(temp,'w',encoding='utf-8') as f:f.write(json.dumps(journal,indent=2));f.flush();os.fsync(f.fileno())
        temp.replace(target)
    finally:
        if temp.exists():temp.unlink()

def read_journal(folder):
    file=folder/'promotion.json'
    if not file.is_file():return None
    try:journal=json.loads(file.read_text(encoding='utf-8'))
    except ValueError as e:raise RuntimeError('反映の記録を読めません。手で確認してください: '+str(file)) from e
    if not isinstance(journal,dict) or not isinstance(journal.get('changed'),list):raise RuntimeError('反映の記録が壊れています。手で確認してください: '+str(file))
    return journal

# 置き換えの途中で落ちたとき、atomic_copy の一時ファイルだけが残ることがある。この
# 道具が付けた名前のものだけを消す。
def remove_leftovers(path):
    if not path.parent.is_dir():return
    for item in path.parent.iterdir():
        if item.is_file() and item.name.startswith(path.name+'.localai-') and item.name.endswith('.tmp'):item.unlink()

# 正式反映。承認済みハッシュと現行ファイル・候補の両方を照合し、想定外の変更があれば止める。
# 自分自身への反映だけ本体停止を要求し、外部プロジェクトへの反映は稼働中でも許す。
# 記録(promotion.json)の状態は applying → promoted。途中で失敗したら rolled_back(元へ
# 戻した)か recovery_required(要復旧)にし、成功とも未反映とも書かない。
def promote(base,id,require_stopped=True):
    folder,root,files,candidate=load(base,id)
    # Only self-promotion needs the app stopped; an external project's
    # candidate can be promoted while Local AI Studio keeps running.
    # Web UI経由は本体稼働中でも反映できる (require_stopped=False)。
    # 稼働中プロセスは旧コードのまま動き続けるため、反映後は再起動が必要。
    if require_stopped and touches_app(base,root):stopped()
    previous=read_journal(folder)
    if previous and previous.get('status')=='promoted':raise RuntimeError('この候補は正式反映済みです')
    if previous and previous.get('status')!='rolled_back':raise RuntimeError('前回の正式反映が途中で止まっています。先に「元に戻す」（rollback）を行ってください')
    completed(base,id);approval=json.loads((folder/'approved-result.json').read_text(encoding='utf-8'))
    if approval.get('job_id')!=id:raise RuntimeError('Approval mismatch')
    # 反映前に現行・候補・承認記録の三者照合を済ませ、途中まで書いてから気付く事態を避ける。
    changed=[];deleted=load_deleted(folder,files)
    for name,old in files.items():
        dst=safe_path(root,name);src=safe_path(candidate,name);new=digest(src)
        if digest(dst)!=old or (old is None and dst.exists()):raise RuntimeError('Source changed: '+name)
        if (new is None)!=(name in deleted) or (name in deleted and src.exists()) or approval['candidate_hashes'].get(name,'')!=new:raise RuntimeError('Candidate changed: '+name)
        if new!=old:changed.append(name)
    rules=changed_rules(folder)
    if rules:raise RuntimeError('候補を作った後に指示書が変わったため、反映していません: '+', '.join(rules)+'。この候補を継承した修正ジョブで、新しい指示書に合わせて作り直してください')
    # 記録を書く前に落ちた残りのバックアップは、元のファイルに触れていないので作り直す。
    backup=folder/'backup';backup.mkdir(exist_ok=True)
    for name in changed:
        if files[name] is not None:
            atomic_copy(safe_path(root,name),safe_path(backup,name))
            if digest(safe_path(backup,name))!=files[name]:raise RuntimeError('Backup failed: '+name)
    # Journal precedes replacement, allowing rollback even after an interrupted promotion.
    journal={'root':str(root),'changed':changed,'original_hashes':files,'candidate_hashes':approval['candidate_hashes'],'status':'applying','started_at':time.time()}
    write_journal(folder,journal)
    try:
        # 置いてから消す。改名の途中で落ちても、新旧どちらかの中身は必ず残る。
        for name in changed:
            if name not in deleted:atomic_copy(safe_path(candidate,name),safe_path(root,name))
        for name in changed:
            if name in deleted:safe_path(root,name).unlink()
        # 書けたつもりで終わらせず、置いた中身を読み直して確かめてから反映済みにする。
        for name in changed:
            if digest(safe_path(root,name))!=approval['candidate_hashes'][name]:raise RuntimeError('反映した中身が候補と一致しません: '+name)
        write_journal(folder,{**journal,'status':'promoted'})
    except Exception as error:
        # 稼働中反映 (require_stopped=False) の自動ロールバックで停止確認を
        # 要求すると、稼働中ゆえにロールバック自体が失敗してしまう。
        try:rollback(base,id,require_stopped=require_stopped)
        except Exception as again:
            raise RuntimeError('正式反映に失敗し、元に戻すこともできませんでした。要復旧です。原因を取り除いてから「元に戻す」を行ってください。反映: '+str(error)+' / 復旧: '+str(again)) from error
        raise RuntimeError('正式反映に失敗したため、元に戻しました: '+str(error)) from error
    safe_print(f'Promoted. Backup: {backup}')

# 反映の取り消し。現行が「反映前」か「反映後」のどちらかである場合のみ戻し、第三の変更が
# 入っていたら上書きせず止める。バックアップ自体のハッシュも戻す前に検証する。
# 途中で落ちても、同じ操作をもう一度行えば続きから戻せる。
def rollback(base,id,require_stopped=True):
    folder,root,files,candidate=load(base,id)
    if require_stopped and touches_app(base,root):stopped()
    journal=read_journal(folder);backup=folder/'backup'
    if journal is None:raise RuntimeError('正式反映の記録がありません。元に戻すものはありません')
    if journal.get('status')=='rolled_back':raise RuntimeError('この候補は、すでに元に戻しています')
    try:
        for name in journal['changed']:
            current=digest(safe_path(root,name));old=journal['original_hashes'][name];new=journal['candidate_hashes'][name]
            if current not in (old,new):raise RuntimeError('反映の後に変更されたファイルがあるため、元に戻せません。上書きはしていません: '+name+'。反映する前の内容は '+str(backup)+' にあります')
            if old is not None and digest(safe_path(backup,name))!=old:raise RuntimeError('反映する前の控えが無いか壊れているため、元に戻せません: '+name)
        # ここから書き換える。落ちたときに「反映済み」と読まれないよう、先に記録する。
        write_journal(folder,{**journal,'status':'rolling_back'})
        for name in journal['changed']:
            dest=safe_path(root,name);old=journal['original_hashes'][name]
            if old is None:
                if dest.exists():dest.unlink()
            else:atomic_copy(safe_path(backup,name),dest)
            remove_leftovers(dest)
            if digest(dest)!=old:raise RuntimeError('元に戻した中身が一致しません: '+name)
    except Exception as error:
        # 反映済みのまま何も変えていないときは、反映済みの記録を残す。
        current=read_journal(folder) or journal
        if current.get('status')!='promoted':write_journal(folder,{**journal,'status':'recovery_required','error':str(error)[:500]})
        raise
    write_journal(folder,{**{k:v for k,v in journal.items() if k!='error'},'status':'rolled_back','rolled_back_at':time.time()});safe_print('Restored sources; DB rollback is separate.')

# 入口はローカルCLIのみ。approve/promote/rollbackのいずれも対話端末での実行を前提とする。
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',required=True,type=Path);p.add_argument('action',choices=['approve','promote','rollback']);p.add_argument('id');a=p.parse_args();{'approve':approve,'promote':promote,'rollback':rollback}[a.action](a.base.resolve(),a.id)
if __name__=='__main__':main()
