// Local AI Studio 開発管理画面: 裏で動く調査コマンドの状態・出力・取り消し（設計ID AK-01）。
// AIが隔離した環境で始めた長い命令を、頼んだ側が待つのをやめても、ここで見て止める。
const commandRunStates={running:'実行中',completed:'終了',time_limit:'時間の上限で停止',cancelled:'取り消し済み',unknown:'結果は不明',refused:'始められなかった',interrupted:'中断'};
const commandRunBadges={running:'running',completed:'completed',cancelled:'cancelled',interrupted:'interrupted'};
const commandRunItems=new Map();
let commandRunLimit=10,commandRunTicket=0,commandRunLoading=false,commandRunReadAt=0,commandRunActive=false,commandRunFailed=false;
const commandRunSeconds=v=>v<90?Math.round(v)+'秒':v<5400?Math.round(v/60)+'分':(v/3600).toFixed(1)+'時間';
function commandRunNote(message){$('commandRunNote').hidden=!message;text('commandRunNote',message||'')}
const validCommandRun=r=>!!r&&typeof r==='object'&&typeof r.execution_id==='string'&&typeof r.status==='string';
function newCommandRun(row){
  const box=node('details',null,'delegation'),head=node('summary'),state=badge('',''),title=node('strong'),meta=node('span',null,'muted subtle');
  const note=node('p'),facts=node('dl'),body=node('pre'),errors=node('pre'),more=node('button','続きを読む'),cancel=node('button','取り消し');
  head.append(state,' ',title,' ',meta);note.setAttribute('role','status');body.tabIndex=errors.tabIndex=0;
  body.setAttribute('aria-label','標準出力（スクロール可能）');errors.setAttribute('aria-label','標準エラー（スクロール可能）');
  more.type=cancel.type='button';more.hidden=body.hidden=errors.hidden=true;
  const item={row,box,state,title,meta,note,facts,body,errors,more,cancel,read:null,next:null,sending:false};
  box.append(head,note,facts,body,more,errors,cancel);
  box.addEventListener('toggle',()=>{if(box.open)loadCommandRun(item)});
  more.onclick=()=>loadCommandRun(item,item.next);cancel.onclick=()=>cancelCommandRun(item);
  return item;
}
function paintCommandRun(item,row){
  item.row=row;
  const running=row.status==='running',name=(row.command||row.execution_id).slice(0,120);
  item.state.textContent=commandRunStates[row.status]||row.status;
  // 終わったが0以外で終えたものを、成功の色にしない。
  item.state.className='badge '+(row.status==='completed'&&row.exit_code!==0?'needs_review':commandRunBadges[row.status]||'failed');
  item.title.textContent=name;
  item.meta.textContent=[row.workspace,row.status==='completed'?'終了コード '+row.exit_code:null,Number.isFinite(row.elapsed_seconds)?commandRunSeconds(row.elapsed_seconds)+(running?'（上限 '+commandRunSeconds(row.limit_seconds)+'）':''):null,fmtDate(row.created)].filter(Boolean).join(' / ');
  item.cancel.hidden=!running;item.cancel.disabled=item.sending;
  item.cancel.setAttribute('aria-label','調査コマンド「'+name+'」を取り消し');
  // 動いている間は出力が増えるので毎回、終わった後は1回だけ読む。
  if(item.box.open&&(running||item.read!==row.status))loadCommandRun(item);
}
async function loadCommandRun(item,offset=0){
  if(item.loading)return;item.loading=true;item.more.disabled=true;item.body.setAttribute('aria-busy','true');
  if(!item.read)item.note.textContent='内容を読み込み中…';
  try{
    const d=await api(apiBase+'/isolated-runs/'+encodeURIComponent(item.row.execution_id)+(offset?'?offset='+offset:''));
    if(!validCommandRun(d))throw Error('調査コマンドの応答を読み取れませんでした');
    const running=d.status==='running';
    item.read=d.status;
    const left=d.source?.not_copied&&Object.entries(d.source.not_copied).map(([k,v])=>k+' '+v+'件').join('、');
    const rows=[['候補',d.candidate_id],['写さなかったファイル',left],['実行の番号',d.execution_id],['通信番号',d.http_request_id]].filter(x=>x[1]);
    item.facts.replaceChildren(...rows.flatMap(([k,v])=>[node('dt',k),node('dd',v)]));
    const out=running?d.stdout_tail||'':d.stdout||'',err=running?d.stderr_tail||'':d.stderr||'';
    if(offset)item.body.append(out);else item.body.textContent=out;
    item.body.hidden=!item.body.textContent;
    if(!offset){item.errors.textContent=err;item.errors.hidden=!err}
    item.next=running?null:d.next_offset;item.more.hidden=!item.next;
    item.note.textContent=[d.error||d.note,running?(out||err)?'出力の終わりの部分です。':'まだ出力はありません。':d.output_available===false&&!['refused','interrupted'].includes(d.status)?'出力は残っていません。必要なら、もう一度動かしてください。':item.body.hidden&&item.errors.hidden&&d.output_available?'出力はありません。':''].filter(Boolean).join('。').replace(/。。/g,'。');
  }catch(e){item.note.textContent='内容を取得できませんでした: '+e.message}
  finally{item.loading=false;item.more.disabled=false;item.body.removeAttribute('aria-busy')}
}
async function cancelCommandRun(item){
  const name=item.title.textContent;
  if(item.sending||!confirm('調査コマンド「'+name+'」を取り消しますか？続きからは再開できません。'))return;
  item.sending=true;item.cancel.disabled=true;
  try{const d=await post(apiBase+'/isolated-runs/'+encodeURIComponent(item.row.execution_id)+'/cancel',{});commandRunNote(d?.cancelled?'調査コマンド「'+name+'」を取り消しました。':d?.status==='running'?'調査コマンド「'+name+'」に取り消しを伝えました。止まるまで少し時間がかかります。':'調査コマンド「'+name+'」は、取り消す前に終わっていました。')}
  catch(e){commandRunNote('調査コマンド「'+name+'」を取り消せませんでした: '+e.message)}
  finally{item.sending=false;await loadCommandRuns()}
}
async function loadCommandRuns(){
  const ticket=++commandRunTicket;commandRunLoading=true;syncCommandRunButtons();
  try{
    const found=await api(apiBase+'/isolated-runs?limit='+commandRunLimit);
    if(ticket!==commandRunTicket)return;
    if(!found||!Array.isArray(found.runs)||!found.runs.every(validCommandRun)||!Number.isFinite(found.total))throw Error('調査コマンドの一覧の応答を読み取れませんでした');
    const keep=new Set(found.runs.map(r=>r.execution_id));
    for(const [id,item] of commandRunItems)if(!keep.has(id)){item.box.remove();commandRunItems.delete(id)}
    found.runs.forEach((row,i)=>{
      let item=commandRunItems.get(row.execution_id);if(!item){item=newCommandRun(row);commandRunItems.set(row.execution_id,item)}
      paintCommandRun(item,row);
      // 並びが同じなら動かさない。動かすと、開いた欄やフォーカスが外れる。
      const host=$('commandRuns');if(host.children[i]!==item.box)host.insertBefore(item.box,host.children[i]||null);
    });
    commandRunActive=found.runs.some(r=>r.status==='running');
    // 使っていない人には、空の欄を見せない。
    $('commandRunPanel').hidden=!found.total;
    $('moreCommandRuns').hidden=found.total<=found.runs.length||commandRunLimit>=100;
    if(commandRunFailed){commandRunFailed=false;commandRunNote('')}
  }catch(e){
    if(ticket!==commandRunTicket)return;
    // 権限が無くなったら、前の人の内容を残さない。
    if([401,403,404].includes(e.status)){for(const item of commandRunItems.values())item.box.remove();commandRunItems.clear();commandRunActive=false;$('commandRunPanel').hidden=true;return}
    commandRunFailed=true;
    commandRunNote('調査コマンドの一覧を取得できませんでした: '+e.message+(commandRunItems.size?' 表示中の一覧は前回のままです。':''));
  }finally{if(ticket===commandRunTicket){commandRunLoading=false;commandRunReadAt=Date.now();syncCommandRunButtons()}}
}
function syncCommandRunButtons(){for(const id of ['refreshCommandRuns','moreCommandRuns'])$(id).disabled=commandRunLoading;$('commandRuns').setAttribute('aria-busy',String(commandRunLoading))}
$('refreshCommandRuns').onclick=()=>{commandRunNote('');loadCommandRuns()};
$('moreCommandRuns').onclick=()=>{commandRunLimit=100;loadCommandRuns()};
// 動いている命令があるときだけ5秒ごと、ほかは30秒ごとに読む（委任の欄と同じ）。
setInterval(()=>{if(signedIn&&$('autoRefresh').checked&&!document.hidden&&!commandRunLoading&&Date.now()-commandRunReadAt>=(commandRunActive?5000:30000))loadCommandRuns()},1000);
