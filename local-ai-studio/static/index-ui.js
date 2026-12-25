// モーダル・プロジェクト管理・初期化とログイン（APIキー／ログインコード）。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
// モーダル共通処理。保存失敗時は閉じずにエラーを表示し、入力を失わせない。
// 保存対象のある画面だけ trackUnsaved を有効化し（即時反映・読み取り専用・
// 計測パラメータ等では有効化しない）、未保存の変更を見出しに示して、
// 「閉じる」/Escで入力が黙って消えないよう確認する。判定は開いた時点の
// 入力値のハッシュ比較で、パスワード等の平文コピーは保持しない。
let modalTrackUnsaved=false,modalInitialHash=null,modalBaseTitle='';
// 送信ボタンの文言は画面の実態に合わせる（保存でない画面に「保存」と出さない）。
let modalSubmitLabel='保存';
// 保存の実行中フラグ。再送信（Enter連打等）と保存中の閉鎖を防ぎ、
// 保存失敗の feedback が閉じたモーダルの中で黙って消えないようにする。
let modalSaving=false;
// モーダル内の非同期操作（要約更新・書き出し・実測等）も保存と同じ
// ロックで止める。実行中に閉じる・Esc・別モーダルで上書きされると、
// 完了処理が別画面を閉じたり、結果が閉じた画面の中で消えたりする
// ため（タスクAM）。
function setModalActionBusy(v){modalSaving=v;$('cancelModal').disabled=v;
    // 閉じる・保存が押せない理由を title で示し、完了後は戻す（タスクAV）。
    $('cancelModal').title=v?'処理中は閉じられません。完了を待ってください':'閉じる';
    const submit=$('modalForm').querySelector('button[type=submit]');
    if(submit)submit.title=v?'処理中です。完了を待ってください':modalSubmitLabel;
    if(v)$('modal').setAttribute('aria-busy','true');else $('modal').removeAttribute('aria-busy')}
// 非同期で開くモーダルの世代番号。資料・要約・ルール等を続けて押すと、
// 遅れて返った古い取得結果が後から開いた画面を上書きし、編集中の入力や
// 対象チャットを取り違えるため、最後に押した取得だけを表示する。
let modalOpenTicket=0;
function beginModalOpen(){return ++modalOpenTicket}
function modalOpenCurrent(ticket){return ticket===modalOpenTicket}
function modalValuesHash(){
    const values=[...$('modalBody').querySelectorAll('input,select,textarea')]
        .filter(el=>!el.readOnly&&el.type!=='hidden'&&el.type!=='file')
        .map(el=>el.type==='checkbox'||el.type==='radio'?el.checked:el.value);
    const text=JSON.stringify(values);
    let hash=5381;
    for(let i=0;i<text.length;i++)hash=((hash<<5)+hash+text.charCodeAt(i))|0;
    return text.length+':'+hash;
}
function modalUnsaved(){
    return modalTrackUnsaved&&modalInitialHash!==null
        &&modalValuesHash()!==modalInitialHash;
}
function refreshModalUnsaved(){
    $('modalTitle').textContent=modalBaseTitle
        +(modalUnsaved()?'（未保存の変更あり）':'');
}
function show(title,fields,save,options={}){
    // 保存中は別画面で上書きしない（旧保存の完了が新画面を閉じてしまう）。
    if(modalSaving)return;
    // 同期で開く画面も、取得待ちの古いモーダルより優先する。
    modalOpenTicket++;
    const feedback=document.createElement('p'),submit=$('modalForm').querySelector('button[type=submit]');
    feedback.setAttribute('role','alert');feedback.tabIndex=-1;feedback.hidden=true;modalSubmitLabel=options.submitLabel||'保存';if(submit){submit.hidden=!!options.submitHidden;submit.textContent=modalSubmitLabel;submit.title=modalSubmitLabel}$('cancelModal').title='閉じる';
    modalBaseTitle=title;
    modalTrackUnsaved=!!options.trackUnsaved;
    $('modalTitle').textContent=title;$('modalBody').replaceChildren(...fields,feedback);
    modalInitialHash=modalTrackUnsaved?modalValuesHash():null;
    $('modalBody').oninput=refreshModalUnsaved;
    $('modalBody').onchange=refreshModalUnsaved;
    $('modalForm').onsubmit=async e=>{
        e.preventDefault();if(modalSaving)return;
        modalSaving=true;feedback.hidden=true;
        if(submit){submit.disabled=true;submit.title=modalSubmitLabel+'中です。完了を待ってください'}
        $('cancelModal').disabled=true;
        $('cancelModal').title='保存中は閉じられません。完了を待ってください';
        // 保存中に本文を編集できると、保存対象は開始時点の値なのに
        // 完了でモーダルが閉じて編集分が黙って消える。本文の操作要素も
        // 止め、元々無効だった要素は完了後も無効のまま戻す。
        const frozen=[...$('modalBody').querySelectorAll('input,select,textarea,button')].filter(el=>!el.disabled);
        for(const el of frozen)el.disabled=true;
        $('modal').setAttribute('aria-busy','true');
        // 保存が関数を返した場合は、閉じて保存ロックを解いた後に実行する。
        // 保存中に別モーダルを開くと、完了処理の close でその画面まで
        // 閉じてしまうため（ユーザー一覧の再表示等。タスクBQ）。
        let afterClose=null;
        try{const result=await save();if(typeof result==='function')afterClose=result;modalTrackUnsaved=false;modalInitialHash=null;$('modal').close()}
        catch(err){const reason=(err.message||'原因不明のエラー').replace(/。$/,'');feedback.textContent=reason.endsWith('取り消しました')?reason+'。':(modalSubmitLabel==='保存'?'「'+modalBaseTitle+'」を保存':modalSubmitLabel)+'できませんでした: '+reason+'。';feedback.hidden=false}
        finally{
            modalSaving=false;
            for(const el of frozen)el.disabled=false;
            if(submit){submit.disabled=false;submit.title=modalSubmitLabel}
            $('cancelModal').disabled=false;$('cancelModal').title='閉じる';
            $('modal').removeAttribute('aria-busy');
            // 保存失敗時は検証で止まった欄へ戻す。本文は保存中凍結
            // されていたため、凍結解除後のここで移す（タスクAY）。
            if(!feedback.hidden){const invalid=$('modalBody').querySelector('[aria-invalid="true"]');if(invalid)invalid.focus({preventScroll:true});else feedback.focus({preventScroll:true})}
        }
        if(afterClose)afterClose();
    };
    // 非同期で開く画面の二重押しでは、2回目の show() が開いたままの
    // dialog へ showModal() して例外になり「取得失敗」と誤表示していた。
    if(!$('modal').open)$('modal').showModal();
}
// Esc（dialogのcancel）でも未保存なら確認し、取り消したら開いたままにする。
$('modal').addEventListener('cancel',e=>{
    if(modalSaving){e.preventDefault();return}
    if(modalUnsaved()
        &&!confirm('未保存の変更があります。保存せずに閉じますか？入力内容は失われます。'))
        e.preventDefault();
});
$('modal').addEventListener('close',()=>{
    modalTrackUnsaved=false;modalInitialHash=null;modalSaving=false;
    $('cancelModal').disabled=false;$('cancelModal').title='閉じる';
    $('modal').removeAttribute('aria-busy');
});
function field(title,tag,value){let label=document.createElement('label');label.textContent=title;let el=document.createElement(tag);el.value=value||'';label.append(el);return [label,el]}
// 入力検証はブラウザ既定文言任せにせず、直し方を具体的に示して
// aria-invalid で対象欄も分かるようにする（タスクAY）。
function setFieldValidity(el,message){el.setCustomValidity(message||'');if(message)el.setAttribute('aria-invalid','true');else el.removeAttribute('aria-invalid')}
function opt(select,value,text){let o=document.createElement('option');o.value=value;o.textContent=text;select.append(o)}
// プロジェクト一覧と選択状態の同期。消えたプロジェクトが選択中なら未分類へ戻す。
// 選択は sessionStorage にだけ保持し、再読込では復元するがタブを閉じれば消える
// （共有PCで前利用者の選択を残さない。下書きをメモリ内のみに置くのと同じ方針）。
// 復元先が今の主体の一覧に無ければ（削除済み・別アカウント）未分類へ戻して保存も消す。
const projectSlot='localai_project';
function rememberProject(){
    try{
        if(projectId)sessionStorage.setItem(projectSlot,projectId);
        else sessionStorage.removeItem(projectSlot);
    }catch{}
}
// 未分類は実在のプロジェクトではないため編集・削除できず、押しても無反応に
// ならないよう無効化して理由を title で示す。
function syncProjectButtons(){
    const selected=projects.find(p=>p.id===projectId);
    // 追加・編集は生成中（projectDialog のガード）、削除は生成・添付・
    // 読み込み・履歴読込中（削除ハンドラのガード）も押せる見た目で
    // 無反応にならないよう、理由付きで止める（タスクAR）。
    const add=$('addProject');
    if(add){add.disabled=busy||deletingProject;
        add.title=busy?'生成中はプロジェクトを作成できません。停止するか完了を待ってください'
            :deletingProject?'プロジェクトを削除中です':'プロジェクトを追加'}
    for(const [id,label] of [['editProject','編集'],['deleteProject','削除']]){
        const button=$(id);
        const reason=deletingProject?'プロジェクトを削除中です'
            :busy?'生成中は使えません。停止するか完了を待ってください'
            :id==='deleteProject'&&uploading?'添付をアップロード中は使えません'
            :id==='deleteProject'&&importingChat?'チャットを読み込み中は使えません'
            :id==='deleteProject'&&loadingHistory?'履歴を読み込み中は使えません':null;
        button.disabled=!selected||!!reason;
        button.title=!selected
            ? '未分類は'+label+'できません。プロジェクトを選んでください'
            : reason
            ? 'プロジェクト「'+selected.name+'」を'+label+'できません（'+reason+'）'
            : 'プロジェクト「'+selected.name+'」を'+label;
    }
}
async function loadProjects(){
    // 応答が壊れていると projects へ入れた後に生の英語エラーになり、
    // 壊れた値が残って以後の操作も落ちる。代入前に検証し、表示中の
    // 一覧をそのまま残す（タスクBS）。
    const rows=await api('/api/projects');
    if(!Array.isArray(rows)||rows.some(p=>!p||typeof p!=='object'
        ||p.id==null||typeof p.name!=='string'))
        throw Error('プロジェクト一覧の応答を読み取れませんでした');
    projects=rows;
    if(!projectId){
        try{projectId=sessionStorage.getItem(projectSlot)||''}catch{}
    }
    if(!projects.some(p=>p.id===projectId))projectId='';
    rememberProject();
    $('project').replaceChildren();
    opt($('project'),'','未分類');
    for(let p of projects)opt($('project'),p.id,
        p.name+'（チャット'+(p.chat_count??0)+'件）'
        +(p.owner_is_self?'':'［所有者: '+(p.owner_username||'なし')+'］'));
    $('project').value=projectId;
    syncProjectButtons();
    updateSendButton();
    await refresh();
}
// 未送信の下書きはチャットごとに保持し、切替で別チャットへ持ち越さない（誤送信防止）。保存はメモリ内のみ。
function draftKey(){return current||'new:'+projectId}
function saveDraft(){const value=$('input').value;if(value)drafts.set(draftKey(),value);else drafts.delete(draftKey())}
function restoreDraft(){$('input').value=drafts.get(draftKey())||'';updateSendButton()}
function resetChat(){Approvals.reset();saveDraft();showPlan(null);historyRequest++;loadingHistory=false;older=newer=null;current=null;attached=[];drawChips();clearMessages();$('input').value='';historyControls()}
// プロジェクト切替。切替中の再切替を防ぎ、失敗時は選択表示を
// 元へ戻す。切替自体は完了して一覧だけ更新できない場合は区別する。
let switchingProject=false;
$('project').onchange=async()=>{
    if(uploading||importingChat||switchingProject||deletingProject){$('project').value=projectId;return}
    const previous=projectId,next=$('project').value;
    const nextName=next?(projects.find(x=>x.id===next)?.name||next):'未分類';
    switchingProject=true;$('project').disabled=true;updateSendButton();
    try{
        await detachRun();resetChat();projectId=next;rememberProject();
        syncProjectButtons();restoreDraft();
        try{await refresh()}
        catch(err){alert('プロジェクト「'+nextName+'」へ切り替えましたが、チャット一覧を更新できませんでした: '+err.message+'。表示中の一覧は切替前のままです。ページを再読み込みしてください。')}
    }catch(err){
        $('project').value=previous;
        alert('プロジェクト「'+nextName+'」へ切り替えできませんでした: '+err.message+'。');
    }finally{switchingProject=false;$('project').disabled=false;updateSendButton()}
};
function projectDialog(p){
    if(busy||deletingProject)return;
    // 新規作成は保存後にそのプロジェクトへ切り替えて表示中のチャットを
    // 閉じるため、添付・読み込み・履歴読込の途中では始めない。編集は
    // 表示中のチャットを閉じないのでこの制限は付けない（タスクAO）。
    if(!p&&(uploading||importingChat||loadingHistory)){
        alert('添付・チャット読み込み・履歴読み込みの実行中は、新規プロジェクトを作成できません。完了を待ってください。');
        return;
    }
    let [a,n]=field('プロジェクト名（100文字まで）','input',p?.name),
        [b,r]=field('プロジェクトルール（8000文字まで）','textarea',p?.rules);
    n.required=true;n.maxLength=100;r.maxLength=8000;
    const note=document.createElement('p');
    note.className='hint';
    note.textContent='ルールはこのプロジェクトのチャットに毎回適用されます。同じ名前のプロジェクトは作れません。';
    show(p?'プロジェクト編集':'新規プロジェクト',[a,b,note],async()=>{
        const name=n.value.trim();
        if(!name)throw Error('プロジェクト名を入力してください（空白のみは使えません）。');
        let x=await api('/api/projects'+(p?'/'+p.id:''),
            {method:p?'PUT':'POST',body:JSON.stringify({name,rules:r.value})});
        // 応答が壊れていると新規作成では undefined のプロジェクトへ
        // 切り替えて表示中のチャットを閉じてしまう。切り替える前に
        // 検証し、保存だけ完了している可能性と再保存で同名重複を
        // 招くため再読み込みで確認する手順を示す（タスクBX）。
        if(!x||typeof x!=='object'||(!p&&(x.id==null||x.id==='')))
            throw Error('プロジェクト保存の応答を読み取れませんでした。保存だけ完了している可能性があるため、再保存する前にページを再読み込みしてプロジェクト一覧を確認してください。');
        // 編集では表示中のチャット・添付・下書きを閉じない。新規作成
        // だけ空のプロジェクトへ切り替えるため表示を閉じる（タスクAO）。
        if(p){projectId=p.id;rememberProject()}
        else{resetChat();projectId=x.id;rememberProject();restoreDraft()}
        // 保存成功後の再読込失敗を保存失敗と混同させない（再保存で
        // 同名重複の409を招く）。知らせてモーダルは閉じる。
        try{await loadProjects()}
        catch(err){alert('プロジェクト「'+name+'」は保存しましたが、一覧を更新できませんでした: '+err.message+'。ページを再読み込みしてください。再保存は不要です。')}
    },{trackUnsaved:true});
}
$('addProject').onclick=()=>{if(!busy&&!deletingProject)projectDialog()};$('editProject').onclick=()=>{let p=projects.find(x=>x.id===projectId);if(p&&!busy&&!deletingProject)projectDialog(p)};
// 削除確認には対象名と移動するチャット件数・解除範囲を明示し、失敗理由も出す
// （推論中・他所有者チャット混在の409を無言で握り潰さない）。
$('deleteProject').onclick=async()=>{
    const p=projects.find(x=>x.id===projectId);
    if(busy||uploading||importingChat||loadingHistory||deletingProject||!p||$('deleteProject').disabled)return;
    if(!confirm('プロジェクト「'+p.name+'」を削除しますか？\nチャット'
        +(p.chat_count??0)+'件は未分類へ移動し、参照リンクとプロジェクト共有の添付は解除されます。チャット自体は削除されません。'))return;
    // 削除中はプロジェクト切替・追加・編集とチャット切替・送信・添付も
    // 止める。途中で切り替えた表示を完了時の resetChat が消したり、
    // 削除対象へ新規チャットを作ったりしないため（タスクAM）。
    deletingProject=true;
    $('project').disabled=true;$('addProject').disabled=true;
    syncProjectButtons();drawChatList();updateSendButton();
    try{
        try{await api('/api/projects/'+p.id,{method:'DELETE'})}
        catch(err){
            alert('プロジェクト「'+p.name+'」を削除できませんでした: '+err.message+'。');
            return;
        }
        resetChat();drafts.delete('new:'+p.id);
        projectId='';rememberProject();restoreDraft();
        // 再読込が失敗しても削除済みプロジェクトを再削除できないよう、
        // 未分類として編集・削除ボタンを先に無効化しておく。
        syncProjectButtons();
        try{await loadProjects()}
        catch(err){alert('プロジェクト「'+p.name+'」の削除は完了しましたが、一覧を更新できませんでした: '+err.message+'。ページを再読み込みしてください。')}
    }finally{
        deletingProject=false;
        $('project').disabled=false;$('addProject').disabled=false;
        syncProjectButtons();drawChatList();updateSendButton();
    }
};
$('rules').onclick=async()=>{if(busy||uploading||$('rules').disabled)return;const ticket=beginModalOpen();try{let p=await api('/api/settings/rules');if(!modalOpenCurrent(ticket))return;if(!p||typeof p.rules!=='string')throw Error('グローバルルールの応答を読み取れませんでした');let [a,r]=field('すべてのモデル・チャット・外部APIに適用','textarea',p.rules);show('グローバルルール',[a],()=>api('/api/settings/rules',{method:'PUT',body:JSON.stringify({rules:r.value})}),{trackUnsaved:true})}catch(e){if(modalOpenCurrent(ticket))alert('グローバルルールを取得できませんでした: '+e.message+'。')}};
$('editChat').onclick=()=>{if(busy||uploading||importingChat||loadingHistory||deletingProject||!current)return;let x=allChats.find(x=>x.id===current);if(!x)return;const chatId=current;let [a,n]=field('チャット名','input',x.title),[b,p]=field('移動先','select','');opt(p,'','未分類');for(let z of projects)opt(p,z.id,z.name+'（チャット'+(z.chat_count??0)+'件）');p.value=x.project_id||'';n.required=true;show('チャット整理',[a,b],async()=>{await api('/api/chats/'+chatId,{method:'PATCH',body:JSON.stringify({title:n.value,project_id:p.value||null})});projectId=p.value;rememberProject();try{await loadProjects()}catch(err){alert('チャット「'+n.value+'」は保存しましたが、一覧を更新できませんでした: '+err.message+'。ページを再読み込みしてください。再保存は不要です。')}},{trackUnsaved:true})};
$('links').onclick=async()=>{if(busy||uploading||importingChat||loadingHistory||deletingProject||!current)return;if(!projectId){alert('先にプロジェクトへ移動してください');return}const id=current,pid=projectId,ticket=beginModalOpen();let ids;try{ids=await api('/api/chats/'+id+'/links')}catch(e){if(modalOpenCurrent(ticket))alert('関連チャット参照を取得できませんでした: '+e.message+'。');return}if(!modalOpenCurrent(ticket)||current!==id||projectId!==pid)return;if(!Array.isArray(ids)){alert('関連チャット参照の応答を読み取れませんでした。');return}let choices=allChats.filter(x=>x.project_id===pid&&x.id!==id);let note=document.createElement('p');note.textContent='選択したチャットの要約・最近の会話・関連する過去発言を参考情報として利用します（最大10件）。';let boxes=[];let fields=[note];if(!choices.length){let empty=document.createElement('p');empty.textContent='同じプロジェクトに参照できる他のチャットがまだありません。先にこのプロジェクトで別のチャットを作ると、ここで選べるようになります。';fields.push(empty)}for(let x of choices){let l=document.createElement('label'),c=document.createElement('input');c.type='checkbox';c.checked=ids.includes(x.id);c.value=x.id;l.append(c,document.createTextNode(' '+x.title));boxes.push(c);fields.push(l)}show('関連チャット参照',fields,()=>api('/api/chats/'+id+'/links',{method:'PUT',body:JSON.stringify({source_ids:boxes.filter(x=>x.checked).map(x=>x.value)})}),{trackUnsaved:true})};
$('cancelModal').onclick=()=>{
    if(modalSaving)return;
    if(modalUnsaved()
        &&!confirm('未保存の変更があります。保存せずに閉じますか？入力内容は失われます。'))
        return;
    $('modal').close();
};
// ログイン主体はサーバ応答だけを正とし、共有資格を個別管理者と混同しない。
let accountMe=null;
const accountIndividual=me=>!!me&&(me.kind==='user'||me.kind==='gateway_user')&&!!me.username;
// 主体情報の応答が壊れていると username 等が [object Object] や
// undefined で表示され、権限表示も当てにならなかった。表示・
// 呼び出し側へ渡す前に検証する（タスクBZ）。
// 開発専用のアカウント。チャットのAPIは全部403になるため、呼ばずに案内する。
const accountWithoutChat=me=>accountIndividual(me)&&Array.isArray(me.categories)&&!me.categories.includes('chat');
const validAccountMe=me=>!!me&&typeof me==='object'&&!Array.isArray(me)&&typeof me.kind==='string'&&!!me.kind&&typeof me.role==='string'&&!!me.role&&(me.username==null||typeof me.username==='string')&&(!['user','gateway_user'].includes(me.kind)||!!me.username)&&(me.categories==null||(Array.isArray(me.categories)&&me.categories.every(k=>typeof k==='string')));
const accountRoleLabel=role=>({admin:'管理者',operator:'開発者',developer:'開発専用',chat:'チャット利用者'})[role]||'不明';
const accountPermissionLabels={chat:'チャット',dev:'開発',remote:'他PC操作',settings:'設定',admin:'管理'};
function accountButton(label,action,ariaLabel){const b=document.createElement('button');b.type='button';b.textContent=label;if(ariaLabel){b.setAttribute('aria-label',ariaLabel);b.title=ariaLabel}b.onclick=action;return b}
function accountText(text){const p=document.createElement('p');p.textContent=text;return p}
function accountReadonly(title,fields){show(title,fields,async()=>{});$('modalForm').querySelector('button[type=submit]').hidden=true}
// セッション期限のカウントダウン表示（担当AK）。期限は /api/auth/me と
// パスワード変更応答の session_expires_at / 残り秒数から受け取る。
// APIキー・中継セッションでは期限が null のため表示しない。残り秒数
// （session_expires_in_seconds / session_ttl_seconds）を優先し、
// ブラウザとサーバの時計ずれで残り時間がずれないようにする。
// aria-live は off（毎分の更新を読み上げさせない。警告は色と文言で示す）。
let sessionExpiresAt=null,sessionExpiryTimer=null;
function formatSessionRemaining(seconds){
    if(seconds<=0)return '期限切れ';
    const total=Math.ceil(seconds);
    if(total<60)return 'あと約'+total+'秒';
    const minutes=Math.ceil(total/60);
    if(minutes<60)return 'あと約'+minutes+'分';
    const hours=Math.floor(minutes/60),rest=minutes%60;
    return 'あと約'+hours+'時間'+(rest?rest+'分':'');
}
function renderSessionExpiry(){
    const el=$('sessionExpiry');if(!el)return;
    if(!sessionExpiresAt){el.hidden=true;el.textContent='';el.classList.remove('warn');return}
    const seconds=(sessionExpiresAt-Date.now())/1000;
    el.hidden=false;
    if(seconds<=0){
        el.textContent='セッション期限切れ。再度ログインしてください';
        el.classList.add('warn');
        if(sessionExpiryTimer){clearInterval(sessionExpiryTimer);sessionExpiryTimer=null}
        return;
    }
    const until=new Date(sessionExpiresAt).toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
    const warn=seconds<=30*60;
    el.classList.toggle('warn',warn);
    const text=warn
        ?'まもなくセッション期限切れ '+until+'（'+formatSessionRemaining(seconds)+'）。再ログインで延長できます'
        :'セッション期限 '+until+'（'+formatSessionRemaining(seconds)+'）';
    if(el.textContent!==text)el.textContent=text;
    el.title='セッション期限: '+new Date(sessionExpiresAt).toLocaleString('ja-JP');
}
function updateSessionExpiry(source){
    const remain=source?.session_expires_in_seconds??source?.session_ttl_seconds;
    const at=source?.session_expires_at;
    if(typeof remain==='number'&&Number.isFinite(remain)&&remain>0)sessionExpiresAt=Date.now()+remain*1000;
    else if(typeof at==='number'&&Number.isFinite(at)&&at>0)sessionExpiresAt=at*1000;
    else sessionExpiresAt=null;
    if(sessionExpiryTimer){clearInterval(sessionExpiryTimer);sessionExpiryTimer=null}
    renderSessionExpiry();
    if(sessionExpiresAt)sessionExpiryTimer=setInterval(renderSessionExpiry,1000);
}
// 背景タブではタイマーが間引かれるため、戻った時点で即時再描画する。
document.addEventListener('visibilitychange',()=>{if(!document.hidden)renderSessionExpiry()});
// 開発接続先はチャット整理用プロジェクトとは別。タブ内でチャット単位に保持する。
let connectionOptions={local:[],ssh:[]},connectionTicket=0,connectionKey=null;
let connectionIdentity=null,connectionLoading=false;
const connectionByChat=new Map();
function developmentChatKey(){return current||'new:'+projectId}
function showDevelopmentTargets(){
    const method=$('connectionMethod').value,target=$('connectionTarget');
    target.replaceChildren();
    if(method!=='none'){
        opt(target,'','対象プロジェクトを選択');
        for(const name of connectionOptions[method]||[])opt(target,name,name);
    }
    target.hidden=$('connectionTargetLabel').hidden=method==='none';
}
function syncDevelopmentConnection(blockedReason=null){
    const method=$('connectionMethod'),target=$('connectionTarget');
    if(!method||!target)return;
    const k=developmentChatKey();
    if(k!==connectionKey){
        connectionKey=k;
        const saved=connectionByChat.get(k)||{method:'none',target:''};
        method.value=[...method.options].some(o=>o.value===saved.method)?saved.method:'none';
        showDevelopmentTargets();
        target.value=[...target.options].some(o=>o.value===saved.target)?saved.target:'';
        if(saved.method!=='none'&&(method.value!==saved.method||!target.value)){
            $('connectionNotice').textContent='以前の接続先を利用できません。接続先またはチャットのみを選び直してください。';
        }
    }
    const reason=blockedReason||(connectionLoading?'接続先を取得中です':null);
    method.disabled=!!reason;
    target.disabled=!!reason||method.value==='none';
    method.title=reason||'開発接続方式を選択';
    // 方式だけ選んで対象が未選択の間は送信できない。aria-invalid と
    // title で対象欄を明示し、「次の送信から適用」と誤認させない
    // （タスクBA）。
    const targetMissing=method.value!=='none'&&!target.value;
    if(targetMissing)target.setAttribute('aria-invalid','true');
    else target.removeAttribute('aria-invalid');
    target.title=reason||(targetMissing
        ?'対象プロジェクトを選択してください。未選択の間は送信できません'
        :'接続先プロジェクトを選択');
    const area=$('developmentConnection');
    if(area){if(connectionLoading)area.setAttribute('aria-busy','true');
        else area.removeAttribute('aria-busy')}
}
// SSHでは送信ごとに対象プロジェクトのルート指示書を自動取得し、
// 確認できないターンは中断する。選択直後にその前提を
// 示し、送信して初めて中断理由に気付く形にしない（タスクBF）。
function developmentConnectionNotice(method,target){
    if(method!=='none'&&!target)
        return '対象プロジェクトを選択してください。選択するまで送信できません。';
    if(method==='ssh')
        return '選択した対象だけ操作します。次の送信から適用。送信ごとに「'+target+'」のルート指示書を自動取得し、確認できない場合はそのターンを中断します。';
    return '選択した対象だけ操作します。次の送信から適用。';
}
function rememberDevelopmentConnection(){
    const method=$('connectionMethod').value,target=$('connectionTarget').value;
    connectionByChat.set(developmentChatKey(),{method,target});
    // 対象未選択ではまだ送信できないため、適用済みと案内しない。
    $('connectionNotice').textContent=developmentConnectionNotice(method,target);
}
$('connectionMethod').onchange=()=>{showDevelopmentTargets();rememberDevelopmentConnection();syncDevelopmentConnection();
    // 方式を選んだら次の入力である対象欄へ移し、未選択のまま
    // 送信して初めて気付く経路を減らす（タスクBA）。
    if($('connectionMethod').value!=='none')$('connectionTarget').focus()};
$('connectionTarget').onchange=rememberDevelopmentConnection;
function selectedDevelopmentConnection(){
    if(connectionLoading)throw Error('接続先を取得中です');
    if($('developmentConnection').hidden)return {method:'none',target:null};
    const method=$('connectionMethod').value,target=$('connectionTarget').value;
    if(method==='none'){
        const saved=connectionByChat.get(developmentChatKey());
        if(saved&&saved.method!=='none')throw Error('以前の接続先を利用できません。接続方式を選び直してください');
        return {method:'none',target:null};
    }
    if(!target||!(connectionOptions[method]||[]).includes(target)){
        $('connectionTarget').setAttribute('aria-invalid','true');
        $('connectionTarget').focus();
        throw Error('対象プロジェクトを選択してください。');
    }
    return {method,target};
}
function setConnectionChoices(data){
    connectionOptions=data;
    const method=$('connectionMethod');method.replaceChildren();
    opt(method,'none','チャットのみ（接続なし）');
    for(const [value,label] of [['local','ローカル'],['ssh','SSH']]){
        opt(method,value,label+((data[value]||[]).length?'':'（利用可能な対象なし）'));
        method.lastElementChild.disabled=!(data[value]||[]).length;
    }
    for(const label of ['エージェント','GitHub']){
        opt(method,label,label+'（チャット連携未対応）');method.lastElementChild.disabled=true;
    }
    connectionKey=null;
    syncDevelopmentConnection();
}
async function refreshDevelopmentConnections(me){
    const ticket=++connectionTicket;
    const identity=me?JSON.stringify([me.kind,me.username,me.role]):null;
    if(identity!==connectionIdentity){connectionByChat.clear();connectionKey=null;connectionIdentity=identity}
    const area=$('developmentConnection');
    if(!Array.isArray(me?.categories)||!me.categories.includes('dev')||accountWithoutChat(me)){
        area.hidden=true;connectionLoading=false;connectionByChat.clear();connectionOptions={local:[],ssh:[]};connectionKey=null;return;
    }
    area.hidden=false;connectionLoading=true;
    $('connectionNotice').textContent='利用可能な接続先を取得中…';
    syncDevelopmentConnection();
    try{
        const data=await api('/api/chats/development-targets');
        if(ticket!==connectionTicket)return;
        // 応答が壊れていると生の英語エラーになったり、接続先が
        // 無いものとして欄が黙って消え、権限不足と区別できなかった。
        // 表示を書き換える前に検証する（タスクBY）。
        if(!data||typeof data!=='object'||Array.isArray(data)
            ||typeof data.can_develop!=='boolean'
            ||!Array.isArray(data.local)||!Array.isArray(data.ssh)
            ||[...data.local,...data.ssh].some(x=>typeof x!=='string'||!x))
            throw Error('接続先一覧の応答を読み取れませんでした');
        connectionLoading=false;
        if(!data.can_develop){area.hidden=true;connectionByChat.clear();connectionOptions={local:[],ssh:[]};return}
        setConnectionChoices(data);
        // 復元できなかった接続先の警告は、通常の適用案内で上書きしない。
        if(!$('connectionNotice').textContent.startsWith('以前の接続先'))
            $('connectionNotice').textContent=developmentConnectionNotice(
                $('connectionMethod').value,$('connectionTarget').value);
    }catch(err){
        if(ticket!==connectionTicket)return;
        connectionLoading=false;
        setConnectionChoices({local:[],ssh:[]});
        // 理由なしでは権限不足か接続失敗か分からず、対象が選べない
        // 状態とチャットのみで送る手順も示す（タスクBL）。
        $('connectionNotice').textContent='接続先一覧を取得できませんでした: '+err.message+'。ローカル／SSHの対象は選べません。接続とログイン・開発権限を確認してページを再読み込みしてください。チャットのみで送信する場合は、接続方式を「チャットのみ（接続なし）」へ選び直してください。';
    }
    if(typeof updateSendButton==='function')updateSendButton();
}
function renderAccount(me,notice=''){
    accountMe=me;
    refreshDevelopmentConnections(me);
    const individual=accountIndividual(me),admin=individual&&me.role==='admin';
    const categories=Array.isArray(me?.categories)?me.categories:[];
    const kind=me?.kind;
    const knownShared=['api_key','gateway_key','mcp_key'].includes(kind);
    const name=individual?me.username:knownShared?'共有キー接続':me?'認証方式不明':'未ログイン';
    $('accountName').textContent=name;
    $('accountKind').textContent=individual?(kind==='gateway_user'?'中継ユーザー':'直接ユーザー')+' / '+accountRoleLabel(me.role):knownShared?'個別アカウントではありません':me?'権限を確認できません':'ログインしてください';
    $('accountPermissions').replaceChildren();
    if(individual||knownShared)for(const k of categories){if(!accountPermissionLabels[k])continue;const span=document.createElement('span');span.textContent=accountPermissionLabels[k];$('accountPermissions').append(span)}
    if(me?.primary_problem){const warn=document.createElement('p');warn.setAttribute('role','alert');warn.textContent=me.primary_problem;$('accountPermissions').append(warn)}
    $('accountPermissions').hidden=!me?.primary_problem&&(!categories.length||!(individual||knownShared));
    $('accountSettings').hidden=!(individual||knownShared);
    $('accountUsers').hidden=!admin;
    // 本人だけの一覧なので、共有キーには出さない（§92）。
    $('localRules').hidden=!individual||!categories.includes('chat')||typeof localRulesDialog!=='function';
    // /remote への入口はこのアカウントメニュー内ボタン1つだけ（分類は
    // docs/設計/確定設計/画面の配置.md）。旧サイドバー「他PC設定」は管理者・開発者の
    // 両方に出ていたため、統合後も開発者が入口を失わない条件にする。
    const canRemote=individual&&categories.includes('remote');
    $('accountSystem').hidden=!canRemote;
    $('accountLogout').hidden=!(individual||knownShared);
    $('login').textContent=me?'ログイン方式・アカウント切替':'ログイン';
    // 権限で隠れる入口は、無いことだけでは理由が分からないため、
    // チャット利用者・共有キーでは表示されない範囲と依頼先を示す
    // （タスクCC）。
    const permissionNotice=individual&&me.role==='chat'
        ?'チャット利用者のため、開発接続・システム設定・ユーザー管理は表示されません。必要な場合は管理者にロール変更を依頼してください。'
        :accountWithoutChat(me)?'開発専用のアカウントです。チャットは使えません。必要な場合は管理者にロール変更を依頼してください。'
        :knownShared?'共有キー接続のため、システム設定・ユーザー管理は表示されません。個別アカウント（開発者／管理者）でログインすると表示されます。':'';
    $('accountNotice').textContent=notice||(admin&&kind==='gateway_user'?'ユーザー管理は直接接続で操作できます。':permissionNotice);
    updateSessionExpiry(me);
}
let accountRefreshTicket=0;
async function refreshRemoteLink(){
    // 初期化・アカウント設定・ユーザー管理が重なったとき、遅れて
    // 返った古い主体情報や古い失敗が新しいアカウント表示を
    // 上書きしないようにする（戻り値自体は呼び出し側へ返す）。
    const ticket=++accountRefreshTicket;
    try{const me=await api('/api/auth/me');if(!validAccountMe(me))throw Error('アカウント情報の応答を読み取れませんでした');if(ticket===accountRefreshTicket)renderAccount(me);return me}
    catch(e){if(ticket===accountRefreshTicket)renderAccount(null,e.status===401?'認証が必要です':'アカウント情報を取得できません: '+e.message+'。接続とログインを確認して、ページを再読み込みしてください。');throw e}
}
// 開発専用のアカウントで開いたとき。使えない入力欄を並べず、行き先を示す。
function showChatClosed(){
    $('status').textContent='開発専用のアカウント';
    const note=document.createElement('p'),open=document.createElement('button');
    note.textContent='このアカウントではチャットを使えません。ジョブの実行と確認は「開発ジョブ」で行えます。';
    open.type='button';open.textContent='開発ジョブを開く';open.onclick=()=>$('devJobs').click();
    $('messages').replaceChildren(note,open);
    document.querySelector('.composer').style.display='none';
    for(const id of ['project','addProject','new','importChat','chatSearch'])$(id).disabled=true;
}
async function init(){
    // 主体表示の取得失敗（401以外）でチャット自体を開けなくしない。
    try{await refreshRemoteLink()}
    catch(e){
        if(e.status===401){signedIn=false;$('status').textContent='認証が必要';$('login').click();return}
    }
    if(accountWithoutChat(accountMe)){signedIn=true;showChatClosed();return}
    // check() は失敗を内部で表示して投げないため、ここへ来るのは
    // プロジェクト・チャット一覧の取得失敗。生エラーだけを状態欄へ
    // 出すと何が表示できていないか分からない（タスクBN）。
    try{signedIn=true;await loadProjects();await check()}
    catch(e){
        if(e.status===401){signedIn=false;$('status').textContent='認証が必要';renderAccount(null,'認証が必要です');$('login').click()}
        else{
            $('status').textContent='一覧を取得できませんでした';
            $('status').title=e.message;
            $('accountNotice').textContent='プロジェクト・チャット一覧を取得できませんでした: '+e.message+'。接続とログインを確認して、ページを再読み込みしてください。';
        }
    }
}
$('accountSettings').onclick=async()=>{
    if(busy||uploading||$('accountSettings').disabled)return;
    $('accountSettings').dataset.accountBusy='1';$('accountSettings').disabled=true;if(typeof updateSendButton==='function')updateSendButton();
    const ticket=beginModalOpen();
    try{
        const me=await refreshRemoteLink();
        if(!modalOpenCurrent(ticket))return;
        const detail=[accountText(accountIndividual(me)?'ユーザー：'+me.username+' / '+accountRoleLabel(me.role):'共有キー接続（個別アカウントではありません）'),
            accountText('権限カテゴリ：'+(me.categories||[]).map(k=>accountPermissionLabels[k]||k).join('、')),
            accountText('権限カテゴリがあっても、資源割当や接続方式によって操作は制限されます。')];
        if(typeof me.session_expires_at==='number')detail.push(accountText('セッション期限：'+new Date(me.session_expires_at*1000).toLocaleString('ja-JP')));
        if(accountIndividual(me)&&typeof accountConnections==='function')detail.push(await accountConnections());
        if(!modalOpenCurrent(ticket))return;
        if(me.kind!=='user'){accountReadonly('アカウント設定',[...detail,accountText('パスワード変更は設置PCまたは許可ネットワークからの直接ユーザーログインで行ってください。')]);return}
        const [a,currentPassword]=field('現在のパスワード','input',''),[b,newPassword]=field('新しいパスワード（8〜256文字）','input',''),[c,again]=field('新しいパスワード（確認）','input','');
        for(const [el,auto,hint] of [[currentPassword,'current-password','next'],[newPassword,'new-password','next'],[again,'new-password','go']]){el.type='password';el.autocomplete=auto;el.enterKeyHint=hint;el.required=true;el.maxLength=256}
        newPassword.minLength=again.minLength=8;
        const checkNewPassword=()=>{setFieldValidity(newPassword,newPassword.value&&newPassword.value.length<8?'新しいパスワードは8〜256文字です（現在'+newPassword.value.length+'文字）':'');setFieldValidity(again,again.value&&again.value!==newPassword.value?'新しいパスワード（確認）が一致しません。確認欄を入力し直してください':'')};
        newPassword.oninput=checkNewPassword;again.oninput=checkNewPassword;
        show('アカウント設定',[...detail,a,b,c,accountText('保存すると、ほかの端末のログインと、つないだ外部アプリは切れます。')],async()=>{
            if(newPassword.value!==again.value){again.setAttribute('aria-invalid','true');throw Error('新しいパスワード（確認）が一致しません。確認欄を入力し直してください。')}again.removeAttribute('aria-invalid');
            updateSessionExpiry(await api('/api/auth/password',{method:'POST',body:JSON.stringify({current_password:currentPassword.value,new_password:newPassword.value})}));
            currentPassword.value=newPassword.value=again.value='';$('accountNotice').textContent='パスワードを変更しました。';
        },{trackUnsaved:true});
    }catch(e){if(modalOpenCurrent(ticket))$('accountNotice').textContent='アカウント設定を開けませんでした: '+e.message+'。'}finally{delete $('accountSettings').dataset.accountBusy;if(typeof updateSendButton==='function')updateSendButton();else $('accountSettings').disabled=false}
};
$('accountLogout').onclick=async()=>{
    if(busy||uploading||$('accountLogout').disabled||(($('input').value.trim()||attached.length)&&!confirm('ログアウトしますか？未送信の下書きは消えます。')))return;
    $('accountLogout').dataset.accountBusy='1';$('accountLogout').disabled=true;if(typeof updateSendButton==='function')updateSendButton();
    try{
        if(remoteWeb){const r=await directFetch(appPath('/session'),{method:'DELETE'});if(!r.ok)throw await responseError(r)}
        else{
            // キーとCookieの両方を消す。旧主体のキャッシュは再読込で破棄する。
            const r=await directFetch(appPath('/api/auth/logout'),{method:'POST',headers:bearer()});if(!r.ok)throw await responseError(r);
            localStorage.removeItem(keySlot);sessionStorage.removeItem(keySlot);key='';
        }
        location.reload();
    }catch(e){delete $('accountLogout').dataset.accountBusy;if(typeof updateSendButton==='function')updateSendButton();else $('accountLogout').disabled=false;$('accountNotice').textContent='ログアウトできませんでした: '+e.message+'。'}
};
// システム設定（他PC設定）画面への唯一の入口。戻る導線は遷移先の
// 「← Local AI Studio」リンクが担う。
$('accountSystem').onclick=()=>{if(busy||uploading||$('accountSystem').disabled)return;location.href=appPath('/remote')};
async function openAccountUsers(deletedName='',savedName=''){
    if(busy||uploading||$('accountUsers').disabled)return;
    $('accountUsers').dataset.accountBusy='1';$('accountUsers').disabled=true;if(typeof updateSendButton==='function')updateSendButton();
    const ticket=beginModalOpen();
    try{
        const me=await refreshRemoteLink();
        if(!modalOpenCurrent(ticket))return;
        if(!accountIndividual(me)||me.role!=='admin')throw Error('管理者権限が必要です。');
        if(me.kind!=='user'){accountReadonly('ユーザー管理',[accountText('ユーザー管理は許可ネットワークからの直接接続専用です。設置PC側のLocal AI Studioを開いてください。')]);return true}
        const data=await api('/api/auth/users');
        if(!modalOpenCurrent(ticket))return;
        // 応答が壊れていると「登録済みユーザーはまだいません」と
        // 誤表示し、ロール無しのまま登録へ進めた。描画前に検証する
        // （タスクBV）。
        if(!data||typeof data!=='object'||!Array.isArray(data.users)||data.users.some(u=>!u||typeof u.username!=='string'||typeof u.role!=='string')||!Array.isArray(data.roles))throw Error('ユーザー一覧の応答を読み取れませんでした');
        const roles=data.roles.filter(r=>['admin','operator','developer','chat'].includes(r));
        if(!roles.length)throw Error('ユーザー一覧の応答を読み取れませんでした');
        const list=document.createElement('div');list.className='accountUserList';
        // 削除中は全行の編集・削除と登録を止める。openEdit は先に
        // modal を閉じるため、閉鎖で modalSaving が解けて編集画面を
        // 開けてしまい、削除完了時の close が編集入力を消していた。
        const userActionButtons=[];
        const isPrimary=user=>!!user&&user.username===data.primary?.username;
        const openEdit=user=>{
            if(modalSaving)return;
            $('modal').close();
            const [a,name]=field('ユーザー名','input',user?.username||''),[b,role]=field('ロール','select',''),[c,password]=field(user?'新しいパスワード（変更しない場合は空欄）':'パスワード（8〜256文字）','input','');
            name.required=true;name.readOnly=!!user;name.maxLength=64;name.autocomplete='off';name.enterKeyHint='next';name.autocapitalize='off';name.setAttribute('autocorrect','off');name.spellcheck=false;name.pattern='[A-Za-z0-9][A-Za-z0-9._-]{0,63}';
            for(const r of roles)opt(role,r,accountRoleLabel(r)+' ('+r+')');role.value=user?.role||'chat';
            password.type='password';password.autocomplete='new-password';password.enterKeyHint='go';password.minLength=8;password.maxLength=256;password.required=!user;
            name.oninput=()=>setFieldValidity(name,name.value&&!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name.value)?'ユーザー名は英数字で開始し、英数字・.・_・-で64文字以内にしてください':'');
            password.oninput=()=>setFieldValidity(password,password.value&&password.value.length<8?'パスワードは8〜256文字です（現在'+password.value.length+'文字）':'');
            const fields=[a,b,c];
            let disabled=null;
            if(user){const label=document.createElement('label');disabled=document.createElement('input');disabled.type='checkbox';disabled.checked=!!user.disabled;label.append(disabled,document.createTextNode(' 無効化'));fields.push(label)}
            if(isPrimary(user)){role.disabled=disabled.disabled=true;fields.push(accountText('消せない管理者です。ここで変えられるのはパスワードだけです。別の人に替えるときは、設置PCの reset-admin.bat を開いてください。'))}
            else fields.push(accountText('保存すると、この人がログイン中の端末はログアウトされます。'));
            show(user?'ユーザー編集':'ユーザー登録',fields,async()=>{
                // 使っている人の権限が変わるときだけ聞く。登録はボタンで足りる。
                if(user&&(role.value!==user.role||disabled.checked!==!!user.disabled)&&!confirm(name.value+' を '+accountRoleLabel(role.value)+(disabled.checked?'・無効':'')+' に変更しますか？ログイン中の端末はログアウトされます。'))throw Error('操作を取り消しました。');
                const body={confirm:true};if(password.value)body.password=password.value;
                if(!isPrimary(user)){body.role=role.value;if(user)body.disabled=disabled.checked;else body.username=name.value}
                await api('/api/auth/users'+(user?'/'+encodeURIComponent(user.username):''),{method:user?'PATCH':'POST',body:JSON.stringify(body)});
                password.value='';
                if(user?.username===me.username){location.reload();return}
                // 削除時と同様に一覧へ戻る。閉じたままだと結果確認と
                // 続けての管理に「ユーザー管理」の開き直しが要る（タスクBQ）。
                const savedName=name.value;
                return async()=>{if(await openAccountUsers('',savedName))$('accountNotice').textContent='ユーザー「'+savedName+'」を保存しました。'};
            },{trackUnsaved:true});
        };
        for(const u of data.users){
            const row=document.createElement('div');row.className='accountUserRow';
            const info=accountText(u.username+' / '+accountRoleLabel(u.role)+(u.disabled?' / 無効':' / 有効')+(isPrimary(u)?' / 消せない管理者':''));
            const edit=accountButton('編集',()=>openEdit(u),'ユーザー「'+u.username+'」を編集');
            const del=accountButton('削除',async()=>{
                if(del.disabled||modalSaving||!confirm('ユーザー '+u.username+' を削除しますか？ 既存データは自動移管しません。この操作は取り消せません。'))return;
                // 削除中は全行の編集・削除と登録が押せない理由も示す。
                // 従来は無効化だけで title が対象名のまま残り、なぜ
                // 押せないか分からなかった（タスクAW）。元の title は
                // dataset へ退避し、失敗時にそのまま戻す。
                for(const x of userActionButtons){x.disabled=true;x.dataset.userBusyTitle=x.title;x.title='ユーザー「'+u.username+'」を削除中です。完了を待ってください'}
                list.setAttribute('aria-busy','true');
                setModalActionBusy(true);
                try{await api('/api/auth/users/'+encodeURIComponent(u.username),{method:'DELETE'});if(u.username===me.username){location.reload();return}setModalActionBusy(false);$('modal').close();if(await openAccountUsers(u.username))$('accountNotice').textContent='ユーザー「'+u.username+'」を削除しました。'}
                catch(e){for(const x of userActionButtons){x.disabled=false;x.title=x.dataset.userBusyTitle||'';delete x.dataset.userBusyTitle}list.removeAttribute('aria-busy');setModalActionBusy(false);$('modalBody').querySelector('[role=alert]').textContent='ユーザー「'+u.username+'」を削除できませんでした: '+e.message+'。';$('modalBody').querySelector('[role=alert]').hidden=false}
            },'ユーザー「'+u.username+'」を削除');row.append(info);
            // 消せない管理者は削除できず、編集できるのも本人だけ（§90）。
            if(!isPrimary(u)||u.username===me.username){userActionButtons.push(edit);row.append(edit)}
            if(!isPrimary(u)){userActionButtons.push(del);row.append(del)}
            list.append(row)
        }
        if(!data.users.length)list.append(accountText('登録済みユーザーはまだいません。「＋ ユーザー登録」から追加してください。'));
        const registerUser=accountButton('＋ ユーザー登録',()=>openEdit(null),'新しいユーザーを登録');
        userActionButtons.push(registerUser);
        const fields=[accountText('登録済みユーザーとロール'),list,registerUser];
        if(data.primary?.reason){const warn=accountText(data.primary.reason);warn.setAttribute('role','alert');fields.unshift(warn)}
        if(data.primary&&typeof accountInvites==='function')fields.push(await accountInvites(data));
        if(!modalOpenCurrent(ticket))return;
        accountReadonly('ユーザー管理',fields);
        // 保存直後は対象ユーザーの行へフォーカスを移し、結果をその場で
        // 確認して続けて管理できるようにする（タスクBQ）。
        if(savedName){const target=[...list.querySelectorAll('button')].find(b=>b.getAttribute('aria-label')==='ユーザー「'+savedName+'」を編集');if(target)target.focus({preventScroll:true})}
        return true;
    }catch(e){if(modalOpenCurrent(ticket))$('accountNotice').textContent=deletedName?'ユーザー「'+deletedName+'」の削除は完了しましたが、ユーザー一覧を再表示できませんでした: '+e.message+'。削除を押し直す必要はありません。接続とログインを確認して、「ユーザー管理」をもう一度開いてください。':savedName?'ユーザー「'+savedName+'」の保存は完了しましたが、ユーザー一覧を再表示できませんでした: '+e.message+'。保存を押し直す必要はありません。接続とログインを確認して、「ユーザー管理」をもう一度開いてください。':'ユーザー管理を開けませんでした: '+e.message+'。';return false}finally{delete $('accountUsers').dataset.accountBusy;if(typeof updateSendButton==='function')updateSendButton();else $('accountUsers').disabled=false}
}
$('accountUsers').onclick=openAccountUsers;
$('login').onclick=()=>{
    if(busy||uploading)return;
    const [label,input]=field(remoteWeb?'Web UI 接続用キー または ログインコード':'自宅PCの api-key.txt の値','input',key);
    input.type='password';input.autocomplete='current-password';input.enterKeyHint='go';
    const [userLabel,userInput]=field('ユーザー名（ユーザーログインの場合）','input','');
    userInput.autocomplete='username';userInput.enterKeyHint='next';userInput.autocapitalize='off';userInput.setAttribute('autocorrect','off');userInput.spellcheck=false;userInput.setAttribute('aria-describedby','loginUserHint');
    const [passLabel,passInput]=field('パスワード（ユーザーログインの場合）','input','');
    passInput.type='password';passInput.autocomplete='current-password';passInput.enterKeyHint='go';passInput.setAttribute('aria-describedby','loginUserHint');
    const userHint=document.createElement('small');userHint.id='loginUserHint';
    userHint.textContent='ユーザー名とパスワードを入れた場合はユーザーログインになり、ロール（チャット利用者／開発者／管理者）の範囲で使えます。キー欄は空で構いません。';
    const fields=[label,userLabel,passLabel,userHint];
    if(remoteWeb){
        const keyHint=document.createElement('small');keyHint.id='loginKeyHint';input.setAttribute('aria-describedby','loginKeyHint');
        keyHint.textContent='設置PCの runtime/keys/web-ui-connection-key.txt の内容か、自宅PCの「APIキー設定」で表示した8桁のログインコードを入力してください。';
        fields.push(keyHint);
    }
    if((!remoteWeb&&key&&!accountIndividual(accountMe))||(remoteWeb&&signedIn&&accountMe?.kind==='gateway_key')){
        // Phone login without pasting the key: show a short-lived 8-digit code (login_code.py).
        // Home PC asks Studio; a browser signed in through the home server asks the relay.
        const phone=document.createElement('button');
        phone.type='button';phone.textContent='スマホ用ログインコードを表示';
        const out=document.createElement('p');out.hidden=true;
        phone.onclick=async()=>{
            if(phone.disabled||modalSaving)return;
            phone.disabled=true;setModalActionBusy(true);
            try{
                let r;
                if(remoteWeb){
                    const response=await directFetch(appPath('/session/code'));
                    if(!response.ok)throw await responseError(response);
                    r=await response.json();
                }else r=await api('/api/remote-login-code');
                // 応答が壊れていると r.code.slice で生の英語エラーに
                // なった。コードだけ発行済みの可能性も示す（タスクBV）。
                if(!r||typeof r.code!=='string'||r.code.length<8||!Number.isFinite(r.expires)||typeof r.url!=='string')throw Error('ログインコードの応答を読み取れませんでした。コードだけ発行されている可能性があるため、もう一度押して新しいコードを表示してください');
                const until=new Date(r.expires*1000).toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
                out.textContent='ログインコード: '+r.code.slice(0,4)+' '+r.code.slice(4)+'（'+until+' まで有効・1回限り。押すたびに新しいコードになる）。ログインしたい端末で '+r.url+' を開き、「APIキー設定」に入力してください。';
            }catch(err){out.textContent='ログインコードを表示できませんでした: '+err.message+'。'}finally{phone.disabled=false;setModalActionBusy(false)}
            out.hidden=false;
        };
        fields.push(phone,out);
        if(!remoteWeb){
            const forget=document.createElement('button');
            forget.type='button';forget.textContent='このPCに記憶したキーを消す';
            forget.onclick=()=>{if(modalSaving)return;localStorage.removeItem(keySlot);sessionStorage.removeItem(keySlot);key='';location.reload()};
            fields.push(forget);
        }
    }
    if(remoteWeb&&signedIn){
        const logout=document.createElement('button');
        logout.type='button';logout.textContent='ログアウト';
        logout.onclick=async()=>{
            // ログアウト中はログイン送信・ログインコード表示と重ねない。
            // 成功時は再読込までロックを解かず、失敗時だけ戻す。
            if(logout.disabled||modalSaving)return;
            logout.disabled=true;setModalActionBusy(true);
            const submit=$('modalForm').querySelector('button[type=submit]');
            if(submit)submit.disabled=true;
            try{
                const response=await directFetch(appPath('/session'),{method:'DELETE'});
                if(!response.ok)throw await responseError(response);
                location.reload();
            }catch(err){
                logout.disabled=false;setModalActionBusy(false);
                if(submit)submit.disabled=false;
                const feedback=$('modalBody').querySelector('[role=alert]');
                feedback.textContent='ログアウトできませんでした: '+err.message+'。';feedback.hidden=false;
            }
        };
        fields.push(logout);
    }
    if(!remoteWeb&&signedIn&&!key){
        const logout=document.createElement('button');
        logout.type='button';logout.textContent='ユーザーログアウト';
        logout.onclick=async()=>{
            if(logout.disabled||modalSaving)return;
            logout.disabled=true;setModalActionBusy(true);
            const submit=$('modalForm').querySelector('button[type=submit]');
            if(submit)submit.disabled=true;
            try{
                const response=await directFetch('/api/auth/logout',{method:'POST'});
                if(!response.ok)throw await responseError(response);
                location.reload();
            }catch(err){logout.disabled=false;setModalActionBusy(false);if(submit)submit.disabled=false;alert('ログアウトできませんでした: '+err.message+'。')}
        };
        fields.push(logout);
    }
    for(const el of [input,userInput,passInput])el.addEventListener('input',()=>el.removeAttribute('aria-invalid'));
    show('ログイン・接続方式の切替',fields,async()=>{
        const username=userInput.value.trim();
        // 片方だけの入力をサーバーへ送ったり、パスワードだけを
        // 黙って無視してキー接続へ進めたりせず、不足欄を示す
        // （タスクCC）。モーダル共通処理が凍結解除後に
        // aria-invalid の欄へフォーカスを戻す。
        for(const el of [input,userInput,passInput])el.removeAttribute('aria-invalid');
        if(username&&!passInput.value){passInput.setAttribute('aria-invalid','true');throw Error('パスワードを入力してください。ユーザーログインにはユーザー名とパスワードの両方が必要です。')}
        if(!username&&passInput.value){userInput.setAttribute('aria-invalid','true');throw Error('ユーザー名を入力してください。パスワードだけではログインできません（キー接続の場合はパスワード欄を空にしてください）。')}
        if(username){
            // ユーザーログイン。直接接続は Studio の /api/auth/login、中継経由は
            // 中継の /session へ JSON で送る。どちらも Cookie セッションになる。
            const url=remoteWeb?appPath('/session'):'/api/auth/login';
            const response=await directFetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username,password:passInput.value})});
            if(!response.ok)throw await responseError(response);
            if(!remoteWeb){key='';localStorage.removeItem(keySlot);sessionStorage.removeItem(keySlot)}
            passInput.value='';$('input').value='';drafts.clear();resetChat();location.reload();
            return;
        }
        const raw=input.value.trim();
        if(!raw){input.setAttribute('aria-invalid','true');throw Error('APIキーか、ユーザー名とパスワードを入力してください。')}
        // A login code may be typed with spaces, hyphens or full-width digits ("１２３４ ５６７８").
        const folded=raw.normalize('NFKC');
        const entered=remoteWeb&&/^[0-9\s-]+$/.test(folded)?folded.replace(/[\s-]/g,''):raw;
        if(remoteWeb){
            const response=await directFetch(appPath('/session'),{method:'POST',headers:{Authorization:'Bearer '+entered}});
            if(!response.ok)throw await responseError(response);
        }else{
            const previous=key;key=entered;
            try{await api('/api/chats')}
            catch(err){key=previous;throw err}
            localStorage.setItem(keySlot,key);sessionStorage.removeItem(keySlot);
        }
        input.value='';$('input').value='';drafts.clear();resetChat();location.reload();
    },{submitLabel:'ログイン'});
};
