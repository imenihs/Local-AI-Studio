// 履歴表示・チャット切替・接続確認・生成進捗表示。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
// 履歴表示まわり。DOM には直近ページだけ保持し（trimMessages で 20 件超を間引く）、全件は持たない。
// 新規チャット作成中フラグ。作成完了時の再有効化が添付・読み込み・
// プロジェクト削除中の無効化を上書きしないよう中央判定で使う（タスクAT）。
let creatingChat=false;
// 添付チップの取り外しが止まる理由。描画直後（index-handlers.js の
// drawChips）と状態変化時（updateSendButton）の両方で同じ文言を使う。
// 従来は無効化だけで title が対象名のまま残り、なぜ外せないか
// 分からなかった（タスクAV）。
function chipRemoveReason(){
    return sendBlocked()?'生成中は添付を外せません。停止するか完了を待ってください'
        :uploading?'添付をアップロード中は外せません'
        :importingChat?'チャットを読み込み中は外せません'
        :loadingHistory?'履歴を読み込み中は外せません'
        :deletingProject?'プロジェクトを削除中は外せません':null;
}
// 今の回答の途中で、言葉を足せるか（§132）。足せない間だけ、送信と添付を止める。
function sendBlocked(){
    if(!busy)return false;
    return !runId||!live||live.cloud||!!live.before||stopping||handing||(typeof editing!=='undefined'&&!!editing);
}
const inputHint=$('input').placeholder;
// 送信可否を一元化する。空・空白のみ／生成中／添付中／履歴読込中は無効化し、理由を title で示す（空送信の無言 return を防ぐ）。
function updateSendButton(){
    const send=$('send');if(!send)return;
    const empty=!$('input').value.trim();
    send.disabled=sendBlocked()||uploading||importingChat||loadingHistory||deletingProject||empty;
    send.title=sendBlocked()?'生成中です。停止するか完了を待ってください':uploading?'添付をアップロード中です':importingChat?'チャットを読み込み中です':loadingHistory?'履歴を読み込み中です':deletingProject?'プロジェクトを削除中です':empty?'メッセージを入力すると送信できます':busy?'回答の途中で伝える（Enter）':'送信（Enter）';
    $('input').placeholder=busy&&!sendBlocked()?'回答の途中でも、追加で伝えられます':inputHint;
    // ボタンの見た目も状態に追随させる。titleだけでは、生成中・添付中
    // でも「送信 ↑」のまま薄く見えるだけで、何が起きているか分から
    // なかった（タスクAX）。空入力は処理中ではないため通常文言のまま。
    const sendBusy=sendBlocked()||uploading||importingChat||loadingHistory||deletingProject;
    send.textContent=sendBlocked()?'生成中…':uploading?'添付中…':importingChat?'読込中…':loadingHistory?'履歴読込中…':deletingProject?'削除中…':'送信 ↑';
    if(sendBusy)send.setAttribute('aria-busy','true');else send.removeAttribute('aria-busy');
    // 添付ボタンと添付チップの取り外しも同じ条件で止める。生成・添付・
    // 読み込み・履歴読込・プロジェクト削除の途中で送信対象を変えると、
    // 送信済み内容や切替先チャットと食い違うため（タスクAK・AQ）。
    // attachFiles 側の削除中アラートだけでは、ファイル選択を開いてから
    // 断られるため、ボタン自体も理由付きで止める。
    const attach=$('attach');
    if(attach){attach.disabled=sendBlocked()||uploading||importingChat||loadingHistory||deletingProject;
        attach.title=sendBlocked()?'生成中は添付できません':uploading?'添付をアップロード中です':importingChat?'チャットを読み込み中です':loadingHistory?'履歴を読み込み中です':deletingProject?'プロジェクトを削除中です':'ファイルを添付'}
    const chipReason=chipRemoveReason();
    document.querySelectorAll('#chips button').forEach(b=>{b.disabled=!!chipReason;b.title=chipReason||b.getAttribute('aria-label')||'添付を送信対象から外す'});
    // チャット未選択・生成中などでは対象が無いヘッダー操作を押しても
    // 無反応にならないよう、送信可否と同じ中央判定で止めて理由を
    // title で示す。整理・参照・要約・資料も、読み込み・履歴読込・
    // プロジェクト削除の完了で表示対象が切り替わる／消えるため同じ
    // 条件で止める（従来は押せて、開いた画面の保存先が旧チャットや
    // 削除済みプロジェクトを指す経路があった。タスクAR）。
    const blockedReason=busy?'生成中は使えません。停止するか完了を待ってください'
        :uploading?'添付をアップロード中は使えません'
        :importingChat?'チャットを読み込み中は使えません'
        :loadingHistory?'履歴を読み込み中は使えません'
        :deletingProject?'プロジェクトを削除中は使えません':null;
    if(typeof syncDevelopmentConnection==='function')syncDevelopmentConnection(blockedReason);
    if(typeof syncChatHeader==='function')syncChatHeader(blockedReason);
    const chatActions=[['editChat','チャットを整理'],
        ['exportChat','チャットを書き出し'],
        ['links','関連チャットを参照'],
        ['summary','チャット要約を表示'],
        ['files','資料を表示']];
    for(const [id,label] of chatActions){
        const b=$(id);if(!b)continue;
        b.disabled=!current||!!blockedReason||(id==='links'&&!projectId);
        b.title=!current?'チャットを開くと使えます'
            :blockedReason||(id==='links'&&!projectId?'先にプロジェクトへ移動してください':label);
    }
    // VS Code連携はチャット未選択でも使えるが、対象チャットが切り替わる
    // 読み込み・履歴読込・プロジェクト削除中は同じ理由で止める。
    // チャット読込も履歴読込・プロジェクト削除中は完了時の表示切替と
    // 競合するため、ボタン自体を理由付きで止める（タスクAR）。
    for(const [id,label] of [['ide','VS Code（Continue）連携'],['importChat','チャットを読み込み（JSON）']]){
        const b=$(id);if(!b)continue;
        b.disabled=!!blockedReason;
        b.title=blockedReason||label;
    }
    // 新規チャット・プロジェクト切替・アカウント操作・添付共有範囲も、
    // ハンドラ側で止める条件と見た目をそろえる。従来は添付・読み込み・
    // 削除・生成中でも押せる見た目で、押しても無反応だった（タスクAT）。
    // 生成中は detach して移れるため新規作成とプロジェクト切替は止めない。
    const newChat=$('new');
    if(newChat){const reason=creatingChat?'新規チャットを作成中です'
        :uploading?'添付をアップロード中は新規チャットを作成できません'
        :importingChat?'チャットを読み込み中は新規チャットを作成できません'
        :deletingProject?'プロジェクトを削除中は新規チャットを作成できません':null;
        newChat.disabled=!!reason;newChat.title=reason||'新規チャットを作成'}
    const projectSelect=$('project');
    if(projectSelect){const switching=typeof switchingProject!=='undefined'&&switchingProject;
        const reason=switching?'プロジェクトを切り替え中です'
        :uploading?'添付をアップロード中はプロジェクトを切り替えできません'
        :importingChat?'チャットを読み込み中はプロジェクトを切り替えできません'
        :deletingProject?'プロジェクトを削除中はプロジェクトを切り替えできません':null;
        projectSelect.disabled=!!reason;
        projectSelect.title=reason||'プロジェクトを切り替え'}
    const scopeSelect=$('scope');
    const scopeReason=busy&&!sendBlocked()&&!uploading?null:blockedReason;
    if(scopeSelect){scopeSelect.disabled=!!scopeReason;
        scopeSelect.title=scopeReason||'添付の共有範囲'}
    // 処理モード・思考設定は送信時に読み取るため、生成中に変えても
    // 実行中の生成には効かない。切り替わったと誤認しないよう生成中は
    // 理由付きで止める（思考設定は Mellum 非対応の理由と合わせて
    // syncEffortAvailability 側で決める。タスクAU）。
    const modeSelectEl=$('mode');
    if(modeSelectEl){modeSelectEl.disabled=busy;
        modeSelectEl.title=busy?'生成中はモデルを変更できません。停止するか完了を待ってください':'処理モード、または使うモデルを直接選ぶ'}
    if(typeof syncEffortAvailability==='function')syncEffortAvailability();
    // システム設定・グローバルルールも同じ理由で止める。従来は生成・添付中
    // でも押せ、画面遷移で未送信の下書きが消えた（タスクBB）。
    for(const [id,label] of [['accountSettings','アカウント設定'],
        ['accountUsers','ユーザー管理'],
        ['accountSystem','システム設定（他PC設定）'],
        ['localRules','ローカルルール'],
        ['rules','グローバルルール'],
        ['login','ログイン'],
        ['accountLogout','ログアウト']]){
        const b=$(id);if(!b)continue;
        const reason=busy?'生成中は使えません。停止するか完了を待ってください'
            :uploading?'添付をアップロード中は使えません':null;
        b.disabled=!!reason||!!b.dataset.accountBusy;
        b.title=reason||(b.dataset.accountBusy?label+'を処理中です':label);
    }
    // プロジェクト追加・編集・削除とチャット一覧の各行も、状態が変わる
    // たびに同じ判定でそろえる（押せる見た目で無反応にしない）。
    syncHistoryNavButtons();
    if(typeof syncProjectButtons==='function')syncProjectButtons();
    if(typeof syncChatListButtons==='function')syncChatListButtons();
    if(typeof syncSentTools==='function')syncSentTools();
}
// 前の発言／次の発言／最新に戻るも、表示対象が切り替わる遷移中は
// 理由付きで止める。従来は生成・履歴読込中だけ無効化され、理由も
// 無く、添付・読み込み・プロジェクト削除中は押せて完了時の表示
// 切替と競合した（タスクAS）。
function syncHistoryNavButtons(){
    const reason=busy?'生成中は履歴を移動できません。停止するか完了を待ってください'
        :uploading?'添付をアップロード中は履歴を移動できません'
        :importingChat?'チャットを読み込み中は履歴を移動できません'
        :loadingHistory?'履歴を読み込み中です'
        :deletingProject?'プロジェクトを削除中は履歴を移動できません':null;
    for(const [id,label] of [['older','前の発言を表示'],['newer','次の発言を表示'],['latest','最新の発言に戻る']]){
        const b=$(id);if(!b)continue;
        b.disabled=!!reason;
        b.title=reason||label;
    }
}
function historyControls(){
    $('older').hidden=older===null;
    $('newer').hidden=$('latest').hidden=newer===null;
    $('historyNav').hidden=older===null&&newer===null;
    syncHistoryNavButtons();
    updateSendButton();
}
function clearMessages(){
    const messages=$('messages');
    window.MathJax?.typesetClear?.([messages]);
    messages.replaceChildren();
}
function trimMessages(){
    const messages=$('messages');
    while(messages.childElementCount>20){
        const first=messages.firstElementChild;
        if(first.dataset.id)older=Number(first.dataset.id)+1;
        window.MathJax?.typesetClear?.([first]);
        first.remove();
    }
    historyControls();
}
// 履歴をページ単位で取得して描画する。historyRequest の世代番号で、古い応答が新しい表示を上書きしないようにする。
// assistant 発言はサーバ描画済み HTML、user 発言は textContent で入れる。
async function showHistory(query=''){
    const ticket=++historyRequest;
    loadingHistory=true;
    historyControls();
    try{
        const page=await api('/api/chats/'+current+'/messages'+query);
        if(ticket!==historyRequest)return;
        // 応答が壊れていると生の英語エラーになったり、壊れた
        // older/newer で履歴ナビが誤動作したりした。表示中の履歴を
        // 消す前に検証する（タスクBU）。
        if(!page||typeof page!=='object'||!Array.isArray(page.messages)
            ||page.messages.some(m=>!m||typeof m!=='object'||m.id==null
                ||typeof m.role!=='string'
                ||typeof (m.role==='assistant'?m.html:m.content)!=='string'
                ||(m.attachments!=null&&(!Array.isArray(m.attachments)
                    ||m.attachments.some(x=>!x||typeof x.name!=='string'))))
            ||!(page.older===null||Number.isFinite(page.older))
            ||!(page.newer===null||Number.isFinite(page.newer)))
            throw Error('履歴の応答を読み取れませんでした');
        const fragment=document.createDocumentFragment();
        for(const m of page.messages){
            const el=document.createElement('div');
            el.className='msg '+m.role;
            el.dataset.id=m.id;
            if(m.role==='assistant')applyHtml(el,m.html);
            else{
                el.textContent=m.content+(m.attachments?.length?'\n添付: '+m.attachments.map(x=>x.name).join(', '):'');
                if(typeof sentMessage==='function')sentMessage(el,{text:m.content,attachments:m.attachments||[],versions:m.versions});
            }
            if(m.notes&&typeof answerNotes==='function')el.append(answerNotes(m.notes));
            fragment.append(el);
        }
        clearMessages();
        $('messages').append(fragment);
        older=page.older;
        newer=page.newer;
        await typesetMath($('messages'));
        if(ticket!==historyRequest)return;
        if(query)$('scroll').scrollTop=0;
        else bottom();
        // 開いた履歴に実行中の記録があれば、終わったことを知らせる。
        if(typeof scanChatJobIds==='function')scanChatJobIds();
    }finally{
        if(ticket===historyRequest){loadingHistory=false;historyControls()}
    }
}
async function browseHistory(query,buttonId){
    if(busy||uploading||importingChat||loadingHistory||deletingProject)return;
    try{await showHistory(query)}catch(err){alert('履歴を取得できませんでした: '+err.message+'。')}
    finally{
        // 読込中の無効化や移動後の非表示でフォーカスが本文へ落ちるため、
        // 押したボタン（消えた場合は残りの履歴ナビ、無ければ入力欄）へ戻す。
        // 読込中に別の場所へ移っていた場合は奪わない。
        const pressed=buttonId?$(buttonId):null;
        if(document.activeElement===document.body||(pressed&&document.activeElement===pressed)){
            const target=[pressed,$('older'),$('newer'),$('latest')]
                .find(b=>b&&!b.hidden&&!b.disabled)||$('input');
            target.focus({preventScroll:true});
        }
    }
}
$('older').onclick=()=>browseHistory('?before='+older,'older');
$('newer').onclick=()=>browseHistory('?after='+newer,'newer');
$('latest').onclick=()=>browseHistory('','latest');
// チャット切替。履歴を読み直し、生成中の回答があれば resumeRun で再接続して続きを表示する。
async function load(id,keepDraft=false){
    resetChat();
    current=id;
    // 新規作成直後だけ、新規チャット分の下書きをそのチャットへ移す（添付で自動作成された場合に打った文を消さない）。
    if(keepDraft){const draft=drafts.get('new:'+projectId);if(draft){drafts.set(id,draft);drafts.delete('new:'+projectId)}}
    restoreDraft();
    $('sidebar').classList.remove('open');
    // 履歴表示・一覧更新・生成中回答への再接続は失敗時の状態が違う。
    // 履歴が表示済みなのに「開けませんでした」と出すと、選び直しや
    // 再送信を招くため段階を分けて案内する（タスクBJ）。
    let stage='履歴';
    try{await showHistory();Approvals.refresh();loadPlan(id);stage='一覧';await refresh();stage='再接続';await resumeRun(id)}
    catch(err){if(current!==id)return;
        alert(stage==='履歴'
            ?'チャットを開けませんでした: '+err.message+'。接続とログイン状態を確認して、一覧から選び直してください。'
            :stage==='一覧'
            ?'チャットの履歴は表示しましたが、一覧を更新できませんでした: '+err.message+'。表示中の一覧は前回取得したままで、最新とは限りません。ページを再読み込みするか、検索欄を操作して一覧を更新してください。チャットを選び直す必要はありません。'
            :'チャットの履歴は表示しましたが、生成中回答への再接続に失敗しました: '+err.message+'。回答はサーバーで生成を続けている可能性があります。再送信せず、チャットを開き直して確認してください。')}
}
async function create(){await detachRun();let x=await api('/api/chats',{method:'POST',body:JSON.stringify({project_id:projectId||null})});if(!x||typeof x!=='object'||x.id==null||x.id==='')throw Error('新規チャットの応答を読み取れませんでした。チャットだけ作成されている可能性があるため、押し直す前に一覧で確認してください');await load(x.id,true)}$('new').onclick=async()=>{if(creatingChat||uploading||importingChat||deletingProject||$('new').disabled)return;creatingChat=true;updateSendButton();$('new').disabled=true;try{await create()}catch(e){alert('新規チャットを作成できませんでした: '+e.message+'。')}finally{creatingChat=false;updateSendButton();if(document.activeElement===document.body)$('input').focus({preventScroll:true})}};$('toggle').onclick=()=>$('sidebar').classList.toggle('open');$('stop').onclick=()=>stopChat();$('input').oninput=()=>{saveDraft();updateSendButton()};$('chatSearch').oninput=e=>{if(!e.isComposing)scheduleChatSearch()};$('chatSearch').addEventListener('compositionend',()=>scheduleChatSearch());$('input').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&!matchMedia('(pointer: coarse)').matches){e.preventDefault();$('form').requestSubmit()}};// Touch screens have no Shift: Enter adds a line, the send button sends.
// 接続確認とバージョン表示。取得失敗時も表示を壊さない。
let statusCheckFailed=false,statusChecking=false;
async function check(){
    // 連打・online復帰と重なっても確認は1つだけにし、古い応答が
    // 新しい接続状態を上書きしないようにする。確認中であることも示す。
    if(statusChecking)return;
    statusChecking=true;
    // つながっている間は何も出さない。15秒ごとの確認で、文字をちらつかせない。
    if(statusCheckFailed)$('status').textContent='接続確認中…';
    $('status').setAttribute('aria-busy','true');
    try{
        let s=await api('/api/status');
        // 壊れた応答を「Ollama 未接続」と誤表示したり生の英語
        // エラーにしたりせず、接続エラーとして再試行へ回す（BU）。
        if(!s||typeof s!=='object'||typeof s.online!=='boolean'
            ||(s.version!=null&&typeof s.version!=='string'))
            throw Error('接続状態の応答を読み取れませんでした');
        statusCheckFailed=false;
        $('status').textContent=s.online?'':'Ollama 未接続';
        $('status').title=s.online?'':'AIを動かすOllamaにつながりません。設置したPCで start.bat を起動し直してください';
        // 成功時は再試行ボタン化を解き、初期表示と同じ role=status へ
        // 戻す（消したままだと以後の状態変化が読み上げられない）。
        // 再試行欄にフォーカスがあった場合は、tabindex を外すと
        // フォーカスが本文へ落ちるためメッセージ入力欄へ移す。
        const statusHadFocus=document.activeElement===$('status');
        $('status').style.cursor='';$('status').onclick=null;$('status').onkeydown=null;$('status').removeAttribute('tabindex');$('status').setAttribute('role','status');$('status').removeAttribute('aria-label');
        if(statusHadFocus)$('input').focus({preventScroll:true});
        if(s.version)$('appVersion').textContent='v'+s.version;
    }catch(e){
        statusCheckFailed=true;
        $('status').textContent='接続エラー（クリックで再試行）';
        $('status').title=e.message;
        $('status').style.cursor='pointer';$('status').tabIndex=0;$('status').setAttribute('role','button');$('status').setAttribute('aria-label','接続エラー。クリックまたはEnterで接続確認を再試行');
        $('status').onclick=()=>check();
        $('status').onkeydown=ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();check()}};
    }finally{
        statusChecking=false;
        $('status').removeAttribute('aria-busy');
    }
}
// 接続復帰時は、失敗していた接続確認だけ自動でやり直す。
addEventListener('online',()=>{if(statusCheckFailed)check()});
// 生成の進捗・段階表示。詳細は details で畳み、回答本文を圧迫しない。
function setProgress(text){
    const progress=$('chatProgress');
    if(progress.textContent!==text)progress.textContent=text;
    progress.hidden=!text;
}
function stageItem(parent,label,detail){
    const item=document.createElement(detail===undefined?'div':'details');
    item.className='stage';
    if(detail===undefined)item.textContent=label;
    else{
        const summary=document.createElement('summary'),body=document.createElement('pre');
        summary.textContent=label;
        body.textContent=detail;
        item.append(summary,body);
    }
    parent.append(item);
    return item;
}
