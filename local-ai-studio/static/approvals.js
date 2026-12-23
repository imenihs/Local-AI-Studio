// 承認待ちカード（§72）。チャット画面と開発画面で共用する。
// 会話の文面では実行されず、ここのボタンでログイン中の本人が決めたときだけ
// サーバが同じ内容を1回実行する。表示する値はすべて textContent で入れる。
const Approvals=(()=>{
    const TOOL_LABELS={git_push:'リモートへ送信（git push）',git_commit:'コミット（git commit）',git_fetch:'リモートから取得（git fetch）',git_pull:'リモートの変更を取り込み（git pull）',
        approve_candidate_job:'候補を正式反映',reject_candidate_job:'候補を却下',submit_development_job:'開発ジョブを投入',submit_candidate_patch:'候補パッチを投入',
        retry_development_job:'ジョブを再試行',run_candidate_tests:'候補のテストを実行',ssh_operation:'SSH対象での操作',
        submit_development_workflow:'開発計画を登録・実行',resume_development_workflow:'開発計画を再開',cancel_development_workflow:'開発計画を中止',cancel_development_job:'ジョブを中止',cancel_delegation_session:'AIへの委任を取り消し',
        rollback_candidate_job:'正式反映を元に戻す',git_revert:'コミットの打ち消し（git revert）',agent_submit_operation:'接続先のPCでの操作',agent_cancel_job:'接続先のPCの操作を中止',
        github_create_work_branch:'GitHubに作業ブランチを作成',github_create_pull_request:'GitHubにプルリクエストを作成',github_merge_pull_request:'GitHubのプルリクエストをマージ',github_delete_work_branch:'GitHubの作業ブランチを削除'};
    const FIELD_LABELS={workspace:'プロジェクト',target:'SSH対象',operation:'操作',impact:'影響',goal:'目的',files:'対象ファイル',new_files:'新規ファイル',deleted_files:'消すファイル',instruction_decisions:'指示書の判断',paths:'対象ファイル',
        patch_files:'変更するファイル',message:'メッセージ',id:'ジョブID',job_id:'ジョブID',parent_job_id:'継承元ジョブ',test_profile:'テスト',scope:'範囲',reason:'理由',
        changed_files:'変更ファイル',diff_summary_text:'差分の規模',verification_status:'検証',regressions_status:'回帰試験',base_sha:'基準コミット',params:'指定',
        file_paths:'書き込むファイル',args:'引数',branch:'ブランチ',head:'現在のコミット',upstream:'送り先ブランチ',remote_url:'送り先',repository:'リポジトリ',
        title:'題名',paths:'コミットするファイル',commit:'コミット',source:'GitHubの登録名',sha:'コミット',pr_number:'プルリクエスト番号',agent_id:'接続先'};
    const OPEN=['pending','approved','running'];
    let host=null,options={},timer=null,ticket=0,failed=false;
    const cards=new Map();
    const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n};
    // 決定はログインのセッションで送る。接続キーを付けると共有キー扱いになり、
    // 本人の操作と確認できないため、付けずに送る。未ログイン時の表示だけは
    // 接続キーで読み直す（決定はできない）。
    async function call(path,opts={},withKey=false){
        let response;
        try{response=await fetch(appPath('/api/v1/dev/approval-requests'+path),{...opts,cache:'no-store',credentials:'same-origin',headers:{'Content-Type':'application/json',...(withKey?options.keyHeaders():{})}})}
        catch(err){throw Error(navigator.onLine===false?'オフラインです。接続が戻ったらもう一度お試しください。':'サーバーに接続できませんでした。')}
        let body=null;try{body=await response.json()}catch{}
        if(response.status===401&&!opts.method&&!withKey&&Object.keys(options.keyHeaders()).length)return call(path,opts,true);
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
        card.append(head,list,details,note,actions,outcome);
        const item={record,card,state,body,note,approve,deny,close,outcome,outcomeBody,loaded:false,sending:false,until:0,reported:false};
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
        if(!item.sending){
            if(pending&&!record.can_decide)item.note.textContent='この承認は、'+(record.entry==='mcp'||record.can_decide===undefined?'管理者としてログインした人':'依頼した本人（共有キーの依頼は管理者）')+'だけが決められます。ログインしてから開き直してください。';
            else if(pending)item.note.textContent=item.note.dataset.error||'会話の返事では実行されません。ボタンを押すと、この内容を1回だけ実行します。';
            else item.note.textContent=record.reason||'';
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
            const record=await call('/'+item.record.id+'/decision',{method:'POST',body:JSON.stringify({decision,digest:item.record.digest})});
            item.sending=false;paint(item,record);
        }catch(err){
            // 通信が切れた場合は決定が届いた可能性がある。状態を読み直して示す。
            item.sending=false;item.note.dataset.error='決定できませんでした: '+err.message;
            item.note.textContent=item.note.dataset.error;item.approve.disabled=item.deny.disabled=false;
        }
        refresh();
    }
    function sync(){if(host)host.hidden=![...cards.values()].some(item=>!item.closed);options.onChange?.([...cards.values()].filter(i=>i.record.status==='pending').length)}
    async function refresh(){
        if(!host)return;
        const mine=++ticket,chat=options.chatId?options.chatId():undefined;
        if(options.chatId&&!chat){reset();return}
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
        failed=false;
        for(const record of data.requests.slice().reverse()){
            let item=cards.get(record.id);
            // 開いた時点で終わっている要求は、過去の記録なので出さない。
            if(!item){if(!OPEN.includes(record.status))continue;item=build(record);cards.set(record.id,item);loadContent(item)}
            if(!item.sending)paint(item,record);
        }
        sync();
    }
    function reset(){ticket++;cards.clear();if(host){host.replaceChildren();sync()}}
    function mount(target,opts){
        host=target;options={keyHeaders:()=>({}),...opts};
        timer=setInterval(()=>{for(const item of cards.values())tick(item)},1000);
        // 未決・実行中がある間だけ短い間隔で読む。開発画面はMCPからの
        // 要求を見つける必要があるので、常に読む（always）。
        setInterval(()=>{if(!document.hidden&&(options.always||[...cards.values()].some(i=>OPEN.includes(i.record.status))))refresh()},3000);
        document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
        refresh();
    }
    return {mount,refresh,reset};
})();
