// Local AI Studio 開発管理画面: 作業（1つの目的のための調査と修正）の受付・状態・停止（設計ID AD-02・I-03）。
// どの入口から始めたものも同じ一覧に出す。状態はサーバが記録から決めたものだけを表示する。
const workStates={running:'実行中',stopping:'停止中',stopped:'止めた',awaiting_approval:'承認待ち',awaiting_review:'候補の確認待ち',empty:'まだ何も始めていない',unfinished:'最後の分が終わっていない',ended:'動いているものはない'};
const workBadges={running:'running',stopping:'running',stopped:'cancelled',awaiting_approval:'awaiting_review',awaiting_review:'awaiting_review',unfinished:'failed',ended:'completed'};
const workSources={mcp:'外部のAI',screen:'この画面',chat:'チャット'};
const workKinds={delegation:'調査',job:'修正',workflow:'開発計画',command:'調査コマンド',approval:'承認'};
const workGroups={running:'実行中',review:'候補の確認待ち',done:'終了',stopped:'取り消し済み',failed:'失敗',approval:'承認待ち'};
const workGroupBadges={running:'running',review:'awaiting_review',done:'completed',stopped:'cancelled',approval:'awaiting_review'};
const workItems=new Map();
let workLimit=10,workTicket=0,workLoading=false,workReadAt=0,workActive=false,workFailed=false,workSubmitting=false;
const workSeconds=v=>v<90?Math.round(v)+'秒':v<5400?Math.round(v/60)+'分':(v/3600).toFixed(1)+'時間';
function workNote(message){$('workNote').hidden=!message;text('workNote',message||'')}
const validWork=r=>!!r&&typeof r==='object'&&typeof r.work_id==='string'&&typeof r.status==='string'&&!!r.budget&&Number.isFinite(r.budget.used_seconds);
const workLines=v=>v.split('\n').map(x=>x.trim()).filter(Boolean);
// 分で受け取る。空欄は上限なし。サーバの範囲（60〜86400秒）と同じ範囲だけを通す。
function workMinutes(input){
  const v=input.value.trim();if(!v&&!input.validity?.badInput)return null;
  const minutes=Number(v);
  if(!Number.isInteger(minutes)||minutes<1||minutes>1440){input.setAttribute('aria-invalid','true');input.focus();throw Error('時間の上限は、1〜1440の整数（分）で入力してください')}
  input.removeAttribute('aria-invalid');return minutes*60;
}
// 頼む内容の検査。通らない欄を示して止める。
function workRequest(prompt,kind,files,workspace){
  const bad=(input,message)=>{input.setAttribute('aria-invalid','true');input.focus();throw Error(message)};
  for(const input of [prompt,files])input.removeAttribute('aria-invalid');
  const goal=prompt.value.trim(),names=workLines(files.value);
  if(!goal)bad(prompt,'頼むことを書いてください');
  if(kind.value==='job'&&!names.length)bad(files,'直すときは、変えるファイルを1行に1件ずつ書いてください');
  if(kind.value==='job'&&names.length>8)bad(files,'変えるファイルは8件までです（現在'+names.length+'件）');
  return {goal,job:kind.value==='job',files:names,workspace};
}
// 中身を始める。調査は委任、修正は候補ジョブの、今ある入口へ番号を付けて頼む。
function sendWork(workId,want,acceptance,carry){
  if(want.job)return post(apiBase+'/jobs',{goal:want.goal,files:want.files,workspace:want.workspace,mode:'auto',confirm:true,work_id:workId,...(carry?{parent_job_id:carry}:{})});
  return post('/api/v1/delegate',{role:'general',prompt:want.goal,workspace:want.workspace,async_mode:true,work_id:workId,...(want.files.length?{files:want.files}:{}),...(acceptance?{acceptance}:{}),...(carry?{session_id:carry}:{})});
}
function newWork(row){
  const box=node('details',null,'delegation'),head=node('summary'),state=badge('',''),title=node('strong'),meta=node('span',null,'muted subtle');
  const note=node('p'),facts=node('dl'),list=node('div',null,'workItems'),stop=node('button','すべて止める'),reopen=node('button','再開できるようにする');
  const after=node('div',null,'delegationAfter'),prompt=node('textarea'),kind=node('select'),files=node('textarea'),carry=node('input'),send=node('button','この作業で頼む');
  const limit=node('input'),change=node('button','上限を変える');
  const field=(label,control)=>{const l=node('label',label);l.append(control);return l};
  for(const [v,label] of [['delegation','調べる'],['job','直す（候補を作る）']]){const o=node('option',label);o.value=v;kind.append(o)}
  prompt.rows=files.rows=2;prompt.maxLength=8000;files.placeholder='studio/jobs.py';files.spellcheck=false;files.autocapitalize='off';
  carry.type='checkbox';carry.checked=true;const carryRow=node('label',null,'inline');carryRow.append(carry,'前の結果を引き継ぐ');
  limit.type='number';limit.min=1;limit.max=1440;limit.inputMode='numeric';limit.placeholder='空欄なら上限なし';
  for(const b of [stop,reopen,send,change])b.type='button';
  const ask=node('div',null,'delegationAfter');ask.append(field('次に頼むこと',prompt),field('種類',kind),field('ファイル（1行1件）',files),carryRow,send);
  after.append(ask,field('時間の合計の上限（分）',limit),change);after.hidden=true;
  head.append(state,' ',title,' ',meta);note.setAttribute('role','status');
  const item={row,box,state,title,meta,note,facts,list,stop,reopen,after,ask,prompt,kind,files,carry,carryRow,send,limit,change,rows:new Map(),next:{},read:null,sending:false};
  box.append(head,note,facts,list,stop,reopen,after);
  box.addEventListener('toggle',()=>{if(box.open)loadWork(item)});
  kind.onchange=()=>syncWorkCarry(item);
  stop.onclick=()=>stopWork(item);reopen.onclick=()=>changeWork(item,'reopen',{},'再開できるようにしました。止めたものは、もう一度頼んでください。');
  send.onclick=()=>askWork(item);change.onclick=()=>changeWorkLimit(item);
  return item;
}
function syncWorkCarry(item){item.carryRow.hidden=!(item.kind.value==='job'?item.next.parent_job_id:item.next.session_id)}
function syncWorkButtons(item){for(const b of [item.stop,item.reopen,item.send,item.change])b.disabled=item.sending}
function paintWork(item,row){
  const changed=item.read!==row.updated+row.status+row.total+row.budget.used_seconds;
  item.row=row;
  const name=(row.goal||row.work_id).slice(0,120),b=row.budget;
  item.state.textContent=workStates[row.status]||row.status;item.state.className='badge '+(workBadges[row.status]||'');
  item.title.textContent=name;
  item.meta.textContent=[workSources[row.source]||row.source,row.total+'件'+(row.running?'（実行中 '+row.running+'件）':''),'使った時間 '+workSeconds(b.used_seconds)+(b.limit_seconds==null?'':' / 上限 '+workSeconds(b.limit_seconds)),fmtDate(row.created)].join(' / ');
  item.stop.hidden=row.stopped_by!=null&&row.status!=='stopping';item.reopen.hidden=row.stopped_by==null;
  item.stop.setAttribute('aria-label','作業「'+name+'」をすべて止める');item.reopen.setAttribute('aria-label','作業「'+name+'」を再開できるようにする');
  item.ask.hidden=row.stopped_by!=null;syncWorkButtons(item);
  if(item.box.open&&changed)loadWork(item);
}
// 1件ごとの行。中身は、押したときに元の記録から読む。
function newWorkRow(r){
  const box=node('div',null,'workItem'),line=node('p'),state=badge('',''),label=node('span'),detail=node('span',null,'muted subtle'),open=node('button',r.kind==='job'?'ジョブを開く':r.kind==='command'?'出力を見る':'回答を見る'),body=node('pre');
  open.type='button';open.hidden=!r.id||!['job','command','delegation'].includes(r.kind);body.hidden=true;body.tabIndex=0;body.setAttribute('aria-label','内容（スクロール可能）');
  line.append(state,' ',label,' ',detail);box.append(line,open,body);
  open.onclick=()=>openWorkRow(r,open,body);
  return {box,state,label,detail,open};
}
async function openWorkRow(r,open,body){
  open.disabled=true;
  try{
    if(r.kind==='job'){await selectJob(r.id);$('jobTitle').focus();return}
    const d=await api(apiBase+(r.kind==='command'?'/isolated-runs/':'/delegations/')+encodeURIComponent(r.id));
    const found=r.kind==='command'?[d.stdout||d.stdout_tail,d.stderr||d.stderr_tail].filter(Boolean).join('\n'):d.answer||d.partial_answer;
    body.textContent=found||d.error||(d.status==='running'?'まだ内容はありません。':'内容は残っていません。');
  }catch(e){body.textContent='内容を取得できませんでした: '+e.message}
  finally{open.disabled=false}
  body.hidden=false;
}
function paintWorkRows(item,rows){
  const key=(r,i)=>r.id?r.kind+r.id:'n'+i+r.created,keep=new Set(rows.map(key));
  for(const [id,row] of item.rows)if(!keep.has(id)){row.box.remove();item.rows.delete(id)}
  rows.forEach((r,i)=>{
    let row=item.rows.get(key(r,i));if(!row){row=newWorkRow(r);item.rows.set(key(r,i),row)}
    row.state.textContent=workGroups[r.group]||r.group;row.state.className='badge '+(workGroupBadges[r.group]||'failed');
    row.label.textContent=(workKinds[r.kind]||r.kind)+': '+(r.label||r.id||'');
    row.detail.textContent=[r.workspace,r.used_seconds!=null?workSeconds(r.used_seconds):r.limit_seconds?'最長 '+workSeconds(r.limit_seconds):null,r.detail].filter(Boolean).join(' / ');
    row.open.setAttribute('aria-label',row.open.textContent+': '+row.label.textContent);
    if(item.list.children[i]!==row.box)item.list.insertBefore(row.box,item.list.children[i]||null);
  });
}
async function loadWork(item){
  if(item.loading)return;item.loading=true;item.list.setAttribute('aria-busy','true');
  if(!item.read)item.note.textContent='内容を読み込み中…';
  try{
    const d=await api(apiBase+'/works/'+encodeURIComponent(item.row.work_id));
    if(!validWork(d)||!Array.isArray(d.items))throw Error('作業の応答を読み取れませんでした');
    const b=d.budget,first=!item.read;
    item.read=item.row.updated+item.row.status+item.row.total+item.row.budget.used_seconds;item.next=d.next||{};
    const time=b.limit_seconds==null?'使った '+workSeconds(b.used_seconds)+'（上限なし）':['上限 '+workSeconds(b.limit_seconds),'使った '+workSeconds(b.used_seconds),b.reserved_seconds?'実行中の分 最長 '+workSeconds(b.reserved_seconds):null,'残り '+workSeconds(b.remaining_seconds)].filter(Boolean).join(' / ');
    const rows=[['頼んだこと',d.goal],['受け入れ条件',d.acceptance],['時間の合計',time],['作業の番号',d.work_id],['通信番号',d.http_request_id]].filter(x=>x[1]);
    item.facts.replaceChildren(...rows.flatMap(([k,v])=>[node('dt',k),node('dd',v)]));
    paintWorkRows(item,d.items);item.after.hidden=false;syncWorkCarry(item);
    // 書きかけの値は、読み直しで上書きしない。
    if(first)item.limit.value=b.limit_seconds==null?'':Math.round(b.limit_seconds/60);
    item.note.textContent=d.status==='stopped'?(d.stopped_by==='ai'?'AIが止めました。':'')+'続きを頼むには「再開できるようにする」を押してください。':d.status==='awaiting_approval'?'上の「承認待ち」で、内容を見て決めてください。':d.status==='awaiting_review'?'候補ができています。「ジョブを開く」で差分を確認してください。':b.remaining_seconds===0&&d.status!=='running'?'時間の上限を使い切りました。続けるには、上限を変えてください。':'';
  }catch(e){item.note.textContent='内容を取得できませんでした: '+e.message}
  finally{item.loading=false;item.list.removeAttribute('aria-busy')}
}
async function runWork(item,call){
  if(item.sending)return;item.sending=true;syncWorkButtons(item);
  try{await call()}catch(e){workNote('作業「'+item.title.textContent+'」: '+e.message)}
  finally{item.sending=false;syncWorkButtons(item);item.read=item.read&&'古い';await loadWorks()}
}
function stopWork(item){
  const name=item.title.textContent;
  if(item.sending||!confirm('作業「'+name+'」で動いているものを、すべて止めますか？止めたものは、続きからは再開できません。'))return;
  return runWork(item,async()=>{
    const d=await post(apiBase+'/works/'+encodeURIComponent(item.row.work_id)+'/cancel',{});
    const left=(Array.isArray(d?.stopped_items)?d.stopped_items:[]).filter(x=>!x.stopped);
    workNote(left.length?'作業「'+name+'」を止めていますが、まだ動いているものが'+left.length+'件あります。'+left.map(x=>(workKinds[x.kind]||x.kind)+(x.error?'（'+x.error+'）':'')).join('、'):'作業「'+name+'」を止めました。');
  });
}
function changeWork(item,action,data,done){
  return runWork(item,async()=>{await post(apiBase+'/works/'+encodeURIComponent(item.row.work_id)+'/'+action,data);workNote('作業「'+item.title.textContent+'」を'+done)});
}
function changeWorkLimit(item){
  let seconds;try{seconds=workMinutes(item.limit)}catch(e){workNote(e.message);return}
  return changeWork(item,'budget',{budget_seconds:seconds},seconds==null?'上限なしにしました。':'上限 '+workSeconds(seconds)+' にしました。');
}
function askWork(item){
  let want;try{want=workRequest(item.prompt,item.kind,item.files,item.row.workspace||'self')}catch(e){workNote(e.message);return}
  const carry=item.carry.checked&&(want.job?item.next.parent_job_id:item.next.session_id)||null;
  return runWork(item,async()=>{await sendWork(item.row.work_id,want,null,carry);item.prompt.value='';workNote('作業「'+item.title.textContent+'」で始めました。')});
}
$('workForm').onsubmit=async e=>{
  e.preventDefault();if(workSubmitting)return;
  let want,seconds;const workspace=$('workWorkspace').value.trim()||'self',acceptance=$('workAcceptance').value.trim();
  try{want=workRequest($('workGoal'),$('workKind'),$('workFiles'),workspace);seconds=workMinutes($('workLimit'))}catch(err){text('workFormStatus',err.message);return}
  workSubmitting=true;$('submitWork').disabled=true;text('workFormStatus','始めています…');let made=null;
  try{
    made=await post(apiBase+'/works',{goal:want.goal,workspace,...(acceptance?{acceptance}:{}),...(seconds==null?{}:{budget_seconds:seconds})});
    if(!validWork(made))throw Error('作業の応答を読み取れませんでした。「更新」で一覧を確認してください');
    await sendWork(made.work_id,want,acceptance,null);
    for(const id of ['workGoal','workAcceptance','workFiles'])$(id).value='';
    text('workFormStatus','');workNote('作業を始めました。');$('workNew').open=false;
  }catch(err){
    // 入れ物だけできたときは、同じものを二重に作らず、その中から頼み直せるようにする。
    text('workFormStatus','');workNote((made?'作業は作りましたが、中身を始められませんでした: ':'作業を始められませんでした: ')+err.message);
    if(made?.work_id){await loadWorks();const item=workItems.get(made.work_id);if(item){item.prompt.value=want.goal;item.kind.value=want.job?'job':'delegation';item.files.value=want.files.join('\n');item.box.open=true;$('workNew').open=false}}
  }finally{workSubmitting=false;$('submitWork').disabled=false;await loadWorks()}
};
async function loadWorks(){
  const ticket=++workTicket;workLoading=true;syncWorkListButtons();
  try{
    const found=await api(apiBase+'/works?limit='+workLimit);
    if(ticket!==workTicket)return;
    if(!found||!Array.isArray(found.works)||!found.works.every(validWork)||!Number.isFinite(found.total))throw Error('作業の一覧の応答を読み取れませんでした');
    const keep=new Set(found.works.map(r=>r.work_id));
    for(const [id,item] of workItems)if(!keep.has(id)){item.box.remove();workItems.delete(id)}
    found.works.forEach((row,i)=>{
      let item=workItems.get(row.work_id);if(!item){item=newWork(row);workItems.set(row.work_id,item)}
      paintWork(item,row);
      // 並びが同じなら動かさない。動かすと、開いた欄やフォーカスが外れる。
      const host=$('works');if(host.children[i]!==item.box)host.insertBefore(item.box,host.children[i]||null);
    });
    workActive=found.works.some(r=>r.running);
    $('workPanel').hidden=false;$('workEmpty').hidden=found.works.length>0;
    $('moreWorks').hidden=found.total<=found.works.length||workLimit>=100;
    if(workFailed){workFailed=false;workNote('')}
  }catch(e){
    if(ticket!==workTicket)return;
    // 再起動前の古い本体には、このAPIが無い。使えない欄は出さない。
    if(e.status===404){$('workPanel').hidden=true;return}
    // 権限が無くなったら、前の人の内容を残さない。
    if(e.status===401||e.status===403){for(const item of workItems.values())item.box.remove();workItems.clear();workActive=false;$('workPanel').hidden=true;return}
    workFailed=true;$('workPanel').hidden=false;
    workNote('作業の一覧を取得できませんでした: '+e.message+(workItems.size?' 表示中の一覧は前回のままです。':''));
  }finally{if(ticket===workTicket){workLoading=false;workReadAt=Date.now();syncWorkListButtons()}}
}
function syncWorkListButtons(){for(const id of ['refreshWorks','moreWorks'])$(id).disabled=workLoading;$('works').setAttribute('aria-busy',String(workLoading))}
$('refreshWorks').onclick=()=>{workNote('');loadWorks()};
$('moreWorks').onclick=()=>{workLimit=100;loadWorks()};
// 動いているものがあるときだけ5秒ごと、ほかは30秒ごとに読む（委任の欄と同じ）。
setInterval(()=>{if(signedIn&&$('autoRefresh').checked&&!document.hidden&&!workLoading&&Date.now()-workReadAt>=(workActive?5000:30000))loadWorks()},1000);
