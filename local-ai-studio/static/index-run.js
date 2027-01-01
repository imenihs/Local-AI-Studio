// 生成ランの監視（ストリーミング受信・再接続・停止）と送信処理。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
// A reply is a background run on the server (studio/chat_runs.py). The page only watches
// it: if the connection drops (phone in background, reload, another page) the server keeps
// generating and saves the answer, and the page reconnects and replays the run.
let runId=null,stopRequested=false,stopFailed=null,stopKept=null,stopping=false,streamCtl=null,detached=false,watching=Promise.resolve();
// 表示中の回答と、次の回答へ引き渡している途中か（§132）。
let live=null,handing=false;
// ストリーミング中の暫定表示（思考・段階・回答・メタ情報）。確定後はサーバ描画 HTML へ置き換える。
function liveView(text,files=[]){
    const v={text,files,userMsg:text===null?null:msg('user',text+(files.length?'\n添付: '+files.map(x=>x.name).join(', '):'')),reply:document.createElement('div')};
    v.reply.className='liveReply';
    v.reset=()=>{
        v.stages=document.createElement('div');v.out=document.createElement('div');v.out.className='msg assistant';
        v.answer=document.createTextNode('');v.out.append(v.answer);
        v.meta=document.createElement('div');v.meta.className='meta';
        v.reply.replaceChildren(v.stages,v.out,v.meta);v.thoughtKey=null;v.thoughtBody=null;
    };
    if(v.userMsg&&typeof sentMessage==='function')sentMessage(v.userMsg,{text,attachments:files});
    v.reset();$('messages').append(v.reply);trimMessages();bottom();
    return v;
}
// 途中で終わった回答が、質問と一緒に会話へ入ったとき（§118）。
function keep(v,ids){
    v.kept=true;
    if(ids.replaced)dropReplaced(ids.replaced,v.userMsg);
    if(v.userMsg)v.userMsg.dataset.id=ids.user_id;
    v.reply.dataset.id=ids.assistant_id;
}
function fatal(message){const e=Error(message);e.fatal=true;return e}
// NDJSON ストリームの読み取り。正常終了と切断を区別して返し、切断時は再接続判断に回す。
// error／cancelled は fatal として投げ、再試行させない。
async function readRun(v,response){
    // Returns true when the run finished; false when the stream just ended (connection lost).
    if(!response.ok)throw fatal((await responseError(response)).message);
    const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer='';
    while(true){
        const {value='',done}=await reader.read();
        const lines=(buffer+value).split('\n');
        buffer=done?'':lines.pop();
        const scroll=$('scroll'),follow=scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<48;
        for(const line of lines){
            if(!line.trim())continue;
            const x=JSON.parse(line);
            switch(x.type){
            case 'run':runId=x.id;updateSendButton();break;
            case 'before':await showBefore(v,x);break;
            case 'thinking':{
                setProgress(x.model+' が検討中…');
                if(!x.text)break;
                const label=x.model+' · '+x.stage+'の思考内容'+(x.attempt>1?'（再試行 '+x.attempt+'）':'');
                if(v.thoughtKey!==label){
                    v.thoughtKey=label;
                    const panel=stageItem(v.stages,label,'');
                    v.thoughtBody=document.createTextNode('');
                    panel.lastElementChild.append(v.thoughtBody);
                }
                v.thoughtBody.appendData(x.text);
                break;
            }
            case 'token':
                v.answer.appendData(x.text);
                setProgress('回答を生成中…');
                break;
            case 'stage':
                stageItem(v.stages,x.model+'：'+x.text,x.detail);
                if(!x.detail&&!x.text.startsWith('推論予算'))setProgress(x.model+' · '+x.text);
                break;
            case 'tool':{
                // チャットエージェントのツール進捗（実行中／完了／失敗／確認待ち）。
                // 差分・テスト結果は detail に入るため、そのままチャットに流れる。
                // 開始行は完了後も残るため、記号と色で状態を区別し、失敗・
                // 確認待ちは進捗表示にも出して完了と誤認させない。
                const toolMarks={start:'▶ ',ok:'✓ ',error:'✕ ',confirmation_required:'⚠ ',instructions_required:'・ '};
                const toolItem=stageItem(v.stages,(toolMarks[x.phase]||'')+'ツール：'+x.text,x.detail);
                toolItem.classList.add('toolStage','tool-'+(x.phase||'ok'));
                setProgress(x.phase==='start'?x.text+'…':x.phase==='error'?'ツールが失敗しました。回答を生成中…':x.phase==='confirmation_required'?'承認が必要です。入力欄の上の承認カードで決めてください…':'回答を生成中…');
                if(x.approval_request_id)Approvals.refresh();
                // 投入したジョブ／開始したテストは完了通知の監視対象にする。
                if(x.job_id)watchChatJob(x.job_id,x.job_status);
                if(x.test_run_id)watchChatTest(x.test_run_id,x.test_status);
                if(x.execution_id)watchChatExecution(x.execution_id,x.execution_status);
                break;}
            case 'notes':
                // 変えたローカルルールと、使った別のチャット（§92）。
                if(typeof answerNotes!=='function')break;
                v.notes?.remove();v.notes=answerNotes(x);v.reply.append(v.notes);
                break;
            case 'plan':showPlan(x.plan);break;
            case 'metrics':
                v.meta.textContent=x.model+' / '+x.mode+' / '+(x.tps??'—')+' t/s';
                break;
            case 'warning':
                v.meta.append(document.createTextNode((v.meta.textContent?' / ':'')+x.text));
                break;
            case 'kept':keep(v,x);break;
            case 'error':throw fatal(x.text);
            case 'cancelled':throw fatal(x.text);
            // ほかの画面で言葉が足された。続きの回答は runChat の後で開く。
            case 'interrupted':v.interrupted=true;return true;
            case 'done':
                if(x.replaced)dropReplaced(x.replaced,v.userMsg);
                if(v.userMsg)v.userMsg.dataset.id=x.user_id;
                v.reply.dataset.id=x.assistant_id;
                return true;
            }
        }
        if(follow)bottom();
        if(done)return false;
    }
}
// 再接続待ち。online復帰で待ちを打ち切って即時再接続する。
function waitReconnect(ms){
    return new Promise(resolve=>{
        const timer=setTimeout(done,ms);
        function done(){clearTimeout(timer);removeEventListener('online',done);resolve()}
        addEventListener('online',done);
    });
}
// 再接続込みの生成監視。切断時は同じランへ再接続し（最大 30 回・間隔は漸増）、fatal と停止要求では即座に抜ける。
async function watchRun(v,open,chat){
    // open(signal) starts the first stream; later attempts reattach to the same run.
    for(let attempt=0;;attempt++){
        streamCtl=new AbortController();
        try{
            const response=attempt===0?await open(streamCtl.signal):await fetch(appPath('/api/chat/runs/'+runId+'/events'),{signal:streamCtl.signal});
            if(attempt>0)v.reset();  // the reattached stream replays the run from the start
            if(await readRun(v,response))return;
        }catch(err){
            if(detached)throw fatal('detached');
            if(err.fatal||stopRequested)throw err;
            if(!runId)try{runId=(await api('/api/chats/'+chat+'/run')).run?.id||null}catch{}
            // 足した言葉が届いていない。元の回答を、続きの回答と取り違えない。
            if(v.before&&(!runId||runId===v.from))throw Error('接続が切れたため、送れませんでした');
            if(!runId||attempt>=30)throw Error('接続が切れました。回答はサーバーで生成を続けている可能性があります。チャットを開き直すと続きを表示します。');
        }
        if(stopRequested)throw fatal('停止しました');
        const delay=Math.min(10000,1000*(attempt+1));
        setProgress(navigator.onLine===false?'オフラインのため待機中…接続が戻ると自動で再接続します（再接続 '+(attempt+1)+'/30回目）':'接続が切れたため再接続中…（'+(attempt+1)+'/30回目、約'+Math.round(delay/1000)+'秒後に再試行）');
        await waitReconnect(delay);
    }
}
// 送信 1 回分のライフサイクル管理。失敗時は入力文を入力欄へ戻し、未保存の可能性を明示する。
async function runChat(v,open,text,files=[]){
    let finishWatch;watching=new Promise(r=>finishWatch=r);
    busy=true;stopRequested=false;stopFailed=null;stopKept=null;stopping=false;runId=null;live=v;
    const chat=current;
    historyControls();
    updateSendButton();
    $('stop').disabled=false;$('stop').title='生成を停止';
    setProgress('AIが検討中…');
    let completed=false;
    try{
        await watchRun(v,open,chat);
        completed=true;
        setProgress('');
        await render(v.out,v.answer.data);
        try{await refresh()}catch(err){
            // 回答は保存済み。一覧更新の失敗を「未保存の可能性あり」と
            // 誤表示して入力文を戻すと、再送信で二重投稿になる（タスクBD）。
            if(!detached)v.meta.textContent='回答は保存済みです。チャット一覧を更新できませんでした: '+err.message+'。再送信は不要です。ページを再読み込みするか、検索欄を操作して一覧を更新してください。';
        }
    }catch(err){
        if(!detached){
            v.meta.textContent=stopRequested?(stopFailed?'停止要求を送れませんでした: '+stopFailed.message+'。表示の監視は止めましたが、サーバ側では生成が続いて回答が保存される可能性があります。チャットを開き直して確認してください。':'停止しました'):completed?'回答は保存済みです。表示の後処理に失敗しました: '+err.message+'。再送信は不要です。チャットを開き直して確認してください。':err.message+(v.kept?'':'（未保存の可能性あり）');
            // 会話に入らなかった質問だけを、入力欄へ戻す。止められなかったときは、
            // サーバーで続いているかもしれないので戻さない。
            if(stopRequested&&!stopFailed&&stopKept)keep(v,stopKept);
            if(text&&!completed&&!v.kept&&!stopFailed&&!$('input').value)$('input').value=text;
            if(text&&!completed&&!v.kept&&!stopFailed&&!attached.length){attached=files;drawChips()}
            saveDraft();
            if(v.kept){
                try{await render(v.out,v.answer.data);await refresh()}catch{}
            }
        }
    }finally{
        setProgress('');
        busy=false;runId=null;streamCtl=null;live=null;
        historyControls();
        updateSendButton();
        $('stop').disabled=true;$('stop').title='生成中のみ停止できます';
        finishWatch();
        // カード無しで始まった操作（まとめての許可）も、ここで監視に入れる。
        scanChatJobIds();
    }
    // 開く前に続きの回答が終わっていたら、履歴から出す。
    if(v.interrupted&&!detached&&current===chat)resumeRun(chat).then(shown=>{if(!shown&&current===chat&&!busy)return showHistory()}).catch(err=>{v.meta.textContent='続きの回答を表示できませんでした: '+err.message+'。チャットを開き直してください。'});
}
// 監視を止めるだけ。サーバ側の生成は継続し、回答は保存される。
async function detachRun(){
    // Stop watching only; the server keeps generating and saves the reply.
    if(!busy)return;
    detached=true;streamCtl?.abort();
    await watching;
    detached=false;
}
// --- 回答の途中で足した言葉（§132） ---
// 前の回答の残り方を受け取り、画面をそろえる。続きの回答の最初に1回届く。
async function showBefore(v,x){
    const b=v.before;v.before=null;
    updateSendButton();
    // 前の質問が会話に残らなかった。runChat の後で、両方の文を入力欄へ戻す。
    if(!x.assistant_id){v.lost=b||{text:'',files:[]};return}
    if(b){
        keep(b,x);b.meta.textContent='';
        try{await render(b.out,x.text)}catch{b.out.textContent=x.text}
        if(b.edit)finishEdit(b.edit,b,b.text);
        return;
    }
    if([...$('messages').children].some(el=>el.dataset.id===String(x.assistant_id)))return;
    if(x.replaced)dropReplaced(x.replaced,v.userMsg);
    // 残し終える前に開いた画面では、前の質問と回答がまだ出ていない。
    const asked=msg('user',x.question),reply=msg('assistant','');
    asked.dataset.id=x.user_id;reply.dataset.id=x.assistant_id;
    $('messages').insertBefore(asked,v.userMsg);$('messages').insertBefore(reply,v.userMsg);
    sentMessage(asked,{text:x.question,attachments:[]});
    try{await render(reply,x.text)}catch{reply.textContent=x.text}
}
// 足した言葉が会話に入らなかった。入力欄へ戻し、元の回答の表示を続ける。
async function giveBack(v,chat){
    const reason=v.meta.textContent,lost=v.lost||{text:'',files:[]},typed=$('input').value;
    $('input').value=[lost.text,v.text,typed===v.text?'':typed].filter(Boolean).join('\n\n');
    attached=[...lost.files,...v.files].slice(0,8);drawChips();saveDraft();updateSendButton();
    $('uploadStatus').textContent=reason;
    await showHistory();
    await resumeRun(chat);
}
// 送信処理。cloud モードは外部送信前に必ず確認ダイアログを出し、allow_cloud はその確認とセットで送る。
$('form').onsubmit=async e=>{
    e.preventDefault();
    if(sendBlocked()||uploading||importingChat||loadingHistory||deletingProject)return;
    const text=$('input').value.trim();
    if(!text)return;
    const mode=$('mode').value,effort=$('effort').value||null,cloud=mode==='cloud';
    let developmentConnection;
    try{
        developmentConnection=selectedDevelopmentConnection();
        if(cloud&&developmentConnection.method!=='none')throw Error('クラウドモードでは開発接続できません。チャットのみを選んでください。');
        $('connectionNotice').textContent='';
    }catch(err){$('connectionNotice').textContent='送信できませんでした: '+err.message+'。接続先を確認してください。';return}
    if(cloud&&!confirm('入力した文章'+(attached.length?'と添付ファイル（'+attached.map(x=>x.name).join(', ')+'）':'')+'をOpenAIへ送信します。機密情報がないことを確認してください。続行しますか？'))return;
    // 回答の途中なら、表示中の回答から離れ、続きの回答へ引き渡す。
    const before=busy?live:null,from=runId;
    if(before){
        before.handed=true;handing=true;
        try{await detachRun()}finally{handing=false}
    }
    $('uploadStatus').textContent='';
    // チャット作成・履歴読み直しの間も busy にして二重送信を防ぐ
    // （busy は通常 runChat で立つため、この準備区間が穴だった）。
    busy=true;updateSendButton();
    try{
        if(!current){
            const created=await api('/api/chats',{method:'POST',body:JSON.stringify({project_id:projectId||null})});
            // 壊れた応答で current=undefined のまま送信へ進んだり、
            // 再送信で空チャットが増えたりしないよう止める（BU）。
            if(!created||typeof created!=='object'||created.id==null||created.id==='')
                throw Error('新規チャットの応答を読み取れませんでした。チャットだけ作成されている可能性があるため、再送信する前に一覧で確認してください');
            current=created.id;
            connectionByChat.set(current,developmentConnection);
            connectionByChat.delete('new:'+projectId);
        }
        if(newer!==null&&!before)await showHistory();
    }catch(err){busy=false;updateSendButton();alert('送信できませんでした: '+err.message+'。');return}
    const sent=attached,sentIds=sent.map(x=>x.id),chat=current;
    // 編集した質問を送るときは、編集の前に打っていた文を下書きへ戻しておく。
    const edit=typeof editing!=='undefined'?editing:null;
    if(edit){editing=null;edit.sent=sent;showEditBar()}
    attached=[];drawChips();
    $('input').value='';drafts.delete(chat);if(edit?.draft)drafts.set(chat,edit.draft);drafts.delete('new:'+projectId);updateSendButton();
    if(edit)dropReplaced(edit.id);
    const v=liveView(text,sent);
    v.cloud=cloud;v.before=before;v.from=from;v.edit=edit;
    await runChat(v,signal=>fetch(appPath('/api/chat'),{method:'POST',headers:auth(),signal,
        body:JSON.stringify({chat_id:chat,text,mode,reasoning_effort:effort,localai:{allow_cloud:cloud},attachment_ids:sentIds,development_connection:developmentConnection,...(edit?{edit_message_id:edit.id}:{}),...(before?{interrupt_run_id:from}:{})})}),text,sent);
    if(v.handed||current!==chat)return;
    if(edit)await finishEdit(edit,v,text);
    else if(v.before&&v.userMsg.dataset.id)await showHistory();
    else if((v.before||v.lost)&&!stopFailed)await giveBack(v,chat);
};
async function resumeRun(id){
    // Show a reply that is still being generated (after a reload, from another device, ...).
    // 出せたら true。終わっていれば false。
    if(busy)return true;
    const r=await api('/api/chats/'+id+'/run');
    if(!r.run||current!==id||busy)return !!r.run;
    runId=r.run.id;
    const v=liveView(r.run.text);
    v.cloud=r.run.mode==='cloud';
    await runChat(v,signal=>fetch(appPath('/api/chat/runs/'+r.run.id+'/events'),{signal}),null);
    return true;
}
// 停止はサーバ側ランをキャンセルする（表示だけ止めない）。
// 停止要求が失敗したら「停止しました」と誤表示せず、サーバ側で
// 生成が続いて回答が保存される可能性を明示する（監視側は打ち切る）。
// 要求中の連打でキャンセルを二重送信しない。
async function stopChat(){
    if(!busy||stopping)return;
    stopping=true;stopRequested=true;$('stop').disabled=true;$('stop').title='停止を要求中です';
    setProgress('停止を要求中…');
    try{
        let id=runId;
        if(!id&&current)id=(await api('/api/chats/'+current+'/run')).run?.id;
        // ランIDを確認できないまま監視だけ止めると、サーバ側で生成が
        // 続いていても「停止しました」と誤表示する。停止要求を送れて
        // いないものとして扱い、開き直して確認する案内へ回す（タスクBE）。
        if(!id)throw Error('生成ランのIDを確認できませんでした');
        stopKept=(await api('/api/chat/runs/'+id,{method:'DELETE'}))?.kept||null;
    }catch(e){stopFailed=e}
    streamCtl?.abort();
}
// A phone that comes back from the background often holds a dead connection: reconnect now.
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&busy&&runId&&!stopRequested)streamCtl?.abort()});

// チャットエージェント段階2: ジョブ／テスト完了のチャット内通知。
// 画面を開いている間だけ5秒間隔で状態をポーリングし、状態が変わったら
// チャットへ通知行を追記する（保存はしない。確定状態はジョブ側が正）。
// 履歴のツール実行記録からも監視対象を拾うため、再読み込み後も
// 実行中ジョブの完了に気付ける。初回取得で既に終端だったものは
// 記録上の状態と違う場合だけ通知し、既存状態を新規遷移と誤認しない。
const watchedChatJobs=new Map(),watchedChatTests=new Map(),watchedChatExecutions=new Map();
let chatJobPollTimer=null,chatJobPolling=false,chatJobPollFailures=0,chatJobPollFailureNotified=false;
const chatJobLabels={needs_review:'承認待ちになりました',failed:'失敗しました',cancelled:'中止されました',interrupted:'中断しました',running:'実行中です'};
// テスト・実行系・検証の状態も生の英語値だけで出さず日本語化する（未知値は生値を残す）。
const chatRunLabels={completed:'完了しました',succeeded:'成功しました',passed:'合格しました',pass:'合格',failed:'失敗しました',fail:'不合格',cancelled:'中止されました',timeout:'時間上限を超えました',error:'エラーになりました',skipped:'未実行です',not_run:'未実行です',partial:'一部だけ確認しました',time_limit:'時間の上限で止まりました',refused:'実行できませんでした',interrupted:'Studioが止まったため中断しました',unknown:'結果は不明です'};
function chatRunLabel(status){return chatRunLabels[status]||status}
// 完了通知は通常の発言と違い、スクリーンリーダーにも届くよう live region にする。
// id を付けた通知は1件につき1回だけ出す。記録の文は「状態: running」の
// まま画面に残るため、印が無いと、次の走査で拾い直して5秒ごとに通知が増える。
const chatNoticeUnavailable=new Set();
function chatNoticeTold(id){return chatNoticeUnavailable.has(id)||!!$('messages')?.querySelector?.('[data-notice="'+id+'"]')}
function notifyChat(text,id){const el=msg('assistant',text);if(id)el.dataset.notice=id;el.classList.add('jobNotice');el.setAttribute('role','status');el.setAttribute('aria-live','polite');return el}
function watchChatJob(id,status){
    if(!id||watchedChatJobs.has(id))return;
    watchedChatJobs.set(id,status||null);startChatJobPolling();
}
function watchChatTest(id,status){
    if(!id||watchedChatTests.has(id))return;
    watchedChatTests.set(id,status||null);startChatJobPolling();
}
function watchChatExecution(id,status){
    if(!id||watchedChatExecutions.has(id))return;
    watchedChatExecutions.set(id,status||null);startChatJobPolling();
}
function scanChatJobIds(){
    const text=$('messages')?.textContent||'';
    for(const m of text.matchAll(/ジョブID: ([0-9a-f]{32})、状態: ([a-z_]+)/g)){
        if((m[2]==='queued'||m[2]==='running')&&!chatNoticeTold(m[1]))watchChatJob(m[1],m[2]);
    }
    for(const m of text.matchAll(/テスト実行ID: ([0-9a-f]{32})、状態: ([a-z_]+)/g)){
        if(m[2]==='running'&&!chatNoticeTold(m[1]))watchChatTest(m[1],m[2]);
    }
    for(const m of text.matchAll(/(?<!テスト)実行ID: ([0-9a-f]{32})、状態: ([a-z_]+)/g)){
        if(m[2]==='running'&&!chatNoticeTold(m[1]))watchChatExecution(m[1],m[2]);
    }
}
function startChatJobPolling(){
    if(chatJobPollTimer)return;
    chatJobPollTimer=setInterval(pollChatJobs,5000);
    pollChatJobs();
}
async function pollChatJobs(){
    // 前回の取得が終わるまで重ねない。5秒間隔より応答が遅いと
    // 同じ完了通知が二重に並び、監視対象の削除も競合する（タスクZ）。
    if(chatJobPolling)return;
    chatJobPolling=true;
    try{
    scanChatJobIds();
    if(!watchedChatJobs.size&&!watchedChatTests.size&&!watchedChatExecutions.size){
        clearInterval(chatJobPollTimer);chatJobPollTimer=null;chatJobPollFailures=0;chatJobPollFailureNotified=false;return;
    }
    if(document.visibilityState!=='visible')return;
    let data;
    try{
        const ids=[...watchedChatJobs.keys()].join(',');
        const testIds=[...watchedChatTests.keys()].join(',');
        const execIds=[...watchedChatExecutions.keys()].join(',');
        data=await api('/api/v1/dev/chat-agent/jobs?ids='+encodeURIComponent(ids)+'&test_ids='+encodeURIComponent(testIds)+'&exec_ids='+encodeURIComponent(execIds));
        // 応答が壊れていると null 参照の例外が無言で繰り返されたり、
        // 配列が無い応答を成功扱いして復旧通知を出し、監視対象が
        // 残り続けた。通信失敗と同じ扱いで検証する（タスクBY）。
        if(!data||typeof data!=='object'||Array.isArray(data)
            ||(watchedChatJobs.size&&!Array.isArray(data.jobs))
            ||(watchedChatTests.size&&!Array.isArray(data.test_runs))
            ||(watchedChatExecutions.size&&!Array.isArray(data.executions))
            ||(data.jobs||[]).some(j=>!j||typeof j!=='object'||typeof j.id!=='string'||typeof j.status!=='string')
            ||(data.test_runs||[]).some(r=>!r||typeof r!=='object'||typeof r.test_run_id!=='string'||typeof r.status!=='string')
            ||(data.executions||[]).some(r=>!r||typeof r!=='object'||typeof r.execution_id!=='string'||typeof r.status!=='string'))
            throw Error('完了通知の応答を読み取れませんでした');
    }catch(e){
        // 通信失敗は次回ポーリングで再試行するが、無言で失敗し続けると
        // 完了通知が来ない理由が分からない。3回連続（約15秒）で一度だけ
        // 知らせ、復旧したらそのことも知らせる（タスクBD）。
        chatJobPollFailures++;
        if(chatJobPollFailures>=3&&!chatJobPollFailureNotified){
            chatJobPollFailureNotified=true;
            notifyChat('【通知の監視】ジョブ・テスト・実行系の完了通知を取得できていません（'+((e&&e.message)||e)+'）。監視は自動で再試行します。ログイン期限切れの場合は再ログインしてください。');
        }
        return;
    }
    if(chatJobPollFailureNotified)notifyChat('【通知の監視】完了通知の取得が復旧しました。');
    chatJobPollFailures=0;chatJobPollFailureNotified=false;
    for(const job of data.jobs||[]){
        const before=watchedChatJobs.get(job.id);
        if(before===undefined)continue;
        const promoted=job.promotion?.status==='promoted';
        if(job.status==='queued'||job.status==='running'){
            watchedChatJobs.set(job.id,job.status);continue;
        }
        watchedChatJobs.delete(job.id);
        if(before===job.status&&!promoted)continue;
        const verification=job.verification?`検証: ${chatRunLabel(job.verification.status)}（回帰: ${job.verification.regressions?.status?chatRunLabel(job.verification.regressions.status):'—'}）`:'';
        const changed=job.changed_files?.length?'変更: '+job.changed_files.join(', '):'';
        notifyChat('【ジョブ通知】ジョブ '+job.id.slice(0,8)+' が'+(promoted?'正式反映済みです':(chatJobLabels[job.status]||job.status))+'。'+[changed,verification,job.error?'エラー: '+job.error:''].filter(Boolean).join(' ')+' 差分・詳細は「差分を見せて」と聞くか開発画面で確認できます。',job.id);
    }
    // 権限外・未知で返らなかった監視対象は溜め込まず、拾い直しもしない。
    if(data.jobs)for(const id of [...watchedChatJobs.keys()]){
        if(!data.jobs.some(j=>j.id===id)){watchedChatJobs.delete(id);chatNoticeUnavailable.add(id)}
    }
    for(const run of data.test_runs||[]){
        const before=watchedChatTests.get(run.test_run_id);
        if(before===undefined)continue;
        if(run.status==='running'){watchedChatTests.set(run.test_run_id,run.status);continue}
        watchedChatTests.delete(run.test_run_id);
        if(before===run.status)continue;
        const result=run.result||{};
        notifyChat('【テスト通知】テスト実行 '+run.test_run_id.slice(0,8)+'（ジョブ '+String(run.id||'').slice(0,8)+'）: '+chatRunLabel(run.status)+(result.test_count!=null?'（'+result.test_count+'件）':'')+(result.detail?' '+result.detail:''),run.test_run_id);
    }
    if(data.test_runs)for(const id of [...watchedChatTests.keys()]){
        if(!data.test_runs.some(r=>r.test_run_id===id)){watchedChatTests.delete(id);chatNoticeUnavailable.add(id)}
    }
    for(const run of data.executions||[]){
        const before=watchedChatExecutions.get(run.execution_id);
        if(before===undefined)continue;
        if(run.status==='running'){watchedChatExecutions.set(run.execution_id,run.status);continue}
        watchedChatExecutions.delete(run.execution_id);
        if(before===run.status)continue;
        const detail=run.error||run.result?.error_message||run.result?.error||'';
        notifyChat('【実行通知】'+(run.label||run.kind||'実行系')+'（実行ID '+run.execution_id.slice(0,8)+'）: '+chatRunLabel(run.status)+(detail?' '+detail:'')+(run.audit_error?' 監査記録エラー: '+run.audit_error:''),run.execution_id);
    }
    if(data.executions)for(const id of [...watchedChatExecutions.keys()]){
        if(!data.executions.some(r=>r.execution_id===id)){watchedChatExecutions.delete(id);chatNoticeUnavailable.add(id)}
    }
    }finally{chatJobPolling=false}
}
