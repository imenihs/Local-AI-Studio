// 承認待ちカード（§72）。チャット画面と開発画面で共用する。
// 会話の文面では実行されず、ここのボタンでログイン中の本人が決めたときだけ
// サーバが同じ内容を1回実行する。表示する値はすべて textContent で入れる。
const Approvals=(()=>{
    const TOOL_LABELS={git_push:'リモートへ送信（git push）',git_commit:'コミット（git commit）',git_fetch:'リモートから取得（git fetch）',git_pull:'リモートの変更を取り込み（git pull）',
        approve_candidate_job:'候補を正式反映',reject_candidate_job:'候補を却下',submit_development_job:'開発ジョブを投入',submit_candidate_patch:'候補パッチを投入',
        retry_development_job:'ジョブを再試行',run_candidate_tests:'候補のテストを実行',ssh_operation:'SSH対象での操作',
        submit_development_workflow:'開発計画を登録・実行',resume_development_workflow:'開発計画を再開',cancel_development_workflow:'開発計画を中止',cancel_development_job:'ジョブを中止',cancel_delegation_session:'AIへの委任を取り消し',run_isolated_command:'隔離した環境で調査コマンドを実行',cancel_isolated_command:'調査コマンドを取り消し',start_work:'作業を作る',cancel_work:'作業をすべて止める',reopen_work:'止めた作業を再開できるようにする',set_work_budget:'作業の時間の上限を変える',
        rollback_candidate_job:'正式反映を元に戻す',git_revert:'コミットの打ち消し（git revert）',agent_submit_operation:'接続先のPCでの操作',agent_cancel_job:'接続先のPCの操作を中止',
        github_create_work_branch:'GitHubに作業ブランチを作成',github_create_pull_request:'GitHubにプルリクエストを作成',github_merge_pull_request:'GitHubのプルリクエストをマージ',github_delete_work_branch:'GitHubの作業ブランチを削除'};
    const FIELD_LABELS={workspace:'プロジェクト',target:'SSH対象',operation:'操作',impact:'影響',goal:'目的',files:'対象ファイル',new_files:'新規ファイル',deleted_files:'消すファイル',instruction_decisions:'指示書の判断',paths:'対象ファイル',
        patch_files:'変更するファイル',message:'メッセージ',id:'ジョブID',job_id:'ジョブID',parent_job_id:'継承元ジョブ',test_profile:'テスト',scope:'範囲',reason:'理由',
        changed_files:'変更ファイル',diff_summary_text:'差分の規模',verification_status:'検証',regressions_status:'回帰試験',later_tests:'候補ができた後のテスト',base_sha:'基準コミット',params:'指定',
        file_paths:'書き込むファイル',args:'引数',branch:'ブランチ',head:'現在のコミット',upstream:'送り先ブランチ',remote_url:'送り先',repository:'リポジトリ',
        title:'題名',paths:'コミットするファイル',commit:'コミット',source:'GitHubの登録名',sha:'コミット',pr_number:'プルリクエスト番号',agent_id:'接続先'};
    const OPEN=['pending','approved','running'];
    // まとめて許可できる期限（§93）。最初は必ず「今回だけ」で、前の選択は覚えない。
    const RANGES=[['','今回だけ'],['hour','1時間まとめて'],['today','今日のうちはまとめて']];
    let host=null,options={},timer=null,ticket=0,failed=false,historyBox=null,historySeen='',rangeBox=null,rangeTicket=0,rangeOff=false;
    const rangeRows=new Map();
    const cards=new Map();
    const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n};
    // 決定はログインのセッションで送る。接続キーを付けると共有キー扱いになり、
    // 本人の操作と確認できないため、付けずに送る。未ログイン時の表示だけは
    // 接続キーで読み直す（決定はできない）。
    async function call(path,opts={},withKey=false,base='approval-requests'){
        let response;
        try{response=await fetch(appPath('/api/v1/dev/'+base+path),{...opts,cache:'no-store',credentials:'same-origin',headers:{'Content-Type':'application/json',...(withKey?options.keyHeaders():{})}})}
        catch(err){throw Error(navigator.onLine===false?'オフラインです。接続が戻ったらもう一度お試しください。':'サーバーに接続できませんでした。')}
        let body=null;try{body=await response.json()}catch{}
        if(response.status===401&&!opts.method&&!withKey&&Object.keys(options.keyHeaders()).length)return call(path,opts,true,base);
        if(!response.ok){
            const e=Error(response.status===401?'承認にはログインが必要です。ユーザー名とパスワードでログインしてから、もう一度押してください。':typeof body?.detail==='string'?body.detail:'承認の要求に失敗しました（HTTP '+response.status+'）');
            e.status=response.status;throw e;
        }
        if(!body||typeof body!=='object')throw Error('承認の応答を読み取れませんでした');
        return body;
    }
    function fieldText(value){
        if(Array.isArray(value))return value.map(v=>typeof v==='object'?JSON.stringify(v):String(v)).join('、');
        if(value&&typeof value==='object')return Object.entries(value).map(([k,v])=>(FIELD_LABELS[k]||k)+'='+(typeof v==='object'?JSON.stringify(v):v)).join('、');
        return String(value);
    }
    function rows(record){
        const shown={...record.target_state,...record.summary};
        return Object.entries(shown).filter(([k,v])=>FIELD_LABELS[k]&&v!=null&&v!==''&&!(Array.isArray(v)&&!v.length)&&!(typeof v==='object'&&!Array.isArray(v)&&!Object.keys(v).length)&&!(k==='files'&&!Array.isArray(v)));
    }
    const targetText=target=>Object.entries(target||{}).filter(([k])=>FIELD_LABELS[k]).map(([k,v])=>FIELD_LABELS[k]+'：'+fieldText(v)).join('、');
    const sourceText=(entry,shared)=>entry==='chat'?'このチャットからの依頼':shared?'共有キーでつないだAIからの依頼':'同じ接続からの依頼';
    // 選ぶ前に、何が見えなくなり、どこまで効くかを示す。
    function rangeChoice(record,title){
        const box=el('fieldset',null,'approvalRange'),radios=[];
        box.append(el('legend','許可する範囲'));
        for(const [value,label] of RANGES){
            const row=el('label'),radio=el('input');radio.type='radio';radio.name='range-'+record.id;radio.value=value;radio.checked=!value;
            radios.push(radio);row.append(radio,document.createTextNode(label));box.append(row);
        }
        box.append(el('p','「まとめて」の間は、中身を見ずに実行されます。効くのは、'+sourceText(record.entry,record.range.shared)+'で、「'+title+'」（'+targetText(record.range.target)+'）だけです。'));
        return {box,value:()=>radios.find(r=>r.checked).value};
    }
    function build(record){
        const card=el('section',null,'approvalCard');card.setAttribute('role','group');
        const title=TOOL_LABELS[record.tool]||record.tool;
        card.setAttribute('aria-label','承認待ち: '+title);
        const head=el('div',null,'approvalHead'),state=el('span',null,'approvalState');state.setAttribute('role','status');
        head.append(el('strong',title),state);
        const list=el('dl');
        for(const [k,v] of rows(record)){list.append(el('dt',FIELD_LABELS[k]),el('dd',fieldText(v)))}
        if(record.entry!=='chat')list.append(el('dt','依頼元'),el('dd',record.entry==='mcp'?'外部のAI（MCP）':'画面のボタン・API'));
        const details=el('details'),body=el('pre','読み込み中…');body.tabIndex=0;body.setAttribute('aria-label',title+'の実行内容（スクロール可能）');
        details.append(el('summary','実行内容の全文'),body);
        const note=el('p',null,'approvalNote');note.setAttribute('role','status');
        const actions=el('div',null,'approvalActions'),approve=el('button','承認して実行','approvalApprove'),deny=el('button','拒否'),close=el('button','閉じる');
        for(const b of [approve,deny,close])b.type='button';
        approve.setAttribute('aria-label',title+'を承認して実行');deny.setAttribute('aria-label',title+'を拒否');close.setAttribute('aria-label',title+'の表示を閉じる');
        actions.append(approve,deny,close);
        const outcome=el('details'),outcomeBody=el('pre');outcomeBody.tabIndex=0;outcomeBody.setAttribute('aria-label',title+'の実行結果（スクロール可能）');
        outcome.append(el('summary','実行結果'),outcomeBody);outcome.hidden=true;
        const range=record.range?rangeChoice(record,title):null;
        card.append(head,list,details,...(range?[range.box]:[]),note,actions,outcome);
        const item={record,card,range,state,body,note,approve,deny,close,outcome,outcomeBody,loaded:false,sending:false,until:0,reported:false};
        if(range)range.box.onchange=()=>paint(item,item.record);
        approve.onclick=()=>decide(item,'approve');deny.onclick=()=>decide(item,'deny');
        close.onclick=()=>{card.remove();item.closed=true;sync()};
        host.append(card);
        return item;
    }
    function paint(item,record){
        item.record=record;
        const pending=record.status==='pending',open=OPEN.includes(record.status);
        if(pending)item.until=Date.now()+(record.expires_in_seconds||0)*1000;
        tick(item);
        // 内容を表示し終えるまでは押せない。見ていないものを承認させない。
        item.approve.hidden=item.deny.hidden=!pending;
        item.approve.disabled=item.deny.disabled=item.sending||!item.loaded||!record.can_decide;
        item.close.hidden=open;
        if(item.range){item.range.box.hidden=!pending;item.range.box.disabled=item.approve.disabled}
        if(!item.sending){
            if(pending&&!record.can_decide)item.note.textContent='この承認は、'+(record.entry==='mcp'||record.can_decide===undefined?'管理者としてログインした人':'依頼した本人（共有キーの依頼は管理者）')+'だけが決められます。ログインしてから開き直してください。';
            else if(pending)item.note.textContent=item.note.dataset.error||(item.range?.value()?'会話の返事では実行されません。ボタンを押すと実行し、選んだ間は同じ操作を続けて実行します。':'会話の返事では実行されません。ボタンを押すと、この内容を1回だけ実行します。');
            else item.note.textContent=item.rangeError||record.reason||'';
        }
        if(record.result!=null){item.outcome.hidden=false;item.outcomeBody.textContent=JSON.stringify(record.result,null,2)}
        item.card.classList.toggle('approvalFailed',['failed','unknown'].includes(record.status));
        if(!open&&!item.reported){item.reported=true;if(record.status==='executed'&&item.watched)options.onExecuted?.(record)}
        if(open)item.watched=true;
    }
    function tick(item){
        const record=item.record;
        if(record.status!=='pending'){item.state.textContent=record.status_label;return}
        const left=Math.max(0,Math.ceil((item.until-Date.now())/1000));
        item.state.textContent='承認待ち（あと'+Math.floor(left/60)+'分'+String(left%60).padStart(2,'0')+'秒）';
    }
    async function loadContent(item){
        try{
            const record=await call('/'+item.record.id);
            if(record.digest!==item.record.digest)throw Error('表示中の内容と一致しません');
            item.body.textContent=record.content||'（内容は残っていません）';
            item.loaded=record.content!=null;paint(item,record);
        }catch(err){item.body.textContent='内容を取得できませんでした: '+err.message}
    }
    async function decide(item,decision){
        if(item.sending)return;
        item.sending=true;delete item.note.dataset.error;item.approve.disabled=item.deny.disabled=true;item.note.textContent='送信中…';
        try{
            const record=await call('/'+item.record.id+'/decision',{method:'POST',body:JSON.stringify({decision,digest:item.record.digest,...(decision==='approve'&&item.range?.value()?{range:item.range.value()}:{})})});
            item.sending=false;item.rangeError=record.range_error;paint(item,record);
        }catch(err){
            // 通信が切れた場合は決定が届いた可能性がある。状態を読み直して示す。
            item.sending=false;item.note.dataset.error='決定できませんでした: '+err.message;
            item.note.textContent=item.note.dataset.error;item.approve.disabled=item.deny.disabled=false;
        }
        refresh();
    }
    function sync(){if(host)host.hidden=![...cards.values()].some(item=>!item.closed);options.onChange?.([...cards.values()].filter(i=>i.record.status==='pending').length)}
    // --- まとめて許可している操作の一覧（§93） ---
    const rangeCall=(path,opts)=>call(path,opts,false,'approval-ranges');
    function rangeLeft(row){
        const r=row.range,left=Math.max(0,Math.ceil((row.until-Date.now())/60000));
        row.state.textContent=(r.active?left>=60?'あと'+Math.floor(left/60)+'時間'+left%60+'分':'あと'+left+'分':r.reason)+'・'+r.uses+'回使用';
    }
    function rangeRow(range){
        const title=TOOL_LABELS[range.tool]||range.tool,node=el('section',null,'approvalRangeRow'),head=el('div',null,'approvalHead'),state=el('span',null,'approvalState'),
            note=el('p',null,'approvalNote'),actions=el('div',null,'approvalActions'),used=el('details'),list=el('div');
        note.setAttribute('role','status');head.append(el('strong',title),state);
        const row={range,node,state,actions,until:0};
        const button=(text,label,run)=>{
            const b=el('button',text);b.type='button';b.setAttribute('aria-label','「'+title+'」の許可'+label);
            b.onclick=async()=>{
                for(const x of actions.children)x.disabled=true;note.textContent='';
                try{paintRange(row,await run())}catch(err){note.textContent='「'+text+'」ができませんでした: '+err.message}
                for(const x of actions.children)x.disabled=false;
            };
            actions.append(b);
        };
        const change=span=>()=>rangeCall('/'+range.id,{method:'POST',body:JSON.stringify({range:span})});
        button('今から1時間にする','を、今から1時間にする',change('hour'));button('今日の終わりまでにする','を、今日の終わりまでにする',change('today'));
        button('やめる','をやめる',()=>rangeCall('/'+range.id,{method:'DELETE'}));
        used.append(el('summary','実行した操作を見る'),list);
        used.ontoggle=async()=>{
            if(!used.open)return;
            list.replaceChildren(el('p','読み込み中…'));
            try{
                const data=await rangeCall('/'+range.id);
                list.replaceChildren(...(data.requests.length?data.requests.map(r=>{
                    const one=el('details'),body=el('pre',[...rows(r).map(([k,v])=>FIELD_LABELS[k]+': '+fieldText(v)),r.reason?'理由: '+r.reason:'',r.result!=null?'結果:\n'+JSON.stringify(r.result,null,2):''].filter(Boolean).join('\n'));
                    body.tabIndex=0;body.setAttribute('aria-label',title+'の内容（スクロール可能）');
                    one.append(el('summary',new Date(r.created*1000).toLocaleTimeString('ja-JP')+' '+r.status_label),body);return one;
                }):[el('p','まだありません。')]));
            }catch(err){list.replaceChildren(el('p','読み込めませんでした: '+err.message))}
        };
        node.append(head,el('p',targetText(range.target)+'（'+sourceText(range.entry,range.shared)+'）'),note,actions,used);
        return row;
    }
    function paintRange(row,range){row.range=range;row.until=Date.now()+range.remaining_seconds*1000;row.actions.hidden=!range.can_change;rangeLeft(row)}
    function clearRanges(){rangeTicket++;rangeRows.clear();if(rangeBox){rangeBox.hidden=true;rangeBox.querySelectorAll('.approvalRangeRow').forEach(x=>x.remove())}}
    async function refreshRanges(chat){
        if(!rangeBox||rangeOff)return;
        const mine=++rangeTicket;let data;
        try{data=await rangeCall(chat?'?chat_id='+encodeURIComponent(chat):'');if(!Array.isArray(data.ranges))throw Error('一覧を読み取れませんでした')}
        catch(err){
            // この機能の無い版のサーバーには、聞き続けない。
            if(err.status===404)rangeOff=true;
            else if(mine===rangeTicket&&rangeRows.size&&![401,403].includes(err.status))rangeBox.firstChild.textContent='まとめて許可している操作（最新の状態を取得できません）';
            return;
        }
        if(mine!==rangeTicket)return;
        const seen=new Set(data.ranges.map(r=>r.id));
        for(const [id,row] of rangeRows)if(!seen.has(id)){row.node.remove();rangeRows.delete(id)}
        for(const range of data.ranges){
            let row=rangeRows.get(range.id);
            if(!row){row=rangeRow(range);rangeRows.set(range.id,row);rangeBox.append(row.node)}
            paintRange(row,range);
        }
        const active=data.ranges.filter(r=>r.active).length;
        rangeBox.firstChild.textContent=active?'まとめて許可している操作：'+active+'件':'終わった「まとめて」の許可';
        rangeBox.hidden=!data.ranges.length;
    }
    // 終わった承認の記録（§103）。何を決めて、どう終わったかを後から見る。
    // 同じ内容なら作り直さない。作り直すと、開いた欄が閉じる。
    function paintHistory(requests){
        if(!historyBox)return;
        const ended=requests.filter(r=>!OPEN.includes(r.status)),seen=ended.map(r=>r.id+r.status).join();
        historyBox.hidden=!ended.length;
        if(seen===historySeen)return;
        historySeen=seen;
        const opened=new Set([...historyBox.querySelectorAll('details[open]')].map(x=>x.dataset.id));
        historyBox.replaceChildren(historyBox.firstChild,...ended.map(r=>{
            const one=el('details'),title=TOOL_LABELS[r.tool]||r.tool;one.dataset.id=r.id;one.open=opened.has(r.id);
            const when=[['頼まれた',r.created],['決めた',r.decided_at],['終わった',r.finished]].filter(x=>Number.isFinite(x[1])).map(([k,v])=>k+': '+new Date(v*1000).toLocaleString('ja-JP'));
            const body=el('pre',[...when,...rows(r).map(([k,v])=>FIELD_LABELS[k]+': '+fieldText(v)),'依頼元: '+(r.entry==='chat'?'チャット':r.entry==='mcp'?'外部のAI（MCP）':'画面のボタン・API'),r.range_id?'まとめての許可で実行':'',r.reason?'理由: '+r.reason:'',r.result!=null?'結果:\n'+JSON.stringify(r.result,null,2):''].filter(Boolean).join('\n'));
            body.tabIndex=0;body.setAttribute('aria-label',title+'の記録（スクロール可能）');
            one.append(el('summary',(Number.isFinite(r.created)?new Date(r.created*1000).toLocaleString('ja-JP')+' ':'')+title+' / '+r.status_label),body);
            return one;
        }));
    }
    async function refresh(){
        if(!host)return;
        const mine=++ticket,chat=options.chatId?options.chatId():undefined;
        if(options.chatId&&!chat){reset();return}
        refreshRanges(chat);
        let data;
        try{
            data=await call('?limit=50'+(chat?'&chat_id='+encodeURIComponent(chat):''));
            if(!Array.isArray(data.requests))throw Error('承認待ちの応答を読み取れませんでした');
        }catch(err){
            // 開発権限の無い利用者には承認対象が無いので、何も出さない。
            if(mine!==ticket||err.status===401||err.status===403)return;
            if(!failed&&[...cards.values()].some(i=>OPEN.includes(i.record.status))){failed=true;for(const i of cards.values())if(OPEN.includes(i.record.status))i.note.textContent='最新の状態を取得できません: '+err.message}
            return;
        }
        if(mine!==ticket)return;
        failed=false;paintHistory(data.requests);
        for(const record of data.requests.slice().reverse()){
            let item=cards.get(record.id);
            // 開いた時点で終わっている要求は、過去の記録なので出さない。
            if(!item){if(!OPEN.includes(record.status))continue;item=build(record);cards.set(record.id,item);loadContent(item)}
            if(!item.sending)paint(item,record);
        }
        sync();
    }
    function reset(){ticket++;cards.clear();clearRanges();if(historyBox){historySeen='';historyBox.hidden=true;historyBox.replaceChildren(historyBox.firstChild)}if(host){host.replaceChildren();sync()}}
    function mount(target,opts){
        host=target;options={keyHeaders:()=>({}),...opts};
        // 一覧は承認待ちの隣に置く。承認待ちが無いときも見えるよう、中には入れない。
        rangeBox=el('details',null,'approvalRanges');rangeBox.append(el('summary'));rangeBox.hidden=true;rangeBox.open=!!options.always;
        (options.rangesAfter||host).after(rangeBox);
        if(options.history){historyBox=el('details',null,'approvalRanges approvalHistory');historyBox.append(el('summary','終わった承認の記録（新しい50件まで）'));historyBox.hidden=true;rangeBox.after(historyBox)}
        timer=setInterval(()=>{for(const item of cards.values())tick(item);for(const row of rangeRows.values())rangeLeft(row)},1000);
        // 未決・実行中がある間だけ短い間隔で読む。開発画面はMCPからの
        // 要求を見つける必要があるので、常に読む（always）。
        setInterval(()=>{if(!document.hidden&&(options.always||[...cards.values()].some(i=>OPEN.includes(i.record.status))||[...rangeRows.values()].some(r=>r.range.active)))refresh()},3000);
        document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
        refresh();
    }
    return {mount,refresh,reset};
})();
