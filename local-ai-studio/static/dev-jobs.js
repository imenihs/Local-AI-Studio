// Local AI Studio 開発管理画面: ジョブ一覧・詳細・投入・差分・検証（設計ID Rでdev.htmlから分割）。
// 開発履歴の一覧。状態フィルタ・検索・ページング付きで、選択中ジョブを強調する。
let jobsTicket=0,jobsNextAvailable=false,jobsLoaded=false;
// 検索・状態フィルタ・ページ送り・通知を閉じた直後の一覧取得失敗は
// 生エラーだけにせず、表示中が前回取得分か初回未表示かと次アクションを
// 示す（タスクBG）。ページ送り失敗では位置を戻したことも伝える。
function showJobsLoadError(e,paging=false){error(new Error('ジョブ一覧を取得できませんでした: '+e.message+'。'+(jobsLoaded?'表示中の一覧は前回取得したままで、検索・状態・ページの条件とは一致しない場合があります。':'')+(paging?'ページ位置は元に戻しました。':'')+'接続と権限を確認して、検索・状態フィルタを操作するか「更新」を押して再試行してください。'))}
// 検索・状態フィルタの取得中はページ送りを止める。取得完了前に
// 「次へ」を押すと offset だけ進んで検索結果の先頭ページを
// 飛ばしてしまうため（タスクAW）。自動更新・選択時の取得では
// 止めない（2秒ごとの無効化で前へ／次へに置いたフォーカスが
// 落ちるため）。古い取得の完了で新しい取得のロックを解かない
// よう、解除は世代番号が一致したときだけ行う。
let jobsListBlocking=false,jobsBlockingTicket=0;
// 古い取得の失敗で新しい一覧表示へエラーを上書きしない（タスクAF）。
async function loadJobs(blockPaging=false){const ticket=++jobsTicket,pageOffset=offset,filterValue=$('filter').value,searchValue=$('search').value.trim();if(blockPaging){jobsListBlocking=true;jobsBlockingTicket=ticket;$('jobs').setAttribute('aria-busy','true');syncPageButtons()}let q=new URLSearchParams({limit:String(pageSize),offset:String(pageOffset)});if(filterValue)q.set('status',filterValue);if(searchValue)q.set('q',searchValue);let rows;try{rows=await api(apiBase+'/jobs?'+q)}catch(e){if(ticket!==jobsTicket)return;throw e}finally{if(blockPaging&&ticket===jobsBlockingTicket){jobsListBlocking=false;$('jobs').removeAttribute('aria-busy');syncPageButtons()}}if(ticket!==jobsTicket)return;if(!Array.isArray(rows)||rows.some(r=>!r||typeof r!=='object'||typeof r.id!=='string'||typeof r.goal!=='string'||typeof r.status!=='string'||typeof r.category!=='string'||typeof r.category_label!=='string'||typeof r.disposable!=='boolean'||!(r.stage==null||typeof r.stage==='string')||!(r.updated==null||Number.isFinite(r.updated))))throw Error('ジョブ一覧の応答を読み取れませんでした');jobsLoaded=true;detectJobTransitions(rows);let items=rows.map(r=>{let b=node('button',null,'job'+(selected===r.id?' selected':''));b.type='button';if(selected===r.id)b.setAttribute('aria-current','true');b.append(node('span',(r.goal||r.id).slice(0,110)),badge(r.category||r.status,r.category_label||r.status),...(unreadJobs.has(r.id)?[badge('unread','新着')]:[]),node('span',jobStageLabel(r.stage)+' / '+r.id.slice(0,8)+(r.disposable?' / 対応不要・破棄可':''),'muted subtle'),node('small',fmtDate(r.updated)));b.onclick=()=>selectJob(r.id).catch(error);return b});$('jobs').replaceChildren(...(items.length?items:[node('p',(filterValue||searchValue)?'条件に合うジョブはありません。検索語を消すか、状態を「すべて」に戻してください。':'ジョブはまだありません。「＋ ジョブ」から投入できます。','muted')]));const awaiting=rows.filter(r=>r.category==='awaiting_review').length,outdated=rows.filter(r=>r.category==='outdated').length,integrated=rows.filter(r=>r.category==='integrated').length,recovering=rows.filter(r=>r.category==='recovery_required').length;text('page',(rows.length?String(pageOffset+1)+'–'+String(pageOffset+rows.length):'0 件')+'（表示中: 承認待ち '+awaiting+' / 古い候補 '+outdated+' / 統合済み '+integrated+(recovering?' / 要復旧 '+recovering:'')+'）');jobsNextAvailable=rows.length>=pageSize;syncPageButtons(pageOffset)}
// ジョブ詳細の描画。失敗原因・モデル状態は日本語ラベル化し、現在の呼び出しの期限をバーで示す。
// 中止／再試行／継承ボタンの有効化はジョブ状態で決まる。中止・正式反映の
// 実行中は自動更新の再描画でも再有効化せず、対象候補への継承投入や
// 再試行設定を重ねない（タスクAK）。実行中に別ジョブへ切り替えた場合は、
// 完了時に現在の詳細で描画し直して無効のまま残さない（タスクAL）。
// 詳細ボタン（中止・再試行・継承・正式反映）の有効・無効と理由を
// 現在の詳細・実行中フラグから決め直す。中止開始時は正式反映も
// 止め（従来は押せる見た目で無反応だった）、完了時は成功を詳細へ
// 反映してから決め直すため、再読込失敗でも中止済み・正式反映済み
// のボタンを再有効化しない（タスクAU）。
// サーバーが決めた「今できない理由」（§95）。更新前の本体の応答には無いので、
// そのときは null を返し、下の従来の判定だけで決める。
function whyNot(operation){
    const found=detail?.contract?.operations?.find?.(o=>o?.operation===operation);
    return found&&found.possible===false&&Array.isArray(found.blockers)?found.blockers.map(b=>b?.message).filter(Boolean).join(' / ')||null:null;
}
// AIが、この候補の中身で動かした命令と終わり方（§96）。承認する人が見る。
function checkLines(contract){
    if(contract?.checks===null)return '記録を読めませんでした。Studio のログを確かめてください';
    const rows=Array.isArray(contract?.checks)?contract.checks.filter(c=>c&&typeof c==='object'):[];
    const ended={time_limit:'時間切れ',cancelled:'取り消し済み',unknown:'結果不明'};
    return rows.map(c=>[Number.isFinite(c.at)?fmtDate(c.at):'—',c.status==='completed'?'終了コード '+value(c.exit_code):ended[c.status]||'結果不明',typeof c.command==='string'?c.command:'—'].join(' / ')).join('\n')||'記録なし';
}
// 候補ができた後に動かしたテスト（§101）。確かめていない分も数で出す。
function testRunLines(contract){
    if(contract?.test_runs===null)return '記録を読めませんでした。Studio のログを確かめてください';
    const rows=Array.isArray(contract?.test_runs)?contract.test_runs.filter(t=>t&&typeof t==='object'):[];
    const ended={pass:'合格',partial:'一部だけ確認',fail:'不合格',skipped:'全部スキップ',not_run:'未実行',not_applicable:'対象のテストなし',timeout:'時間切れ',error:'エラー'};
    const names={passed:'合格',failed:'失敗',error:'エラー',skipped:'スキップ'};
    return rows.map(t=>[Number.isFinite(t.at)?fmtDate(t.at):'—',ended[t.status]||'結果不明',
        t.counts?Object.entries(names).map(([k,label])=>label+' '+value(t.counts[k])).join('・'):null,
        Array.isArray(t.tests)?t.tests.join(', '):t.test_profile?'固定プロファイル '+t.test_profile:'変更に関係するテスト',
        typeof t.detail==='string'?t.detail:null].filter(Boolean).join(' / ')).join('\n')||'記録なし';
}
function syncDetailButtons(){
    const r=detail||{status:'',promotion:null};
    const promoted=r.promotion?.status==='promoted';
    // 反映済みと、途中で止まった反映だけ元に戻せる（A-02）。後者は、戻す
    // まで正式反映も却下もできない。
    const recovery=r.promotion?.status==='recovery_required';
    $('rollbackJob').hidden=!promoted&&!recovery;
    $('rollbackJob').disabled=cancelling||promoting||rejecting||!detail;
    // 却下の記録中も、同じ候補への反映・継承を始めさせない。却下済み・古い
    // 候補はサーバーでも断られるので、押す前に理由を示す（§77）。
    const rejected=!!r.rejection,outdated=r.outdated===true;
    const detailReason=cancelling?'候補ジョブを中止中です':promoting?'正式反映中です':!detail?'ジョブ詳細を読み込み中です':null;
    $('cancelJob').disabled=cancelling||promoting||!detail||!activeStates.includes(r.status);
    $('retryJob').disabled=cancelling||promoting||!detail||!['failed','cancelled','interrupted'].includes(r.status);
    $('extendJob').disabled=cancelling||promoting||!detail||r.status!=='needs_review'||rejecting||outdated;
    const extendBlock=whyNot('candidate.create'),promoteBlock=whyNot('release.apply'),rollbackBlock=(promoted||recovery)?whyNot('release.rollback'):null;
    if(recovery||extendBlock)$('extendJob').disabled=true;
    $('promoteJob').disabled=cancelling||promoting||!detail||r.status!=='needs_review'||promoted||recovery||rejecting||rejected||outdated;
    if(promoteBlock)$('promoteJob').disabled=true;
    if(rollbackBlock)$('rollbackJob').disabled=true;
    $('rollbackJob').title=detailReason||rollbackBlock||'反映する前の内容へ戻す';
    $('rejectJob').disabled=cancelling||promoting||rejecting||!detail||r.status!=='needs_review'||promoted||recovery||rejected;
    $('rejectJob').textContent=rejected?'却下済み':'却下';
    $('rejectSubmit').disabled=rejecting;$('rejectCancel').disabled=rejecting;
    $('promoteJob').textContent=promoted?'正式反映済み':'正式反映';
    $('cancelJob').title=detailReason||(activeStates.includes(r.status)?'候補ジョブを中止':'実行中・待機中のジョブのみ中止できます');
    $('retryJob').title=detailReason||(['failed','cancelled','interrupted'].includes(r.status)?'再試行設定を開く':'失敗・中止・中断したジョブのみ再試行できます');
    const recoveryNote='正式反映が途中で止まっています。先に「反映を元に戻す」を押してください';
    const outdatedNote='候補の作成後に元のファイルが変わっています';
    $('extendJob').title=detailReason||(recovery?recoveryNote:outdated?outdatedNote+'。新しいジョブで作り直してください':r.status==='needs_review'?extendBlock||'この候補を継承して新しいジョブを作る':'承認待ちの候補のみ継承できます');
    $('rejectJob').title=detailReason||(recovery?recoveryNote:promoted?'正式反映済みです':rejected?'却下済みです':r.status==='needs_review'?'理由を残して、この候補を採用しないと決める':'承認待ちの候補のみ却下できます');
    $('promoteJob').title=detailReason||(recovery?recoveryNote:promoted?'正式反映済みです。再起動で有効になります':rejected?'却下済みの候補は正式反映できません':outdated?outdatedNote+'。このままでは正式反映できません':r.status==='needs_review'?promoteBlock||'差分を確認して正式反映':'承認待ちの候補のみ正式反映できます');
}
// 詳細の入れ子（工程・正式反映・結果等）が壊れていると描画途中で
// 生の英語エラーになり、detail だけ壊れた値へ置き換わった。描画前に
// 検証する。壊れた保存データの劣化表示（goal欠落等）は止めない（タスクCA）。
const optText=v=>v==null||typeof v==='string';
function validJobDetail(r){return !!r&&typeof r==='object'&&typeof r.id==='string'&&!!r.request&&typeof r.request==='object'&&!Array.isArray(r.request)&&optText(r.request.goal)&&optText(r.request.mode)&&optText(r.request.parent_job_id)&&Array.isArray(r.steps)&&r.steps.every(s=>!!s&&typeof s==='object'&&optText(s.role)&&optText(s.status)&&(s.elapsed==null||Number.isFinite(s.elapsed))&&(s.created==null||Number.isFinite(s.created)))&&optText(r.status)&&optText(r.category)&&optText(r.category_label)&&optText(r.stage)&&optText(r.error)&&optText(r.next_action)&&optText(r.failure_kind)&&optText(r.current_model_state)&&(r.rejection==null||(typeof r.rejection==='object'&&optText(r.rejection.reason)))&&(r.created==null||Number.isFinite(r.created))&&(r.elapsed_seconds==null||Number.isFinite(r.elapsed_seconds))&&(r.last_model_activity==null||Number.isFinite(r.last_model_activity))&&(r.current_deadline_seconds==null||Number.isFinite(r.current_deadline_seconds))&&(r.current_model_idle_seconds==null||Number.isFinite(r.current_model_idle_seconds))&&(r.result==null||(typeof r.result==='object'&&!Array.isArray(r.result)))&&(r.promotion==null||(typeof r.promotion==='object'&&optText(r.promotion.status)&&(r.promotion.changed==null||(Array.isArray(r.promotion.changed)&&r.promotion.changed.every(x=>typeof x==='string')))))}
// 指示書の未解決点と、監督が決めた扱い。承認する人が差分と一緒に見る（§84）。
function instructionNotes(result){
    const made=Array.isArray(result?.project_instruction_decisions)?result.project_instruction_decisions:[];
    const rest=(Array.isArray(result?.project_instruction_unresolved)?result.project_instruction_unresolved:[]).filter(u=>u&&!made.some(d=>d?.id===u.id));
    return [...made.map(d=>'指示書の判断: '+d.detail+' → '+d.decision),...rest.map(u=>'指示書の注意: '+u.detail)].map(t=>t+'\n').join('');
}
function renderDetail(r){detail=r;$('detail').hidden=false;text('jobTitle',r.request.goal);text('jobBadge',r.category_label||r.status);$('jobBadge').className='badge '+(r.category||r.status);text('jobMeta',r.id+' / '+(r.request.mode||'auto')+' / '+fmtDate(r.created)+(r.request.parent_job_id?' / 親: '+r.request.parent_job_id.slice(0,8):'')+(typeof r.result?.source_revision==='string'?' / 基準コミット: '+r.result.source_revision.slice(0,8):''));const failureLabels={model_idle_timeout:'モデル無応答',step_timeout:'ステップ期限超過',gpu_wait_timeout:'GPUの順番待ちが上限に達した',job_timeout:'ジョブ全体の時間上限超過',step_error:'処理エラー'};text('jobNotice',(r.failure_kind?'原因: '+(failureLabels[r.failure_kind]||r.failure_kind)+'\n':'')+(r.error?r.error+'\n':'')+instructionNotes(r.result)+(r.next_action||''));$('jobNotice').className='notice'+(r.error||r.current_model_state==='model_idle_timeout'?' error':'');const step=r.steps.findLast?.(s=>s.status==='running')||[...r.steps].reverse().find(s=>s.status==='running');metrics('jobMetrics',[['処理段階',jobStageLabel(r.stage)],['全体経過',sec(r.elapsed_seconds)],['現在の役割',step?stepRoleLabel(step.role):'—'],['最終応答',r.last_model_activity?fmtDate(r.last_model_activity):'未取得']]);let deadline=r.current_deadline_seconds;const gpuWait=Number(r.current_gpu_wait_seconds)||0;let elapsed=Math.max(0,(step?.elapsed||0)-gpuWait);const deadlinePct=deadline?Math.min(100,Math.round(100*elapsed/deadline)):0;$('deadlineBar').style.width=deadlinePct+'%';$('deadlineProgress').setAttribute('aria-valuenow',String(deadlinePct));const modelStateLabels={starting:'開始処理',waiting_gpu:'GPU待ち',loading_or_prefill:'モデル準備・入力処理',generating:'生成中',finishing:'終了処理',model_idle_timeout:'モデル無応答'};const idleText=r.current_model_idle_seconds!=null?' / 最終活動から '+sec(r.current_model_idle_seconds)+'（無通信上限 '+sec(r.current_model_idle_timeout_seconds)+'）':'';text('deadlineText',(deadline?'現在の呼び出し: '+sec(elapsed)+' / '+sec(deadline):'実行中のモデル呼び出しなし')+(r.current_model_state?' / '+(modelStateLabels[r.current_model_state]||r.current_model_state):'')+(gpuWait>=1?' / GPU待ち '+sec(gpuWait)+'（期限に数えません）':'')+idleText);// 工程がまだ無いジョブでは空白の表にせず、次に起きることを示す（タスクBB）。
$('steps').replaceChildren(...(r.steps.length?r.steps.map(s=>{let tr=node('tr');[stepRoleLabel(s.role),stepStatusLabel(s.status),sec(s.elapsed),fmtDate(s.created)].forEach(x=>tr.append(node('td',x)));return tr}):[(()=>{let tr=node('tr'),td=node('td','工程はまだありません。ジョブが進行すると、ここに工程ごとの状態が表示されます。','muted');td.colSpan=4;tr.append(td);return tr})()]));const promoted=r.promotion?.status==='promoted';syncDetailButtons();if(promoted){$('promoteStatus').hidden=false;text('promoteStatus','正式反映済み: '+(r.promotion.changed||[]).join(', ')+'\n稼働中プロセスは旧コードのままなので、反映を有効にするには再起動してください。');$('promoteStatus').className='notice ok'}const reg=r.result?.verification?.regressions;const scopeLabel={related:'関係テストのみ',full:'全件',skipped:'回帰対象外（未実行・合格ではない）',none:'回帰未実行（verification_level=none、合格ではない）',profile:'固定テストプロファイル'}[reg?.test_scope]||'—';text('candidateChecks',checkLines(r.contract));text('candidateTests',testRunLines(r.contract));text('verification',r.result?('回帰テスト範囲: '+scopeLabel+(reg?.selection_reason?'\n'+reg.selection_reason:'')+'\n\n'+pretty(r.result.verification)):'未実施 / 途中結果はイベント履歴');text('remoteVerification',r.request.remote?(r.result?.remote_verification?pretty(r.result.remote_verification):'実行中または未実施（イベント履歴を確認）'):'指定なし');text('instructionConflicts',r.result?('確認状態: '+value(r.result.project_instruction_conflict_check)+'（none_detectedは機械的検出なしであり、意味的矛盾が無い保証ではない）\n'+pretty(r.result.project_instruction_conflicts||[])):'未実施 / 途中結果はイベント履歴');text('review',r.result?value(r.result.review_status)+'\n'+value(r.result.review):'未実施');text('git',r.result?pretty(r.result.git||{}):'実行中のコミットはイベント履歴を確認');text('requestText',pretty(r.request)+(r.result?'\n\n計画\n'+value(r.result.plan)+'\n\n受入条件\n'+value(r.result.test_plan):''))}
// イベント／差分ボタンの有効・無効と理由（title）を状態から決め直す。
// 従来は無効化だけ各所で書き換え、title が初期文言のまま残って
// 押せるのに「ジョブを選ぶと使えます」等と食い違っていた（タスクAS）。
function syncEventButtons(){
    $('saveEvents').disabled=eventsReloading||!events.length;
    $('saveEvents').title=eventsReloading?'イベント履歴を読み直し中です':!events.length?'イベントを取得すると保存できます':'表示中のイベントログを保存';
    $('reloadEvents').disabled=eventsReloading||!selected;
    $('reloadEvents').title=eventsReloading?'イベント履歴を読み直し中です':!selected?'ジョブを選ぶと使えます':'イベント履歴を先頭から読み直す';
}
function syncDiffButtons(){
    const loading=!!diffLoadPromise;
    $('loadDiff').disabled=loading||!selected;
    $('loadDiff').title=loading?'差分を取得中です':!selected?'ジョブを選ぶと使えます':'候補の変更差分を取得';
    $('saveDiff').disabled=loading||!(diffLoadedFor===selected&&diff);
    $('saveDiff').title=loading?'差分を取得中です。古い差分は保存できません':diffLoadedFor===selected&&diff?'取得した全差分を保存':diffLoadedFor===selected?'差分がないため保存する内容がありません':'差分を取得すると保存できます';
}
// 実行中推論タブとイベント履歴の描画。直近ステップの入力・出力・計測を集約し、イベントは最新 500 件だけ表示する。
function renderEvents(){const last=(kind)=>[...events].reverse().find(e=>e.kind===kind);const lastStep=last('step_started');const recent=lastStep?events.filter(e=>e.id>=lastStep.id):events;const rec=k=>[...recent].reverse().find(e=>e.kind===k)?.payload||{};const input=rec('model_input'),plan=rec('context_plan'),out=rec('model_output'),meas=rec('model_metrics');const file=last('file_started')?.payload?.file;const planEvent=[...recent].reverse().find(e=>e.kind==='context_plan');const terminalEvent=[...events].reverse().find(e=>['job_failed','job_finished','job_cancelled','job_interrupted','job_timeout','gpu_wait_timeout'].includes(e.kind));const live=detail&&activeStates.includes(detail.status);metrics('modelMetrics',[['モデル',value(input.model||plan.model||meas.model)],['対象ファイル',file||'—'],['コンテキスト',plan.context!=null?value(plan.context)+' / '+value(plan.limit):'—','確保量 / 上限'],['入力トークン',meas.prompt_tokens!=null?value(meas.prompt_tokens):plan.input_estimate!=null?'≈ '+plan.input_estimate:'—',meas.prompt_tokens!=null?'実測':'概算'],['生成トークン',meas.generation_tokens!=null?value(meas.generation_tokens):out.generation_estimate!=null?'≈ '+out.generation_estimate:'—',meas.generation_tokens!=null?'実測':'概算 / 上限 '+value(plan.generation_budget)],['生成速度',meas.generation_tps!=null?meas.generation_tps+' tok/s':out.generation_tps_estimate!=null?'≈ '+out.generation_tps_estimate+' tok/s':'—',meas.generation_tps!=null?'Ollama実測':'途中概算'],['処理時間',sec(out.elapsed)],['初回出力',out.first_output_seconds!=null?sec(out.first_output_seconds):'未取得',out.first_output_kind==='both'?'同時':out.first_output_kind||'出力待ち'],['無応答',out.first_output_seconds!=null?'—':!live&&planEvent&&terminalEvent?sec(terminalEvent.created-planEvent.created):live&&planEvent?sec(Date.now()/1000-planEvent.created):out.no_output_seconds!=null?sec(out.no_output_seconds):'—','最初の出力まで（終了時は終了イベントまで）'],['終了理由',value(meas.finish_reason),live?'推論中・待機中':'最終記録']]);text('modelInput',logText(input.text!==undefined||input.capture?input:null));text('thinking',input.supports_thinking===false?'このモデルは思考（thinking）出力非対応':plan.thinking===false?'今回の呼び出しでは思考（thinking）無効':logText(out.thinking));text('answer',logText(out.answer));text('eventCount',events.length+'件 / 最終ID '+cursor);syncEventButtons();
    // 空状態では「行を選ぶと詳細を表示」のままにせず、次に起きることを示す。
    // イベントが来たら案内文だけを通常文言へ戻し、選択中の詳細は上書きしない（タスクAV）。
    const eventDetailEl=$('eventDetail');
    if(!events.length)eventDetailEl.textContent='イベントはまだありません。ジョブが進行すると、ここに履歴が表示されます。';
    else if(eventDetailEl.textContent.startsWith('イベントはまだありません')||eventDetailEl.textContent.startsWith('イベント履歴を読み込み中'))eventDetailEl.textContent='行を選ぶと詳細を表示';let rows=events.slice(-500).reverse().map(e=>{let tr=node('tr'),p=e.payload||{};let b=node('button',e.kind);b.type='button';const eventTime=new Date(e.created*1000).toLocaleTimeString('ja-JP');b.ariaLabel='イベント '+e.kind+'（'+eventTime+'）の詳細を表示';b.title=b.ariaLabel;b.onclick=()=>text('eventDetail',pretty(e));tr.append(node('td',eventTime),node('td'));tr.children[1].append(b);tr.append(node('td',[p.role,p.model,p.file,p.status,p.reason,p.error].filter(Boolean).join(' / ').slice(0,250)));return tr});if(!rows.length){let tr=node('tr'),td=node('td','イベントはまだありません。ジョブが進行すると、ここに履歴が表示されます。','muted');td.colSpan=3;tr.append(td);rows=[tr]}$('eventRows').replaceChildren(...rows)}
// イベントをカーソルで差分取得する。世代番号（generation と取得ごとの eventsTicket）で古い応答を捨て、
// 自動更新と再読込が重なっても同じイベントを二重に取り込まない。保持は最新 1000 件まで（タスクZ）。
let eventsTicket=0,eventsReloading=false;
async function loadEvents(reset=false){if(!selected)return;const id=selected,gen=generation,ticket=++eventsTicket;if(reset){cursor=0;events=[]}let pages=0;try{do{let p=await api(apiBase+'/jobs/'+id+'/events?after='+cursor+'&limit=200');if(selected!==id||generation!==gen||ticket!==eventsTicket)return;const nextAfter=p&&p.next_after==null?cursor:p?.next_after;if(!p||!Array.isArray(p.events)||p.events.some(e=>!e||typeof e!=='object')||!Number.isFinite(nextAfter)||(p.has_more&&nextAfter<=cursor))throw Error('イベント履歴の応答を読み取れませんでした。「先頭から読み直す」を押して再試行してください');events.push(...p.events);cursor=nextAfter;events=events.slice(-1000);if(!p.has_more)break}while(++pages<6)}catch(e){if(selected!==id||generation!==gen||ticket!==eventsTicket)return;throw e}renderEvents()}
// ジョブ選択。表示状態を初期化してから詳細とイベントを読み直す。
async function selectJob(id){if(selected!==id)closeRejectForm();if(unreadJobs.delete(id))renderJobNotify();selected=id;generation++;cursor=0;events=[];diff='';diffLoadedFor=null;diffTicket++;eventsTicket++;$('promoteStatus').hidden=true;text('diffText','差分はまだ取得していません。「差分を取得」を押してください。');text('diffNote','');$('diffText').removeAttribute('aria-busy');diffLoadPromise=null;diffLoadingFor=null;syncDiffButtons();syncEventButtons();text('eventDetail','イベント履歴を読み込み中です…');
// 選択直後から旧ジョブの詳細で中止・再試行・継承・正式反映を
// 押せないようにする（対象IDだけ先に切り替わり、確認文や差分
// ハッシュが旧ジョブのままになる取り違え防止）。取得失敗時も
// 無効のままにして、選び直しで再試行できることを示す。
detail=null;syncDetailButtons();$('detail').hidden=false;text('jobTitle','ジョブ詳細を読み込み中…');text('jobMeta',id.slice(0,8));text('jobNotice','');
// 旧ジョブのバッジ・指標・工程・検証・イベント等が新しい選択の
// 詳細に見えないよう、取得前に表示を空へ戻す（タスクBI）。
text('jobBadge','');$('jobBadge').className='badge';$('jobMetrics').replaceChildren();$('steps').replaceChildren();$('deadlineBar').style.width='0%';$('deadlineProgress').setAttribute('aria-valuenow','0');text('deadlineText','');$('modelMetrics').replaceChildren();for(const panelId of ['modelInput','thinking','answer','verification','remoteVerification','instructionConflicts','review','git','requestText'])text(panelId,'未取得');text('candidateChecks','未取得');text('candidateTests','未取得');$('eventRows').replaceChildren();text('eventCount','');syncEventButtons();
let gen=generation;let r;
try{r=await api(apiBase+'/jobs/'+id);if(!validJobDetail(r))throw Error('ジョブ詳細の応答を読み取れませんでした')}catch(e){if(gen!==generation)return;text('jobTitle','ジョブ詳細を取得できませんでした');text('jobNotice','ジョブ詳細を取得できませんでした: '+e.message+'。接続と権限を確認して、一覧からこのジョブを選び直して再試行してください。詳細が表示されるまで中止・再試行・継承・正式反映は操作できません。');throw new Error('ジョブ詳細を取得できませんでした: '+e.message+'。接続と権限を確認して、一覧から選び直してください。')}
if(gen!==generation)return;renderDetail(r);
try{await loadEvents();await loadJobs()}catch(e){if(gen!==generation)return;throw new Error('ジョブ詳細は表示しましたが、イベント履歴または一覧を更新できませんでした: '+e.message+'。「更新」を押して確認してください。ジョブの再投入は不要です。')}}
// 定期更新の本体。多重実行を防ぎ、401 のときは未認証状態に戻して接続を促す。
// 部分失敗時は失敗した取得を名指しし、成功済みの稼働状況表示を「取得失敗」へ戻さない。
// ヘッダー・入口ボタンが押せない理由（接続中・更新中・投入中・計画
// 操作中・計画読込中）を title で示し、押せる見た目で無反応にしない。
// 実行中フラグは後方で宣言されるものを含むため、呼び出しは初期化後に限る
// （タスクAT）。
function syncHeaderButtons(){
    const refreshReason=connecting?'接続中です':refreshing?'更新中です':null;
    $('refresh').disabled=!!refreshReason;
    $('refresh').title=refreshReason||'稼働状況とジョブ一覧を更新';
    $('connect').disabled=connecting;
    $('connect').title=connecting?'接続中です':'接続';
    $('key').disabled=connecting;
    $('key').title=connecting?'接続中は変更できません':'接続キー（Enterで接続）';
    const submitting=typeof jobSubmitting!=='undefined'&&jobSubmitting;
    $('newJob').disabled=submitting;
    $('newJob').title=submitting?'ジョブを投入中です。完了してから開き直してください':'新しい開発ジョブを作成';
    const wfBusy=typeof workflowBusy!=='undefined'&&workflowBusy;
    const wfLoading=typeof workflowsLoading!=='undefined'&&workflowsLoading;
    const wfReason=wfBusy?'開発計画を操作中です':wfLoading?'開発計画を読み込み中です':null;
    for(const [id,label] of [['workflowList','開発計画を表示'],
        ['refreshWorkflows','開発計画の一覧を更新']]){
        $(id).disabled=!!wfReason;$(id).title=wfReason||label;
    }
    for(const [id,label] of [['closeWorkflow','閉じる'],
        ['workflowExample','開発計画の入力例を表示'],
        ['submitWorkflow','計画を登録・実行']]){
        $(id).disabled=wfBusy;
        $(id).title=wfBusy?'開発計画を操作中です':label;
    }
}
async function refresh(){if(refreshing||!signedIn)return;refreshing=true;syncHeaderButtons();let stage='稼働状況';try{await loadHealth();stage='ジョブ一覧';await loadJobs();if(selected){let id=selected,gen=generation;stage='ジョブ詳細';let r=await api(apiBase+'/jobs/'+id);if(gen===generation&&id===selected){if(!validJobDetail(r))throw Error('ジョブ詳細の応答を読み取れませんでした');renderDetail(r);stage='イベント履歴';await loadEvents()}}if(!$('workflowPanel').hidden){stage='開発計画';await loadWorkflows()}error(null)}catch(e){if(e.status===401){signedIn=false;setAccountBadge(null)}if(e.status===401)text('healthText','認証が必要');else if(stage==='稼働状況')text('healthText','取得失敗');error(new Error(stage+'を更新できませんでした: '+e.message+'。'+(stage==='稼働状況'?'接続と権限を確認して、「更新」をもう一度押してください。':'稼働状況の表示は更新済みです。「更新」を押してください。')))}finally{refreshing=false;syncHeaderButtons()}}
// 接続。中継経由はセッションを確立してキー欄を空にし、自宅直接接続は sessionStorage にだけ保持する。
let connecting=false;
$('connect').onclick=async()=>{
    if(connecting)return;
    const entered=$('key').value.trim();
    if(!entered){error(new Error('接続キーを入力してください（中継経由はWeb UI接続用キー、自宅直接接続は api-key.txt の値）。'));$('key').focus();return}
    // 直接接続の確認前に key を差し替えるため、失敗したら以前の
    // 接続キーへ戻す。未確認のキーを残すと自動更新まで誤ったキーで
    // 失敗し続け、保存済みのキーまで使えなくなる（タスクAO）。
    const previousKey=key;
    connecting=true;for(const id of ['connect','key','refresh'])$(id).disabled=true;syncHeaderButtons();$('healthText').setAttribute('aria-busy','true');text('healthText','接続中…');
    try{
        if(remoteWeb){
            await api('/session',{method:'POST',headers:{Authorization:'Bearer '+entered}});
            $('key').value='';
        }else{
            key=entered;await api(apiBase+'/health');sessionStorage.setItem(keySlot,key);
        }
        signedIn=true;await refresh();await loadAccountBadge();
    }catch(e){if(!remoteWeb)key=previousKey;error(new Error('接続できませんでした: '+e.message+'。キーが正しいか確認して、もう一度「接続」を押してください。'+(!remoteWeb&&previousKey?'以前の接続キーに戻しました。':'')));text('healthText',!remoteWeb&&previousKey?'接続失敗（以前のキーに戻しました）':'認証が必要')}
    finally{connecting=false;for(const id of ['connect','key','refresh'])$(id).disabled=false;syncHeaderButtons();$('healthText').removeAttribute('aria-busy')}
};$('key').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();$('connect').click()}};$('refresh').onclick=()=>{if(connecting)return;loadAccountBadge();refresh()};
// IME変換中の未確定文字列では検索せず、確定後に検索する（タスクAP）。
let searchTimer;const scheduleJobSearch=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{offset=0;loadJobs(true).catch(showJobsLoadError)},300)};$('search').oninput=e=>{if(!e.isComposing)scheduleJobSearch()};$('search').addEventListener('compositionend',scheduleJobSearch);$('filter').onchange=()=>{offset=0;loadJobs(true).catch(showJobsLoadError)};
// ページ移動は成功するまで確定させない。失敗したら表示中のページへ
// offset を戻し、次に「次へ」を押して1ページ飛ばさないようにする。
// 移動中は前へ／次へを止めて連打でページを飛ばさない（タスクAF）。
let jobsPaging=false;
// 前へ／次へが押せない理由（最初／最後のページ・移動中）を title で示す（タスクAR）。
function syncPageButtons(pageOffset=offset){
    $('prev').disabled=jobsPaging||jobsListBlocking||pageOffset===0;
    $('prev').title=jobsPaging?'ページを移動中です':jobsListBlocking?'ジョブ一覧を更新中です':pageOffset===0?'最初のページです':'前のページへ';
    $('next').disabled=jobsPaging||jobsListBlocking||!jobsNextAvailable;
    $('next').title=jobsPaging?'ページを移動中です':jobsListBlocking?'ジョブ一覧を更新中です':!jobsNextAvailable?'次のページはありません':'次のページへ';
}
async function loadJobsPage(nextOffset){if(jobsPaging)return;jobsPaging=true;syncPageButtons();const prevOffset=offset;offset=nextOffset;try{await loadJobs()}catch(e){if(offset===nextOffset)offset=prevOffset;throw e}finally{jobsPaging=false;syncPageButtons()}}
$('prev').onclick=()=>loadJobsPage(Math.max(0,offset-pageSize)).catch(e=>showJobsLoadError(e,true));$('next').onclick=()=>loadJobsPage(offset+pageSize).catch(e=>showJobsLoadError(e,true));
// ジョブ投入フォーム。実装経路（mode）で必須欄を切り替える。
function modeFields(){let m=$('mode').value;$('supervisorFields').hidden=m==='auto';$('rangeField').hidden=m==='patch';$('patchField').hidden=m!=='patch'}$('mode').onchange=()=>{$('localReview').checked=$('mode').value==='auto';modeFields()};
// 新規／再試行／候補継承でフォームを開く。再試行・継承時は元要求を復元する（パッチ本文だけは再入力）。
// フォームを開き直すと入力欄が初期化されるため、表示中に入力した
// ジョブ指示がある場合は確認なしに消さない（タスクAQ）。閉じた後の
// 再オープンは明示的な閉鎖後なので確認しない。
function jobFormDirty(){return !$('formPanel').hidden&&([...$('rangeRows').querySelectorAll('input'),...$('patchRows').querySelectorAll('input,textarea')].some(el=>el.value.trim())||['goal','files','newFiles','deletedFiles','instructionDecisions','parent','plan','acceptance','remoteTarget','remoteWorkspace','remoteProfile','remoteBaseSha'].some(id=>$(id).value.trim()))}
function openForm(req=null,retry=null){if(jobSubmitting){text('formStatus','ジョブを投入中です。完了してから開き直してください。');return}if(jobFormDirty()&&!confirm('入力中のジョブ指示を破棄して開き直しますか？入力内容は消えます。'))return;$('formPanel').hidden=false;formRetry=retry;$('jobForm').reset();$('jobForm').querySelectorAll('[aria-invalid]').forEach(el=>el.removeAttribute('aria-invalid'));$('goal').value=req?.goal||'';$('mode').value=req?.mode||'auto';$('workspace').value=req?.workspace||'self';$('files').value=(req?.files||[]).filter(n=>!(req?.new_files||[]).includes(n)).join('\n');$('newFiles').value=(req?.new_files||[]).join('\n');$('deletedFiles').value=(req?.deleted_files||[]).join('\n');$('instructionDecisions').value=(req?.instruction_decisions||[]).map(d=>d.id+': '+d.decision).join('\n');$('parent').value=req?.parent_job_id||'';$('plan').value=req?.plan||'';$('acceptance').value=req?.acceptance||'';setRangeRows($('rangeRows'),req?.ranges);setPatchRows($('patchRows'),{});$('localReview').checked=req?.local_review??true;$('remoteMethod').value=req?.remote?.method||'';$('remoteTarget').value=req?.remote?.target||'';$('remoteWorkspace').value=req?.remote?.workspace||'';$('remoteProfile').value=req?.remote?.profile||'';$('remoteBaseSha').value=req?.remote?.base_sha||'';$('remoteTimeout').value=req?.remote?.timeout_seconds||'';$('remoteKeep').checked=!!req?.remote?.keep_worktree;modeFields();text('formStatus',retry?'再試行元: '+retry+'（パッチ本文は再入力）':'');$('formPanel').scrollIntoView({block:'start'});$('goal').focus()}
$('newJob').onclick=()=>openForm();$('closeForm').onclick=()=>{if(jobSubmitting)return;$('formPanel').hidden=true;formRetry=null;$('newJob').focus()};$('retryJob').onclick=()=>{if(detail&&!cancelling&&!promoting)openForm(detail.request,detail.id)};$('extendJob').onclick=()=>{if(detail&&!cancelling&&!promoting)openForm({workspace:detail.request.workspace,parent_job_id:detail.id,mode:'direct',local_review:false})};
// ジョブ投入。送信中は入力・閉じる・開き直しも固定して二重投入と
// 投入開始後の編集が完了時の閉鎖で黙って消えることを防ぎ、client_request_id を付ける。
let jobSubmitting=false;
function setJobFormDisabled(v){for(const el of $('jobForm').querySelectorAll('input,select,textarea,button'))el.disabled=v;$('closeForm').disabled=v;$('closeForm').title=v?'ジョブを投入中は閉じられません':'閉じる';$('submitJob').title=v?'ジョブを投入中です':'候補作成を開始';syncHeaderButtons();if(v)$('formPanel').setAttribute('aria-busy','true');else $('formPanel').removeAttribute('aria-busy')}
// 投入前の入力検証。サーバーの汎用英語エラー（goal and 1-8 explicit
// files required 等）で返される前に、欄名・直し方・対象欄への
// aria-invalid とフォーカスで具体的に止める（タスクBE）。検証は
// フォームを無効化する前に行う。無効化後では focus() が効かず、
// 入力欄のエラーでも対象欄へ移れなかった。
function jobFieldError(id,message){const el=$(id);el.setAttribute('aria-invalid','true');el.focus();throw new Error(message)}
function validateJobForm(){
    const m=$('mode').value,goal=$('goal').value.trim(),workspace=$('workspace').value.trim();
    const files=lines('files'),newFiles=lines('newFiles'),deletedFiles=m==='patch'?lines('deletedFiles'):[];
    const patches=m==='patch'?collectPatches($('patchRows'),'厳密な編集内容'):{};
    declareRenames(patches,newFiles,deletedFiles);
    if(!goal)jobFieldError('goal','改修目標が空です。何をどう変えるか入力してください（空白のみは不可）');
    if(goal.length>8000)jobFieldError('goal','改修目標は8000文字以内です（現在'+goal.length+'文字）');
    if(!workspace)jobFieldError('workspace','ワークスペースが空です。self か登録済みワークスペース名を入力してください');
    if(!files.length&&!newFiles.length&&!deletedFiles.length)jobFieldError('files','対象ファイルがありません。既存ファイルか新規ファイルを1行1件で1件以上入力してください');
    const total=files.length+newFiles.length+deletedFiles.length;
    if(total>8)jobFieldError(files.length>8?'files':newFiles.length>8||!deletedFiles.length?'newFiles':'deletedFiles','対象ファイルは既存・新規合わせて8件までです'+(deletedFiles.length?'。消すファイルも数に入ります':'')+'（現在'+total+'件）。件数を減らしてください');
    const seen=new Map();
    for(const [id,list] of [['files',files],['newFiles',newFiles],['deletedFiles',deletedFiles]])for(const name of list){
        const key=name.toLowerCase();
        if(seen.has(key))jobFieldError(id,'ファイル「'+name+'」が重複しています（大文字小文字違いも同じ扱い）。'+(id==='deletedFiles'?'消すファイルは、ほかの欄から外してください':'既存・新規のどちらか一方だけにしてください'));
        seen.set(key,name);
    }
    const req={goal,workspace,files,new_files:newFiles,mode:m,local_review:$('localReview').checked,client_request_id:crypto.randomUUID?crypto.randomUUID():String(Date.now())+'-'+Math.random().toString(36).slice(2)};
    if(deletedFiles.length||formRetry)req.deleted_files=deletedFiles;
    const decisions=collectDecisions('instructionDecisions',m=>jobFieldError('instructionDecisions',m));
    if(decisions.length||formRetry)req.instruction_decisions=decisions;
    if($('parent').value.trim())req.parent_job_id=$('parent').value.trim();else if(formRetry)req.parent_job_id=null;
    if(m!=='auto'){
        req.plan=$('plan').value.trim();req.acceptance=$('acceptance').value.trim();
        if(!req.plan)jobFieldError('plan','設計・実装指示が空です。直接／パッチ方式では必須です（空白のみは不可）');
        if(req.plan.length>8000)jobFieldError('plan','設計・実装指示は8000文字以内です（現在'+req.plan.length+'文字）');
        if(!req.acceptance)jobFieldError('acceptance','受入条件が空です。直接／パッチ方式では必須です（空白のみは不可）');
        if(req.acceptance.length>8000)jobFieldError('acceptance','受入条件は8000文字以内です（現在'+req.acceptance.length+'文字）');
    }
    req.ranges=m==='patch'?{}:collectRanges($('rangeRows'),'編集行範囲');
    if(m!=='patch')for(const name of Object.keys(req.ranges))
        if(!files.includes(name))jobFieldError('files','編集行範囲の「'+name+'」は既存ファイルにありません。既存ファイルへ追加するか、範囲から外してください');
    req.patches=patches;
    if(m==='patch'){
        const declared=[...files,...newFiles],keys=Object.keys(req.patches);
        const missing=declared.filter(n=>!keys.includes(n)),extra=keys.filter(n=>!declared.includes(n));
        if(missing.length||extra.length)jobFieldError('files','厳密な編集内容の対象が宣言ファイルと一致しません'+(missing.length?'。不足: '+missing.join(', '):'')+(extra.length?'。余分: '+extra.join(', '):'')+'。既存・新規ファイル全件分を過不足なく入れてください');
    }
    if($('remoteMethod').value){
        const method=$('remoteMethod').value,target=$('remoteTarget').value.trim(),profile=$('remoteProfile').value.trim(),baseSha=$('remoteBaseSha').value.trim(),remoteWorkspace=$('remoteWorkspace').value.trim();
        if(!/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(target))jobFieldError('remoteTarget','リモート検証の対象が未入力か形式不正です。登録済みSSHターゲット名／エージェントIDを入力してください');
        if(!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(profile))jobFieldError('remoteProfile','固定テストプロファイルが未入力か形式不正です。対象側に登録済みのプロファイル名を入力してください');
        if(!/^([0-9a-f]{40}|[0-9a-f]{64})$/.test(baseSha))jobFieldError('remoteBaseSha','基準SHAは40桁（または64桁）の小文字16進のフルSHAで入力してください（短縮形・大文字は不可）');
        if(method==='ssh'&&remoteWorkspace)jobFieldError('remoteWorkspace','エージェント側ワークスペースはエージェント方式のみです。SSH方式では空にしてください');
        if(remoteWorkspace&&!/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(remoteWorkspace))jobFieldError('remoteWorkspace','エージェント側ワークスペースの形式が不正です。エージェントに登録済みの名前を入力してください');
        req.remote={method,target,profile,base_sha:baseSha,keep_worktree:$('remoteKeep').checked};
        if(remoteWorkspace)req.remote.workspace=remoteWorkspace;
        if($('remoteTimeout').value.trim()){
            const timeout=Number($('remoteTimeout').value);
            if(!Number.isInteger(timeout)||timeout<30||timeout>3600)jobFieldError('remoteTimeout','タイムアウト秒は30〜3600の整数で入力してください（空欄なら既定900秒）');
            req.remote.timeout_seconds=timeout;
        }
    }else if(formRetry)req.remote=null;
    return req;
}
for(const id of ['goal','workspace','files','newFiles','plan','acceptance','remoteTarget','remoteWorkspace','remoteProfile','remoteBaseSha','remoteTimeout'])$(id).addEventListener('input',e=>e.target.removeAttribute('aria-invalid'));
$('jobForm').onsubmit=async e=>{e.preventDefault();if(jobSubmitting)return;let req;try{req=validateJobForm()}catch(err){text('formStatus','投入できませんでした: '+err.message+'。');error(err);return}jobSubmitting=true;setJobFormDisabled(true);text('formStatus','ジョブを投入中…');let submitted=null,submittedMaybe=false;try{let r=formRetry?await post(apiBase+'/jobs/'+formRetry+'/retry',{...req,confirm:true}):await post(apiBase+'/jobs',{...req,confirm:true});submittedMaybe=true;// 応答のIDが壊れていると catch 側で落ち、投入済みか分からないまま再投入を招いた（タスクBV）。
if(!r||r.id==null||r.id==='')throw Error('ジョブ投入の応答を読み取れませんでした');submitted=String(r.id);$('formPanel').hidden=true;formRetry=null;await selectJob(submitted);$('jobTitle').focus();error(null)}catch(e){if(submitted){error(new Error('ジョブは投入済みです（ID: '+submitted.slice(0,8)+'）が、詳細を開けませんでした: '+e.message+'。一覧から選んで確認してください。再投入は不要です。'))}else if(submittedMaybe){text('formStatus','ジョブだけ投入されている可能性があります: '+e.message+'。再投入する前に「更新」で一覧を確認してください。');error(new Error('ジョブだけ投入されている可能性があります: '+e.message+'。再投入する前に一覧を確認してください。'))}else{text('formStatus','投入できませんでした: '+e.message+'。');error(e)}}finally{jobSubmitting=false;setJobFormDisabled(false)}};
// 中止・イベント再読込・差分取得。差分は分割取得し、表示上限を超えたらエラーにする。
// 取得中に選択ジョブが変わったら結果を捨てる。
let cancelling=false;
$('cancelJob').onclick=async()=>{if(!selected||$('cancelJob').disabled)return;let id=selected,name=(detail?.request?.goal||id).slice(0,80);if(!confirm('候補ジョブ「'+name+'」を中止しますか？実行中の処理は止まり、稼働版には反映されません。'))return;cancelling=true;syncDetailButtons();let cancelled=false;try{await api(apiBase+'/jobs/'+id,{method:'DELETE'});cancelled=true;await refresh()}catch(e){error(new Error(cancelled?'候補ジョブ「'+name+'」の中止は完了しましたが、一覧を更新できませんでした: '+e.message+'。「更新」を押して状態を確認してください。再中止は不要です。':'候補ジョブ「'+name+'」を中止できませんでした: '+e.message+'。状態を更新して、実行中かどうか確認してください。'))}finally{cancelling=false;if(selected===id&&detail?.id===id&&!promoting){if(cancelled)detail.status='cancelled';syncDetailButtons()}else if(detail&&!promoting)renderDetail(detail)}};
// 正式反映。差分未確認なら先に差分タブで表示し、確認後に再度押してもらう。
// 確認ダイアログを通った場合だけ confirm=true と差分ハッシュを送る。
// 差分取得中・反映中の二重押しを防ぎ、差分取得失敗時は反映を実行せず、
// 反映成功後の再読込失敗を反映失敗と混同させない（押し直しで再反映になる）。
let promoting=false;
$('promoteJob').onclick=async()=>{if(!selected||!detail||promoting||cancelling)return;const id=selected;promoting=true;syncDetailButtons();let promoted=false;try{if(diffLoadedFor!==id||!diffIsFinal){switchTab('diff');await $('loadDiff').onclick();if(selected!==id)return;$('promoteStatus').hidden=false;if(diffLoadedFor!==id||!diffIsFinal){text('promoteStatus','差分を取得できなかったため、正式反映は実行していません。「差分を取得」で再試行し、差分を確認してから「正式反映」を押してください。');$('promoteStatus').className='notice error'}else{text('promoteStatus','差分を確認して、問題なければもう一度「正式反映」を押してください。');$('promoteStatus').className='notice'}return}const files=detail.result?.files||[];const reg=detail.result?.verification?.regressions;const gone=detail.result?.deleted_files||[];if(!confirm('この候補を正式反映しますか？\n対象: '+files.join(', ')+(gone.length?'\n消すファイル: '+gone.join(', '):'')+'\n回帰テスト: '+(reg?.test_scope||'—')+' / '+(reg?.status||'—')+'\n反映後は再起動が必要です。'))return;let r;try{r=await post(apiBase+'/jobs/'+id+'/promote',{confirm:true,diff_hash:detail.result?.diff_hash});if(!r||typeof r!=='object'||!Array.isArray(r.changed)||r.changed.some(x=>typeof x!=='string')||(r.detail!=null&&typeof r.detail!=='string'))throw Error('正式反映の応答を読み取れませんでした。反映だけ完了している可能性があります')}catch(e){$('promoteStatus').hidden=false;text('promoteStatus','正式反映に失敗: '+e.message+'。状態を更新して、反映済みでないか確認してから再実行してください。');$('promoteStatus').className='notice error';return}promoted=true;$('promoteStatus').hidden=false;text('promoteStatus',(r.detail||'正式反映しました')+'\n対象: '+(r.changed||[]).join(', '));$('promoteStatus').className='notice ok';try{await refresh()}catch(e){text('promoteStatus',$('promoteStatus').textContent+'\n正式反映は完了しましたが、一覧を更新できませんでした: '+e.message+'。「更新」を押して確認してください。再反映は不要です。')}}finally{promoting=false;if(selected===id&&detail?.id===id&&!cancelling){if(promoted)detail.promotion={...(detail.promotion||{}),status:'promoted'};syncDetailButtons()}else if(detail&&!cancelling)renderDetail(detail)}};
// 反映を元に戻す（A-02）。途中で止まった反映の復旧にも使う。結果が読めない
// ときは、戻ったとは書かず、状態の確認を促す。
$('rollbackJob').onclick=async()=>{
    if(!selected||!detail||promoting||cancelling||$('rollbackJob').disabled)return;
    const id=selected,files=detail.promotion?.changed||[];
    if(!confirm('反映する前の内容へ戻しますか？\n対象: '+files.join(', ')+'\n戻した後は再起動が必要です。'))return;
    promoting=true;syncDetailButtons();
    const report=(message,kind)=>{$('promoteStatus').hidden=false;text('promoteStatus',message);$('promoteStatus').className='notice '+kind};
    let done=false;
    try{
        const r=await post(apiBase+'/jobs/'+id+'/rollback',{confirm:true});
        if(!r||r.rolled_back!==true)throw Error('応答を読み取れませんでした。戻っている可能性があります');
        done=true;report((r.detail||'元に戻しました')+'\n対象: '+files.join(', '),'ok');
        await refresh();
    }catch(e){
        report(done?$('promoteStatus').textContent+'\n一覧を更新できませんでした: '+e.message+'。「更新」を押してください。'
            :e.status>=400&&e.status<500?'元に戻していません: '+e.message
            :'元に戻せたか確認できませんでした: '+e.message+'\n「更新」を押して、今の状態を確かめてください。',done?'ok':'error');
    }finally{
        promoting=false;
        if(selected===id&&detail?.id===id&&!cancelling){if(done)detail.promotion={...(detail.promotion||{}),status:'rolled_back'};syncDetailButtons()}
        else if(detail&&!cancelling)renderDetail(detail);
    }
};
// 却下（§77）。理由を必須にし、記録後は候補を残したまま承認待ちから外す。
// 入力中に別のジョブへ移ったら閉じ、理由を別の候補へ付けない。
let rejecting=false;
function closeRejectForm(){$('rejectForm').hidden=true;$('rejectReason').value='';text('rejectStatus','');$('rejectJob').setAttribute('aria-expanded','false')}
$('rejectJob').onclick=()=>{if(!detail||$('rejectJob').disabled)return;$('rejectForm').hidden=false;$('rejectJob').setAttribute('aria-expanded','true');$('rejectReason').focus()};
$('rejectCancel').onclick=()=>{closeRejectForm();$('rejectJob').focus()};
$('rejectForm').onsubmit=async event=>{
    event.preventDefault();
    const id=selected,reason=$('rejectReason').value.trim();
    if(!id||detail?.id!==id||$('rejectJob').disabled)return;
    if(!reason){text('rejectStatus','却下の理由を入力してください。');$('rejectReason').focus();return}
    rejecting=true;syncDetailButtons();text('rejectStatus','却下を記録中です…');
    try{
        const r=await post(apiBase+'/jobs/'+id+'/reject',{reason});
        if(!r||r.status!=='rejected')throw Error('却下の応答を読み取れませんでした。「更新」を押して状態を確認してください');
        if(selected===id){if(detail?.id===id)detail.rejection={reason:r.reason};closeRejectForm()}
        try{await refresh()}catch(e){error(new Error('却下は記録しましたが、一覧を更新できませんでした: '+e.message+'。「更新」を押して確認してください。'))}
    }catch(e){if(selected===id)text('rejectStatus','却下を記録できませんでした: '+e.message+'。');else error(e)}
    finally{rejecting=false;syncDetailButtons()}
};
// 差分は行単位で色分けする。textContent 経由で組み立て、差分本文をHTMLとして解釈しない。
// 差分の規模（ファイル数・追加/削除行数）を要約する。+++/--- の見出し行は数えない。
function diffSummary(out){let files=0,add=0,del=0;for(const line of (out||'').split('\n')){if(line.startsWith('diff --git '))files++;else if(line.startsWith('+')&&!line.startsWith('+++'))add++;else if(line.startsWith('-')&&!line.startsWith('---'))del++}return 'ファイル'+files+'件 / +'+add+'行 / -'+del+'行'}
function renderDiff(out){const pre=$('diffText');pre.replaceChildren(...(out?out.split('\n').map(line=>{let cls=line.startsWith('@@')?'diff-hunk':line.startsWith('+++')||line.startsWith('---')?'diff-meta':line.startsWith('+')?'diff-add':line.startsWith('-')?'diff-del':'';let span=node('span',line+'\n',cls);return span}):[node('span','差分はありません（候補の変更がまだ無いか、稼働版と同一です）。「差分を取得」で再確認できます。')]))}
// 先頭からの読み直しは連打で重ねず、読み直し中は空・途中状態の
// ログを保存させない。失敗したら表示中の履歴とカーソルへ戻し、
// 表示と内部状態が食い違ったまま保存できてしまう経路を塞ぐ（タスクAG）。
$('reloadEvents').onclick=()=>{(async()=>{if(eventsReloading||!selected)return;eventsReloading=true;syncEventButtons();$('eventRows').setAttribute('aria-busy','true');const id=selected,gen=generation,prevEvents=events,prevCursor=cursor;try{await loadEvents(true)}catch(e){if(selected===id&&generation===gen){events=prevEvents;cursor=prevCursor;renderEvents()}throw new Error('イベント履歴を読み直せませんでした: '+e.message+'。「先頭から読み直す」で再試行してください。')}finally{eventsReloading=false;$('eventRows').removeAttribute('aria-busy');syncEventButtons()}})().catch(error)};$('saveEvents').onclick=()=>{if(eventsReloading)return;if(!events.length){text('eventCount','保存するイベントがまだありません。ジョブが進行して履歴が表示されてから保存してください。');return}const name=(selected||'job')+'-events.json';try{save(name,pretty(events));text('eventCount','表示ログを保存しました: '+name+'（'+events.length+'件）')}catch(e){text('eventCount','表示ログを保存できませんでした: '+e.message+'。')}};
// 差分取得は同じジョブで重ねない。正式反映が取得中の差分を待つ場合も
// 同じPromiseを返し、取得完了前に「取得できなかった」と誤判定しない。
// 取得中は保存ボタンも止め、古い差分を新しい差分として保存させない。
let diffTicket=0,diffLoadPromise=null,diffLoadingFor=null;
// 作成中の途中経過を見ただけでは、正式反映の前の「差分を見た」に数えない（§98）。
let diffIsFinal=false;
function loadDiff(){if(!selected){syncDiffButtons();text('diffNote','ジョブを選んでから「差分を取得」を押してください。');return Promise.resolve()}let id=selected;if(diffLoadPromise&&diffLoadingFor===id)return diffLoadPromise;const ticket=++diffTicket;diffLoadingFor=id;$('diffText').setAttribute('aria-busy','true');text('diffNote','差分を取得中…');diffLoadPromise=(async()=>{try{let out='',off=0,p;do{p=await api(apiBase+'/jobs/'+id+'/diff?offset='+off);if(!p||typeof p.text!=='string'||!(p.next_offset===null||(Number.isFinite(p.next_offset)&&p.next_offset>off)))throw Error('差分の応答を読み取れませんでした');out+=p.text;off=p.next_offset;if(out.length>15000000)throw Error('差分が表示上限を超えている')}while(off!==null);if(selected!==id||ticket!==diffTicket)return;diff=out;diffLoadedFor=id;diffIsFinal=p.complete===true;renderDiff(out);const making=['queued','running'].includes(p.status);text('diffNote',making&&!out?'候補を作っている途中です。終わってから「差分を取得」を押してください。':(p.complete?'完了候補':making?'作成中の途中経過':'途中チェックポイント')+'（'+diffSummary(out)+'）'+(out?'':' / 差分なし'))}catch(e){if(ticket===diffTicket)text('diffNote','差分を取得できませんでした: '+e.message+'。「差分を取得」で再試行してください。')}finally{if(ticket===diffTicket){diffLoadPromise=null;diffLoadingFor=null;syncDiffButtons();$('diffText').removeAttribute('aria-busy')}}})();syncDiffButtons();return diffLoadPromise}
$('loadDiff').onclick=()=>loadDiff();$('saveDiff').onclick=()=>{if(diffLoadedFor!==selected||!diff){text('diffNote','保存する差分がありません。「差分を取得」で取得してから保存してください。');return}const name=(selected||'job')+'.diff';try{save(name,diff);text('diffNote','全差分を保存しました: '+name+'（'+diffSummary(diff)+'）')}catch(e){text('diffNote','全差分を保存できませんでした: '+e.message+'。')}};
// 診断応答が壊れていると "null" 等を結果として表示してしまう。
// 表示前に検証し、取得失敗として再試行案内へ回す（タスクBX）。
let diagnosticTicket=0;
const diagnosticButtons=['vram','policy','vramHistory','ide'];
for(const [id,path,label] of [['vram','/api/v1/vram','GPU実測'],['policy','/api/v1/vram/policy','コンテキスト評価'],['vramHistory','/api/v1/vram/history','測定履歴'],['ide',apiBase+'/ide-diagnostics','IDE履歴']]){$(id).onclick=async()=>{const ticket=++diagnosticTicket;for(const b of diagnosticButtons)$(b).disabled=true;for(const b of diagnosticButtons)$(b).title=label+'を取得中です';$('diagnostic').setAttribute('aria-busy','true');text('diagnostic',label+'を取得中…');try{const result=await api(path);if(ticket!==diagnosticTicket)return;if(!result||typeof result!=='object')throw Error(label+'の応答を読み取れませんでした');text('diagnostic',pretty(result))}catch(e){if(ticket===diagnosticTicket)text('diagnostic',label+'を取得できませんでした: '+e.message+'。接続と権限を確認して、もう一度「'+label+'」を押してください。')}finally{for(const b of diagnosticButtons)$(b).disabled=false;for(const [b,,l] of [['vram',,'GPU実測'],['policy',,'コンテキスト評価'],['vramHistory',,'測定履歴'],['ide',,'IDE履歴']])$(b).title=l+'を取得';$('diagnostic').removeAttribute('aria-busy')}}}
