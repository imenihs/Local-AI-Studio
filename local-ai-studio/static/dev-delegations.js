// Local AI Studio 開発管理画面: AIへの委任の状態・取り消し・続き・採否（設計ID AD-02）。
// 長い委任は、頼んだ側のAIが時間切れになっても動き続ける。いま何が動いて
// いるかをここで見て、不要なら止められるようにする。
const delegationRoles={planning:'計画',code:'コード作成',design:'設計',review:'レビュー',test_design:'テスト設計',general:'一般'};
const delegationStates={running:'実行中',complete:'完了',partial:'一部だけ完了',budget_exceeded:'時間切れ',model_idle:'モデルの応答なし',waiting_resource:'GPUの空き待ちで終了',format_error:'回答の形式エラー',cancelled:'取り消し済み',failed:'失敗',interrupted:'中断',rejected:'差し戻し'};
const delegationPhases={waiting_resource:'GPUの空き待ち',loading:'モデルの読み込み中',thinking:'考え中',generating:'回答を作成中',running_command:'コマンドを実行中',cancel_requested:'取り消し中'};
// 色分けは既存のジョブのバッジに合わせる。
const delegationBadges={running:'running',complete:'completed',partial:'needs_review',cancelled:'cancelled',rejected:'cancelled',interrupted:'interrupted'};
const delegationReasons={deadline_exceeded:'決めた時間内に終わりませんでした。',resource_wait_timeout:'GPUが空くのを待っている間に、時間切れになりました。',cancelled_by_caller:'取り消しました。',restart_interrupted:'Studioの再起動で中断しました。',start_failed:'始める前に失敗しました。',coverage_unconfirmed:'確認できていない範囲があります。',format_error:'回答が、決めた形式になりませんでした。',fetch_no_progress:'必要なファイルを読めませんでした。',fetch_exhausted:'追加で読める回数の上限に達しました。',model_idle:'モデルから一定時間、応答がありませんでした。',output_limit:'生成量の上限に達しました。',repeating:'考えが同じ文の繰り返しになったため止めました。',empty_response:'回答が空でした。',upstream_ended:'モデルの応答が途中で切れました。',model_error:'モデルの呼び出しに失敗しました。'};
const delegationOutcomes={adopted:'使った',partial:'一部だけ使った',rejected:'使わなかった'};
const delegationItems=new Map();
// 命令の終わり方。動かしていないものを、動かしたように見せない。
const delegationCommand=c=>(c?.name||'')+': '+(c?.status==='completed'?'終了コード '+c.exit_code:c?.status==='time_limit'?'時間の上限で停止':c?.status==='not_run'?'実行していない（'+(c.detail||'理由不明')+'）':'結果は不明')+'\n'+(c?.command||'');
let delegationLimit=10,delegationTicket=0,delegationLoading=false,delegationReadAt=0,delegationRunning=false,delegationFailed=false;
const delegationSeconds=v=>v<90?Math.round(v)+'秒':v<5400?Math.round(v/60)+'分':(v/3600).toFixed(1)+'時間';
function delegationNote(message){$('delegationNote').hidden=!message;text('delegationNote',message||'')}
const validDelegation=r=>!!r&&typeof r==='object'&&typeof r.session_id==='string'&&typeof r.status==='string';
function newDelegation(row){
  const box=node('details',null,'delegation'),head=node('summary'),state=badge('',''),title=node('strong'),meta=node('span',null,'muted subtle');
  const note=node('p'),facts=node('dl'),body=node('pre'),cancel=node('button','取り消し');
  // 終わった後の操作。書きかけの文は、一覧を読み直しても消さない。
  const after=node('div',null,'delegationAfter'),prompt=node('textarea'),more=node('button','続きを頼む'),outcome=node('select'),reason=node('input'),save=node('button','採否を記録');
  prompt.rows=2;prompt.maxLength=20000;prompt.placeholder='例: 確認できていないファイルも読んで、結論を直して';
  reason.type='text';reason.maxLength=4000;reason.placeholder='理由（任意）。次に頼むときに伝わります';
  outcome.append(...[['','選んでください'],...Object.entries(delegationOutcomes)].map(([v,label])=>{const o=node('option',label);o.value=v;return o}));
  const field=(label,control)=>{const l=node('label',label);l.append(control);return l};
  more.type=save.type='button';after.hidden=true;
  after.append(field('続きで頼むこと',prompt),more,field('結果の採否',outcome),field('採否の理由',reason),save);
  head.append(state,' ',title,' ',meta);note.setAttribute('role','status');body.tabIndex=0;cancel.type='button';
  const item={row,box,state,title,meta,note,facts,body,cancel,after,prompt,more,outcome,reason,save,read:null,sending:false};
  box.append(head,note,facts,body,cancel,after);
  box.addEventListener('toggle',()=>{if(box.open)loadDelegation(item)});
  cancel.onclick=()=>cancelDelegation(item);more.onclick=()=>continueDelegation(item);save.onclick=()=>recordDelegation(item);
  return item;
}
function paintDelegation(item,row){
  const changed=!item.read||item.read.status!==row.status||item.read.partial_answer_chars!==row.partial_answer_chars;
  item.row=row;
  const running=row.status==='running',name=(row.title||row.session_id).slice(0,120);
  item.state.textContent=running&&row.cancel_requested?'取り消し中':running&&row.stale?'実行中（更新なし）':delegationStates[row.status]||row.status;
  item.state.className='badge '+(delegationBadges[row.status]||'failed');
  item.title.textContent=name;
  // 動いている間の経過は、始めた時刻から数える。記録の経過秒は終わった時に付く。
  const seconds=running?Date.now()/1000-row.created_at:row.elapsed_seconds;
  item.meta.textContent=[delegationRoles[row.role]||row.role,row.model,row.workspace,running?delegationPhases[row.phase]||row.phase:null,Number.isFinite(seconds)?delegationSeconds(Math.max(0,seconds)):null,fmtDate(row.created_at)].filter(Boolean).join(' / ');
  item.after.hidden=running||!item.read;item.more.disabled=item.save.disabled=item.sending;
  item.more.setAttribute('aria-label','委任「'+name+'」の続きを頼む');item.save.setAttribute('aria-label','委任「'+name+'」の採否を記録');
  item.cancel.hidden=!running;item.cancel.disabled=item.sending||!!row.cancel_requested;
  item.cancel.setAttribute('aria-label','委任「'+name+'」を取り消し');
  if(running&&row.stale)item.note.textContent='15分以上、記録が更新されていません。止まっている可能性があります。';
  if(item.box.open&&changed)loadDelegation(item);
}
async function loadDelegation(item){
  if(item.loading)return;item.loading=true;item.body.setAttribute('aria-busy','true');
  if(!item.read)item.note.textContent='内容を読み込み中…';
  try{
    const d=await api(apiBase+'/delegations/'+encodeURIComponent(item.row.session_id));
    if(!validDelegation(d)||!Array.isArray(d.files)||!Array.isArray(d.unconfirmed))throw Error('委任の応答を読み取れませんでした');
    // 一覧の行と同じ値を控え、次に進んだときだけ読み直す。
    item.read={status:item.row.status,partial_answer_chars:item.row.partial_answer_chars};
    const rows=[['頼んだこと',d.goal],['この回の依頼',d.prompt&&d.prompt.trim()!==(d.goal||'').trim()?d.prompt:null],['受け入れ条件',d.acceptance],['渡したファイル',d.files.map(f=>f.path+(f.supplied?f.truncated?'（一部だけ）':'':'（渡せていない）')).join('\n')],['調査コマンド',(Array.isArray(d.commands)?d.commands:[]).map(delegationCommand).join('\n')],['確認できていないこと',d.unconfirmed.join('\n')],['採否',(Array.isArray(d.outcomes)?d.outcomes:[]).map(o=>[Number.isFinite(o?.at)?fmtDate(o.at):null,delegationOutcomes[o?.outcome]||'不明',o?.reason].filter(Boolean).join(' / ')).join('\n')],['作業の番号',d.session_id],['通信番号',d.http_request_id]].filter(x=>x[1]);
    item.facts.replaceChildren(...rows.flatMap(([k,v])=>[node('dt',k),node('dd',v)]));
    item.after.hidden=d.status==='running';
    const answer=d.answer||d.partial_answer||'';
    item.body.hidden=!answer;item.body.textContent=answer;item.body.setAttribute('aria-label',(d.status==='complete'?'回答':'途中までの回答')+'（スクロール可能）');
    item.note.textContent=[delegationReasons[d.failure_code]||d.failure_code,d.error,d.status==='running'?answer?'途中までの回答です。':'まだ回答はありません。':answer?d.status==='complete'?'':'途中までの回答です。':'回答は残っていません。',item.row.stale?'15分以上、記録が更新されていません。止まっている可能性があります。':''].filter(Boolean).join(' ');
  }catch(e){item.note.textContent='内容を取得できませんでした: '+e.message+(item.read?' 表示中の内容は前回のままです。':'')}
  finally{item.loading=false;item.body.removeAttribute('aria-busy')}
}
async function cancelDelegation(item){
  const name=item.title.textContent;
  if(item.sending||!confirm('委任「'+name+'」を取り消しますか？生成は止まります。途中までの回答は残り、あとで続きを頼めます。'))return;
  item.sending=true;item.cancel.disabled=true;let done=null;
  try{done=await post(apiBase+'/delegations/'+encodeURIComponent(item.row.session_id)+'/cancel',{});delegationNote(done?.cancelled?'委任「'+name+'」を取り消しました。':done?.cancel_requested&&done.status==='running'?'委任「'+name+'」に取り消しを伝えました。止まるまで少し時間がかかります。':'委任「'+name+'」は、取り消す前に終わっていました。')}
  catch(e){delegationNote('委任「'+name+'」を取り消せませんでした: '+e.message)}
  finally{item.sending=false;await loadDelegations()}
}
// 終わった後の操作を1件ずつ送る。二重に押しても、2つ始めない。
async function sendDelegation(item,action,data,failed){
  if(item.sending)return null;
  item.sending=true;item.more.disabled=item.save.disabled=true;
  try{return await post(apiBase+'/delegations/'+encodeURIComponent(item.row.session_id)+'/'+action,data)}
  catch(e){delegationNote('委任「'+item.title.textContent+'」の'+failed+': '+e.message);return null}
  finally{item.sending=false;item.more.disabled=item.save.disabled=false}
}
async function continueDelegation(item){
  const prompt=item.prompt.value.trim();
  if(!prompt){delegationNote('続きで頼むことを書いてください。');item.prompt.focus();return}
  if(await sendDelegation(item,'continue',{prompt},'続きを頼めませんでした')){
    item.prompt.value='';delegationNote('委任「'+item.title.textContent+'」の続きを頼みました。一覧の先頭に出ます。');await loadDelegations();
  }
}
async function recordDelegation(item){
  const outcome=item.outcome.value;
  if(!outcome){delegationNote('結果の採否を選んでください。');item.outcome.focus();return}
  if(await sendDelegation(item,'outcome',{outcome,reason:item.reason.value.trim()||null},'採否を記録できませんでした')){
    item.outcome.value='';item.reason.value='';delegationNote('委任「'+item.title.textContent+'」の採否を記録しました。');await loadDelegation(item);
  }
}
async function loadDelegations(){
  const ticket=++delegationTicket;delegationLoading=true;syncDelegationButtons();
  try{
    const found=await api(apiBase+'/delegations?limit='+delegationLimit);
    if(ticket!==delegationTicket)return;
    if(!found||!Array.isArray(found.sessions)||!found.sessions.every(validDelegation)||!Number.isFinite(found.total))throw Error('委任の一覧の応答を読み取れませんでした');
    const keep=new Set(found.sessions.map(r=>r.session_id));
    for(const [id,item] of delegationItems)if(!keep.has(id)){item.box.remove();delegationItems.delete(id)}
    found.sessions.forEach((row,i)=>{
      let item=delegationItems.get(row.session_id);if(!item){item=newDelegation(row);delegationItems.set(row.session_id,item)}
      paintDelegation(item,row);
      // 並びが同じなら動かさない。動かすと、開いた欄やフォーカスが外れる。
      const host=$('delegations');if(host.children[i]!==item.box)host.insertBefore(item.box,host.children[i]||null);
    });
    delegationRunning=found.sessions.some(r=>r.status==='running');
    $('delegationPanel').hidden=false;$('delegationEmpty').hidden=found.sessions.length>0;
    $('moreDelegations').hidden=found.total<=found.sessions.length||delegationLimit>=100;
    if(delegationFailed){delegationFailed=false;delegationNote('')}
  }catch(e){
    if(ticket!==delegationTicket)return;
    // 再起動前の古い本体には、このAPIが無い。使えない欄は出さない。
    if(e.status===404){$('delegationPanel').hidden=true;return}
    // 権限が無くなったら、前の人の内容を残さない。
    if(e.status===401||e.status===403){for(const item of delegationItems.values())item.box.remove();delegationItems.clear();delegationRunning=false;$('delegationEmpty').hidden=true;$('moreDelegations').hidden=true}
    delegationFailed=true;$('delegationPanel').hidden=false;
    delegationNote('委任の一覧を取得できませんでした: '+e.message+(delegationItems.size?' 表示中の一覧は前回のままです。':''));
  }finally{if(ticket===delegationTicket){delegationLoading=false;delegationReadAt=Date.now();syncDelegationButtons()}}
}
function syncDelegationButtons(){for(const id of ['refreshDelegations','moreDelegations'])$(id).disabled=delegationLoading;$('delegations').setAttribute('aria-busy',String(delegationLoading))}
$('refreshDelegations').onclick=()=>{delegationNote('');loadDelegations()};
$('moreDelegations').onclick=()=>{delegationLimit=100;loadDelegations()};
// 記録はファイルなので、動いている委任があるときだけ5秒ごと、ほかは30秒ごとに読む。
setInterval(()=>{if(signedIn&&$('autoRefresh').checked&&!document.hidden&&!delegationLoading&&Date.now()-delegationReadAt>=(delegationRunning?5000:30000))loadDelegations()},1000);
