// Local AI Studio 開発管理画面: 開発計画・Git・診断・自動更新（設計ID Rでdev.htmlから分割）。
// 開発計画の一覧・工程・試行履歴の表示。再開は blocked/interrupted のみ、中止は実行中のみ有効化する。
// 状態と次アクションは生値・英語のまま出さず日本語化する（未知値は生値へフォールバック）。
const workflowStatusLabels={queued:'待機中',running:'実行中',completed:'完了',blocked:'要対応（停止中）',interrupted:'中断',cancelled:'中止',pending:'未開始',waiting_queue:'待機列待ち',retrying:'代替経路で再試行中',needs_review:'承認待ち',failed:'失敗'};
const workflowStatusLabel=s=>workflowStatusLabels[s]||s||'状態未確認';
const workflowNextLabels={queued:'次にやること: 実行開始を待ってください。',running:'次にやること: 現在の工程と子ジョブを確認してください。',completed:'次にやること: 最終差分と必須テストを確認し、正式反映を判断してください。',blocked:'次にやること: 失敗した子ジョブを確認し、再開するか修正版の計画を作り直してください。',interrupted:'次にやること: 記録済みの子ジョブを確認してから明示的に再開してください。',cancelled:'次にやること: 保持された候補を確認してください。稼働版は変更されていません。'};
let workflowsTicket=0,workflowsLoading=false;
let workflowsLoaded=false;
// 開発計画一覧の取得失敗は生エラーだけにせず、表示中が前回取得分
// か初回未表示か、一覧更新済みで詳細だけ失敗したかと、次アクション
// を示す（タスクBH）。
function showWorkflowsLoadError(e){if($('workflowSummary').textContent.includes('の詳細を読み込み中です'))text('workflowSummary','選択した開発計画の詳細を表示できていません。「一覧更新」を押して再試行してください。');error(new Error('開発計画を取得できませんでした: '+e.message+'。'+(e.workflowListUpdated?'一覧は更新済みで、選択中の計画の詳細だけ表示できていません。':workflowsLoaded?'表示中の一覧は前回取得したままで、最新とは限りません。':'一覧はまだ表示できていません。')+'接続と権限を確認して、「一覧更新」を押して再試行してください。'))}
// 別計画を選んだ直後に旧計画の概要・工程表・詳細JSONが残ると、
// 選択中の計画の状態と取り違える。取得前に空へ戻し、読み込み中
// であることを概要欄へ出す（タスクBJ）。
function clearWorkflowDetail(title){workflowData=null;$('resumeWorkflow').disabled=true;$('cancelWorkflow').disabled=true;$('workflowSummary').hidden=false;text('workflowSummary','開発計画「'+title+'」の詳細を読み込み中です…');$('workflowStages').replaceChildren();$('workflowStageTable').hidden=true;$('workflowDetail').hidden=true;text('workflowDetail','')}
// 一覧の手動更新・再オープンを連打で重ねず、取得中はボタンと一覧へ
// aria-busy を付ける。計画操作中（workflowBusy）は完了しても戻さず、
// 行選択など後から始まった取得が先の完了で止められないよう世代番号
// で復旧を判定する（タスクAM）。
async function loadWorkflows(){const ticket=++workflowsTicket;workflowsLoading=true;syncHeaderButtons();$('workflows').setAttribute('aria-busy','true');
// 一覧に計画ボタンが無い間（初回・空・前回失敗）は、読み込み中である
// ことを見える文言でも示す。aria-busyだけでは空欄に見え、取得中か
// 計画が無いのか区別できなかった。失敗時は読み込み中のまま残さず、
// 再試行の案内へ戻す。既存の一覧がある再読込では表示を消さない
// （タスクAX）。
const workflowsEl=$('workflows');if(!workflowsEl.querySelector('button'))workflowsEl.replaceChildren(node('p','開発計画を読み込み中です…','muted'));
try{return await loadWorkflowsInner(ticket)}catch(e){if(ticket===workflowsTicket&&workflowsEl.textContent.startsWith('開発計画を読み込み中'))workflowsEl.replaceChildren(node('p','開発計画を取得できませんでした: '+e.message+'。「一覧更新」を押して再試行してください。','muted'));throw e}finally{if(ticket===workflowsTicket){workflowsLoading=false;$('workflows').removeAttribute('aria-busy');syncHeaderButtons()}}}
async function loadWorkflowsInner(ticket){const wantedWorkflow=selectedWorkflow;let rows;try{rows=await api(apiBase+'/workflows')}catch(e){if(ticket!==workflowsTicket)return;throw e}if(ticket!==workflowsTicket)return;// 一覧応答が壊れていると生の英語エラーや undefined 表示になり、取得済みの印だけ立って前回分と誤案内した。描画前に検証する（タスクBT）。
if(!Array.isArray(rows)||rows.some(r=>!r||typeof r!=='object'||typeof r.id!=='string'||typeof r.title!=='string'||typeof r.status!=='string'||!Number.isFinite(r.completed_steps)||!Number.isFinite(r.total_steps)))throw Error('開発計画一覧の応答を読み取れませんでした');
$('workflows').replaceChildren(...(rows.length?rows.map(r=>{let b=node('button',r.title+' / '+workflowStatusLabel(r.status)+' / '+r.completed_steps+'/'+r.total_steps,'job'+(selectedWorkflow===r.id?' selected':''));b.disabled=workflowBusy;b.dataset.label='開発計画「'+r.title+'」を表示';if(selectedWorkflow===r.id)b.setAttribute('aria-current','true');b.title=workflowBusy?'開発計画を操作中です。完了を待ってください':b.dataset.label;b.onclick=()=>{if(workflowBusy)return;selectedWorkflow=r.id;clearWorkflowDetail(r.title);loadWorkflows().catch(showWorkflowsLoadError)};return b}):[node('p','開発計画はまだありません。下の「新しい開発計画」から登録できます。「入力例」で雛形を表示できます。','muted')]));workflowsLoaded=true;if(wantedWorkflow){let w;try{w=await api(apiBase+'/workflows/'+wantedWorkflow);if(!w||typeof w!=='object'||typeof w.title!=='string'||typeof w.status!=='string'||!Number.isFinite(w.completed_steps)||!Number.isFinite(w.total_steps)||!Array.isArray(w.steps)||w.steps.some(s=>!s||typeof s!=='object'))throw Error('開発計画詳細の応答を読み取れませんでした')}catch(e){if(ticket!==workflowsTicket||selectedWorkflow!==wantedWorkflow)return;e.workflowListUpdated=true;throw e}if(ticket!==workflowsTicket||selectedWorkflow!==wantedWorkflow)return;workflowData=w;$('workflowDetail').hidden=false;text('workflowDetail',pretty(w));$('workflowSummary').hidden=false;$('workflowStageTable').hidden=false;text('workflowSummary',w.title+' / '+workflowStatusLabel(w.status)+' / '+w.completed_steps+' / '+w.total_steps+' 完了'+(w.error?'\n'+w.error:'')+'\n'+(workflowNextLabels[w.status]||w.next_action));// 工程の状態記録が欠けていても工程表全体を落とさず、その工程だけ
// 「状態未確認・未実行」と出す（タスクBM）。
$('workflowStages').replaceChildren(...(w.steps||[]).map((step,i)=>{let state=(Array.isArray(w.state?.stages)?w.state.stages:[])[i]||{},attempts=Array.isArray(state?.attempts)?state.attempts:[],tr=node('tr');tr.append(node('td',(i+1)+'. '+(step.goal||'（目標未記載）')+(Array.isArray(step.deleted_files)&&step.deleted_files.length?'（消すファイル: '+step.deleted_files.join('、')+'）':'')),node('td',workflowStatusLabel(state.status)),node('td',(step.mode||'auto')+(step.fallback_available?' / 代替あり':'')));let td=node('td');for(let a of attempts){let aid=String(a.id||'');let b=node('button',(a.mode||'auto')+' '+workflowStatusLabel(a.status)+' '+aid.slice(0,8));b.type='button';b.disabled=workflowBusy||!aid;b.ariaLabel='子ジョブ '+aid.slice(0,8)+'（'+(a.mode||'auto')+' / '+workflowStatusLabel(a.status)+'）を開く';b.dataset.label=b.ariaLabel;b.title=workflowBusy?'開発計画を操作中です。完了を待ってください':!aid?'子ジョブIDが記録されていないため開けません':b.ariaLabel;b.onclick=()=>{if(workflowBusy||!aid)return;selectJob(aid).catch(error)};td.append(b,document.createElement('br'))}if(!attempts.length)td.append(node('span','未実行','muted'));tr.append(td);return tr}));syncWorkflowButtons()}}
$('workflowList').onclick=()=>{if(workflowBusy||workflowsLoading)return;$('workflowPanel').hidden=false;$('workflowHeading').focus();loadWorkflows().catch(showWorkflowsLoadError)};$('closeWorkflow').onclick=()=>{if(workflowBusy)return;$('workflowPanel').hidden=true;$('workflowList').focus()};$('refreshWorkflows').onclick=()=>{if(!workflowBusy&&!workflowsLoading)loadWorkflows().catch(showWorkflowsLoadError)};$('workflowExample').onclick=()=>{if(workflowBusy)return;if(workflowDirty()&&!confirm('入力中の開発計画を入力例で置き換えますか？入力内容は消えます。'))return;$('workflowTitle').value='開発計画';$('workflowParent').value='';$('workflowSteps').replaceChildren();addWorkflowStep({goal:'最初の機能を実装',files:['sample.py'],mode:'direct',plan:'監督AIの実装指示',acceptance:'具体的な受入条件',local_review:false})};// 工程表の子ジョブボタンも計画操作中は止める。再取得で作り直しても
// 無効のままにし、完了時の setWorkflowBusy(false) で戻す（タスクAJ）。
let workflowBusy=false;
// 再開・中止の有効・無効と理由はここで決め直す。操作完了後に
// 「開発計画を操作中です」の title が残る食い違いを無くす（タスクAT）。
function syncWorkflowButtons(){
    $('resumeWorkflow').disabled=workflowBusy||!workflowData||!['blocked','interrupted'].includes(workflowData.status);
    $('resumeWorkflow').title=workflowBusy?'開発計画を操作中です':!workflowData?'再開できる開発計画を選んでください':['blocked','interrupted'].includes(workflowData.status)?'選択した計画を再開':'再開できるのは要対応・中断の計画のみです';
    $('cancelWorkflow').disabled=workflowBusy||!workflowData||!['queued','running'].includes(workflowData.status);
    $('cancelWorkflow').title=workflowBusy?'開発計画を操作中です':!workflowData?'中止できる開発計画を選んでください':['queued','running'].includes(workflowData.status)?'選択した計画を中止':'中止できるのは待機中・実行中の計画のみです';
}
const setWorkflowBusy=v=>{workflowBusy=v;for(const id of ['submitWorkflow','workflowExample','refreshWorkflows','closeWorkflow','workflowList','addWorkflowStep'])$(id).disabled=v;for(const el of $('workflowForm').querySelectorAll('input,select,textarea,button'))el.disabled=v;syncWorkflowButtons();syncHeaderButtons();$('workflows').querySelectorAll('button').forEach(b=>{b.disabled=v;b.title=v?'開発計画を操作中です。完了を待ってください':b.dataset.label||''});$('workflowStages').querySelectorAll('button').forEach(b=>{b.disabled=v;b.title=v?'開発計画を操作中です。完了を待ってください':b.dataset.label||''});if(v)$('workflowPanel').setAttribute('aria-busy','true');else $('workflowPanel').removeAttribute('aria-busy')};$('workflowForm').onsubmit=async e=>{e.preventDefault();if(workflowBusy)return;let req;try{req=validateWorkflowRequest()}catch(err){error(new Error('開発計画を登録できませんでした: '+err.message+'。入力内容は残っています。'));return}setWorkflowBusy(true);let submitted=null,submittedMaybe=false;try{let w=await post(apiBase+'/workflows',req);submittedMaybe=true;if(!w||w.id==null||w.id==='')throw Error('開発計画登録の応答を読み取れませんでした');submitted=String(w.id);selectedWorkflow=submitted;await loadWorkflows();await refresh()}catch(e){error(new Error(submitted?'開発計画は登録済みです（ID: '+submitted.slice(0,8)+'）が、一覧を更新できませんでした: '+e.message+'。「一覧更新」を押して確認してください。再登録は不要です。':submittedMaybe?'開発計画だけ登録されている可能性があります: '+e.message+'。再登録する前に「一覧更新」で確認してください。入力内容は残っています。':'開発計画を登録できませんでした: '+e.message+'。入力内容は残っています。工程の入力を確認して再実行してください。'))}finally{setWorkflowBusy(false)}};$('resumeWorkflow').onclick=async()=>{if(workflowBusy||!selectedWorkflow)return;let name=workflowData?.title||selectedWorkflow;setWorkflowBusy(true);let resumed=false;try{await post(apiBase+'/workflows/'+selectedWorkflow+'/resume',{});resumed=true;await loadWorkflows()}catch(e){error(new Error(resumed?'開発計画「'+name+'」の再開は完了しましたが、一覧を更新できませんでした: '+e.message+'。「一覧更新」を押して確認してください。再実行は不要です。':'開発計画「'+name+'」を再開できませんでした: '+e.message+'。一覧を更新して状態を確認してください。'))}finally{setWorkflowBusy(false)}};$('cancelWorkflow').onclick=async()=>{if(workflowBusy||!selectedWorkflow)return;let name=workflowData?.title||selectedWorkflow;if(!confirm('開発計画「'+name+'」を中止しますか？実行中の子ジョブも中止され、稼働版には反映されません。'))return;setWorkflowBusy(true);let cancelled=false;try{await api(apiBase+'/workflows/'+selectedWorkflow,{method:'DELETE'});cancelled=true;await loadWorkflows()}catch(e){error(new Error(cancelled?'開発計画「'+name+'」の中止は完了しましたが、一覧を更新できませんでした: '+e.message+'。「一覧更新」を押して確認してください。再中止は不要です。':'開発計画「'+name+'」を中止できませんでした: '+e.message+'。一覧を更新して状態を確認してください。'))}finally{setWorkflowBusy(false)}};

// Gitパネル。固定操作APIだけを呼ぶ。コミット/revertは確認ダイアログ必須。
let gitBusy=false;
// コミット/revert中は対象パス・メッセージ・状態取得・差分取得も止める。
// 実行中の編集や古い状態取得の応答が、完了処理（メッセージ消去・
// 対象の自動再入力）で黙って消えたり上書きされたりしないようにする。
function setGitControlsDisabled(v){syncGitButtons();for(const id of ['gitPaths','gitMessage'])$(id).disabled=v}
// Gitボタンが押せない理由（操作中・状態取得中・差分取得中）を title で
// 示す。revert ボタンも同じ理由でそろえる（タスクAT）。
function syncGitButtons(){
    const reason=gitBusy?'Git操作を実行中です':gitLoading?'Git状態を取得中です':gitDiffLoading?'Git差分を取得中です':null;
    for(const [id,label] of [['gitRefresh','Git状態を取得'],
        ['gitDiff','作業ツリー差分を表示'],['gitDiffStaged','ステージ済み差分を表示'],
        ['gitCommit','コミット']]){
        $(id).disabled=!!reason;$(id).title=reason||label;
    }
    document.querySelectorAll('#gitCommits button').forEach(b=>{
        b.disabled=!!reason;b.title=reason||b.ariaLabel||'取り消し（revert）';
    });
}
let gitTicket=0,gitPathsAuto='';
// Git状態・差分の取得失敗時に、表示中が前回取得分か初回未表示かを
// 区別する。古い直近コミット・差分を最新と誤認させない（タスクBK）。
let gitStatusLoaded=false,gitDiffLoadedLabel='';
// 状態取得と差分取得は互いに止める。重ねると完了順で gitNote や
// コミット対象の自動入力が食い違い、取得中にコミット/revertを始めると
// 完了処理が取得中のボタン状態を上書きする（タスクAH）。
let gitLoading=false,gitDiffLoading=false;
function setGitFetchDisabled(v){syncGitButtons()}
async function loadGit(forcePaths=false){if((gitBusy||gitLoading||gitDiffLoading)&&!forcePaths)return;const ticket=++gitTicket;gitLoading=true;setGitFetchDisabled(true);$('gitStatus').setAttribute('aria-busy','true');try{let g;try{g=await api(apiBase+'/git/status')}catch(e){if(ticket!==gitTicket)return;throw e}if(ticket!==gitTicket)return;// 状態応答が壊れていると生の英語エラーや undefined 表示になり、取得済みの印だけ立って前回分と誤案内した。表示・コミット対象を書き換える前に検証する（タスクBT）。
if(!g||typeof g!=='object'||typeof g.branch!=='string'||typeof g.repository!=='string'||!Number.isFinite(g.changed_count)||!Array.isArray(g.changed)||g.changed.some(c=>!c||typeof c.status!=='string'||typeof c.path!=='string')||!Array.isArray(g.commits)||g.commits.some(c=>!c||typeof c.short!=='string'||typeof c.date!=='string'||typeof c.subject!=='string'||typeof c.hash!=='string'))throw Error('Git状態の応答を読み取れませんでした');
gitStatusLoaded=true;text('gitStatus','ブランチ: '+g.branch+'\nリポジトリ: '+g.repository+'\n未コミット変更: '+g.changed_count+'件'+(g.changed.length?'\n'+g.changed.map(c=>c.status+' '+c.path).join('\n'):''));const autoPaths=g.changed.map(c=>c.path).join('\n');if(forcePaths||!$('gitPaths').value||$('gitPaths').value===gitPathsAuto){$('gitPaths').value=autoPaths}else{text('gitNote','状態を更新しました。編集中のコミット対象はそのままです（未コミット変更と異なる場合があります）。')}gitPathsAuto=autoPaths;$('gitCommits').replaceChildren(...(g.commits.length?g.commits.map(c=>{let row=node('div',null,'row');row.append(node('span',c.short+' '+c.date+' '+c.subject));let b=node('button','取り消し（revert）');b.disabled=gitBusy||gitLoading||gitDiffLoading;b.ariaLabel='コミット '+c.short+'「'+c.subject+'」を取り消す（revert）';b.title=b.ariaLabel;b.onclick=async()=>{if(gitBusy)return;if(!confirm('コミット '+c.short+'「'+c.subject+'」を取り消しますか？\n履歴は書き換えず、変更を打ち消す新しいコミットを作成します。未コミット変更がある場合は競合して失敗することがあります。'))return;gitBusy=true;gitTicket++;gitDiffTicket++;setGitControlsDisabled(true);document.querySelectorAll('#gitCommits button').forEach(x=>x.disabled=true);text('gitNote','取り消し（revert）中…');let reverted=false;try{let r=await post(apiBase+'/git/revert',{confirm:true,commit:c.hash});reverted=true;if(!r||typeof r.summary!=='string')text('gitNote','取り消し（revert）は完了しましたが、応答を読み取れませんでした。「状態を取得」で確認してください。再実行すると打ち消しの打ち消しになるため、押し直さないでください。');else text('gitNote','取り消し（revert）完了: '+(r.summary.split('\n')[1]||r.summary));await loadGit(true)}catch(e){text('gitNote',reverted?'取り消し（revert）は完了しましたが、状態を再読み込みできませんでした: '+e.message+'。「状態を取得」を押して確認してください。再実行すると打ち消しの打ち消しになるため、押し直さないでください。':'取り消し（revert）失敗: '+e.message+'。状態を取得し直して、未コミット変更や競合がないか確認してください。')}finally{gitBusy=false;setGitControlsDisabled(false);if(!gitLoading&&!gitDiffLoading)document.querySelectorAll('#gitCommits button').forEach(x=>x.disabled=false);$('gitDiffText').removeAttribute('aria-busy')}};row.append(b);return row}):[node('p','直近コミットはまだありません。未コミット変更をコミットすると、ここに表示されます。','muted')]))}finally{if(ticket===gitTicket){gitLoading=false;$('gitStatus').removeAttribute('aria-busy');if(!gitBusy&&!gitDiffLoading)setGitFetchDisabled(false)}}}
$('gitRefresh').onclick=()=>loadGit().catch(e=>{const note='Git状態を取得できませんでした: '+e.message+'。'+(gitStatusLoaded?'表示中の状態・直近コミット・コミット対象は前回取得したままで、最新とは限りません。':'状態はまだ表示できていません。')+'接続と権限を確認して、「状態を取得」で再試行してください。';if(gitStatusLoaded)text('gitNote',note);else text('gitStatus',note)});
let gitDiffTicket=0;
async function showGitDiff(staged){if(gitBusy||gitLoading||gitDiffLoading)return;const ticket=++gitDiffTicket,label=staged?'ステージ済み差分':'作業ツリー差分';gitDiffLoading=true;setGitFetchDisabled(true);$('gitDiffText').setAttribute('aria-busy','true');text('gitNote',label+'を取得中…');try{let d=await post(apiBase+'/git/diff',{staged});if(ticket!==gitDiffTicket)return;if(!d||typeof d!=='object'||typeof d.text!=='string')throw Error('Git差分の応答を読み取れませんでした');$('gitDiffText').hidden=false;text('gitDiffText',d.text||'差分なし');gitDiffLoadedLabel=label;text('gitNote',label+'を表示中')}catch(e){if(ticket===gitDiffTicket)text('gitNote',label+'を取得できませんでした: '+e.message+'。'+(gitDiffLoadedLabel?'表示中の差分は前回取得した「'+gitDiffLoadedLabel+'」で、今回取得しようとした「'+label+'」ではありません。':'差分はまだ表示できていません。')+'「状態を取得」で未コミット変更を確認してから再試行してください。')}finally{gitDiffLoading=false;if(ticket===gitDiffTicket){$('gitDiffText').removeAttribute('aria-busy');if(!gitBusy&&!gitLoading)setGitFetchDisabled(false)}}}
$('gitDiff').onclick=()=>showGitDiff(false);$('gitDiffStaged').onclick=()=>showGitDiff(true);
// コミット入力不足は対象欄へaria-invalidとフォーカスを付け、入力し直しで解く（タスクBO）。
for(const id of ['gitPaths','gitMessage'])$(id).addEventListener('input',()=>$(id).removeAttribute('aria-invalid'));
$('gitCommit').onclick=async()=>{if(gitBusy)return;let paths=lines('gitPaths'),message=$('gitMessage').value.trim();if(!paths.length||!message){const field=$(!paths.length?'gitPaths':'gitMessage');field.setAttribute('aria-invalid','true');text('gitNote',!paths.length?'コミット対象を1行に1件入力してください（「状態を取得」で未コミット変更が入ります）。':'コミットメッセージを入力してください。');field.focus();return}
const duplicatePath=paths.find((p,i)=>paths.indexOf(p)!==i);
const invalidPath=paths.find(p=>p.includes('\\')||p.startsWith('/')||p.startsWith('-')||/^[A-Za-z]:/.test(p)||p.split('/').some(x=>['','.','..'].includes(x)));
if(duplicatePath||invalidPath){$('gitPaths').setAttribute('aria-invalid','true');text('gitNote',duplicatePath?'コミット対象「'+duplicatePath+'」が重複しています。1件だけにしてください。':'コミット対象「'+invalidPath+'」はリポジトリ内の相対パス（/区切り、..なし）で入力してください。「状態を取得」の未コミット変更から選ぶと確実です。');$('gitPaths').focus();return}
$('gitPaths').removeAttribute('aria-invalid');$('gitMessage').removeAttribute('aria-invalid');if(!confirm(paths.length+'件をコミットしますか？\n対象:\n'+paths.join('\n')+'\nメッセージ: '+message))return;gitBusy=true;gitTicket++;gitDiffTicket++;setGitControlsDisabled(true);document.querySelectorAll('#gitCommits button').forEach(x=>x.disabled=true);text('gitNote','コミット中…');let committed=false;try{let r=await post(apiBase+'/git/commit',{confirm:true,paths,message});committed=true;if(!r||r.committed!==true||typeof r.summary!=='string')text('gitNote','コミットは完了しましたが、応答を読み取れませんでした。「状態を取得」で直近コミットを確認してください。再コミットは不要です。');else{text('gitNote','コミット完了: '+message);if($('gitMessage').value.trim()===message)$('gitMessage').value='';}await loadGit(true)}catch(e){text('gitNote',committed?'コミットは完了しましたが、状態を再読み込みできませんでした: '+e.message+'。「状態を取得」を押して確認してください。再コミットは不要です。':'コミット失敗: '+e.message+'。対象パスと未コミット変更を確認してから再実行してください。')}finally{gitBusy=false;setGitControlsDisabled(false);if(!gitLoading&&!gitDiffLoading)document.querySelectorAll('#gitCommits button').forEach(x=>x.disabled=false);$('gitDiffText').removeAttribute('aria-busy')}};
// 自動更新は 2 秒間隔。非表示タブでは止める（無駄な取得と表示競合の防止）。
// 承認待ち（§72）。外部のAIからの要求はここで見つけるため、常に読む。
Approvals.mount($('approvals'),{always:true,keyHeaders:()=>remoteWeb||!key?{}:{Authorization:'Bearer '+key},onChange:()=>{$('approvalPanel').hidden=$('approvals').hidden}});
setInterval(()=>{if($('autoRefresh').checked&&!document.hidden)refresh()},2000);loadAccountBadge();if(signedIn)refresh();
