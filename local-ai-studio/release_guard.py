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
    # Display the full diff, then bind approval to hashes of the reviewed files.
    # 差分全文はcp932に無い文字を含み得るため、表示はsafe_print経由にする。
    diff=(folder/'changes.diff').read_text(encoding='utf-8');safe_print(diff)
    if hashlib.sha256(diff.encode('utf-8')).hexdigest()!=result.get('diff_hash'):raise RuntimeError('Diff changed after job')
    # 承認対象を内容ハッシュで固定する。承認後に候補が変われば反映時に不一致で止まる。
    hashes={n:digest(safe_path(candidate,n)) for n in files}
    if any(v is None for v in hashes.values()) or hashes!=result.get('candidate_hashes'):raise RuntimeError('Candidate changed since job')
    # confirmed=True は許可ネットワーク上のWeb UIで人が差分確認後に承認した場合のみ。
    if not confirmed and input('After reviewing changes and required tests, type APPROVE: ')!='APPROVE':raise RuntimeError('Not approved')
    if hashes!={n:digest(safe_path(candidate,n)) for n in files}:raise RuntimeError('Candidate changed during review')
    (folder/'approved-result.json').write_text(json.dumps({'job_id':id,'candidate_hashes':hashes},indent=2),encoding='utf-8')

# 反映先がアプリ本体に触れるか。本体そのもの・本体の親(プロジェクトルート)だけでなく、
# 本体配下のサブディレクトリ(studio/・static/等)をワークスペースにした場合も本体の
# コード差し替えになるため、どちら向きの包含でも停止確認の対象にする。
def touches_app(base,root):
    base=base.resolve();root=root.resolve()
    return root.is_relative_to(base) or base.is_relative_to(root)

# 正式反映。承認済みハッシュと現行ファイル・候補の両方を照合し、想定外の変更があれば止める。
# 自分自身への反映だけ本体停止を要求し、外部プロジェクトへの反映は稼働中でも許す。
def promote(base,id,require_stopped=True):
    folder,root,files,candidate=load(base,id)
    # Only self-promotion needs the app stopped; an external project's
    # candidate can be promoted while Local AI Studio keeps running.
    # Web UI経由は本体稼働中でも反映できる (require_stopped=False)。
    # 稼働中プロセスは旧コードのまま動き続けるため、反映後は再起動が必要。
    if require_stopped and touches_app(base,root):stopped()
    completed(base,id);approval=json.loads((folder/'approved-result.json').read_text(encoding='utf-8'))
    if approval.get('job_id')!=id:raise RuntimeError('Approval mismatch')
    # 反映前に現行・候補・承認記録の三者照合を済ませ、途中まで書いてから気付く事態を避ける。
    changed=[]
    for name,old in files.items():
        dst=safe_path(root,name);src=safe_path(candidate,name);new=digest(src)
        if digest(dst)!=old or (old is None and dst.exists()):raise RuntimeError('Source changed: '+name)
        if not new or approval['candidate_hashes'].get(name)!=new:raise RuntimeError('Candidate changed: '+name)
        if new!=old:changed.append(name)
    backup=folder/'backup';backup.mkdir(exist_ok=False)
    for name in changed:
        if files[name] is not None:atomic_copy(safe_path(root,name),safe_path(backup,name))
    # Journal precedes replacement, allowing rollback even after an interrupted promotion.
    journal={'root':str(root),'changed':changed,'original_hashes':files,'candidate_hashes':approval['candidate_hashes'],'status':'applying','started_at':time.time()}
    jf=folder/'promotion.json';jf.write_text(json.dumps(journal,indent=2),encoding='utf-8')
    try:
        for name in changed:atomic_copy(safe_path(candidate,name),safe_path(root,name))
    except Exception:
        # 稼働中反映 (require_stopped=False) の自動ロールバックで停止確認を
        # 要求すると、稼働中ゆえにロールバック自体が失敗してしまう。
        rollback(base,id,require_stopped=require_stopped);raise
    journal['status']='promoted';jf.write_text(json.dumps(journal,indent=2),encoding='utf-8');safe_print(f'Promoted. Backup: {backup}')

# 反映の取り消し。現行が「反映前」か「反映後」のどちらかである場合のみ戻し、第三の変更が
# 入っていたら上書きせず止める。バックアップ自体のハッシュも戻す前に検証する。
def rollback(base,id,require_stopped=True):
    folder,root,files,candidate=load(base,id)
    if require_stopped and touches_app(base,root):stopped()
    jf=folder/'promotion.json';journal=json.loads(jf.read_text(encoding='utf-8'));backup=folder/'backup'
    for name in journal['changed']:
        current=digest(safe_path(root,name));old=journal['original_hashes'][name];new=journal['candidate_hashes'][name]
        if current not in (old,new):raise RuntimeError('Source changed since promotion: '+name)
        if old is not None and digest(safe_path(backup,name))!=old:raise RuntimeError('Backup invalid: '+name)
    for name in journal['changed']:
        dest=safe_path(root,name);old=journal['original_hashes'][name]
        if old is None:
            if dest.exists():dest.unlink()
        else:atomic_copy(safe_path(backup,name),dest)
    journal['status']='rolled_back';jf.write_text(json.dumps(journal,indent=2),encoding='utf-8');safe_print('Restored sources; DB rollback is separate.')

# 入口はローカルCLIのみ。approve/promote/rollbackのいずれも対話端末での実行を前提とする。
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',required=True,type=Path);p.add_argument('action',choices=['approve','promote','rollback']);p.add_argument('id');a=p.parse_args();{'approve':approve,'promote':promote,'rollback':rollback}[a.action](a.base.resolve(),a.id)
if __name__=='__main__':main()
