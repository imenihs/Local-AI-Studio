// 入力欄まわり（設計ID N、§119）: ↑↓で前に送った文を出す、送った質問のコピーと編集、
// 編集の前後のやり取りの切り替え。
// 読み込み順は index.html の <script> 並びで固定し、トップレベルの宣言を全ファイルで共有する。

// --- ↑↓で、前に送った文を出す ---
// 今のチャットの分が先で、その後ろにほかのチャットの分が続く。打ちかけの文を消さない
// よう、空の欄か、出した文を直していないときだけ働く。それ以外の↑↓はカーソル移動。
let recall=null,recallBusy=false;
async function olderInput(state){
    while(state.at+1>=state.list.length&&state.more){
        const page=await api('/api/chats/inputs?chat='+encodeURIComponent(state.chat||'')+'&offset='+state.offset);
        if(!page||!Array.isArray(page.inputs))throw Error('応答を読み取れませんでした');
        state.offset+=page.inputs.length;state.more=!!page.more&&page.inputs.length>0;
        for(const text of page.inputs)if(typeof text==='string'&&!state.list.includes(text))state.list.push(text);
    }
    if(state.at+1<state.list.length)state.at++;
    return state.at<0?null:state.list[state.at];
}
$('input').addEventListener('keydown',async e=>{
    const up=e.key==='ArrowUp';
    if((!up&&e.key!=='ArrowDown')||e.isComposing||e.shiftKey||e.ctrlKey||e.altKey||e.metaKey)return;
    const box=$('input'),atEnd=box.selectionStart===box.value.length;
    const walking=!!recall&&recall.chat===current&&recall.shown===box.value&&atEnd&&!!box.value;
    if(!walking&&(!up||box.value))return;
    e.preventDefault();
    if(recallBusy)return;
    if(!walking)recall={chat:current,list:[],at:-1,offset:0,more:true,shown:''};
    const state=recall;
    let text='';
    if(up){
        recallBusy=true;
        try{text=await olderInput(state)}
        catch(err){$('uploadStatus').textContent='前に送った文を取得できませんでした: '+err.message;return}
        finally{recallBusy=false}
        // 待っている間に、打ち始めたり別のチャットへ移ったりしたら出さない。
        if(text===null||state!==recall||current!==state.chat||box.value!==state.shown)return;
    }else if(--state.at>=0)text=state.list[state.at];
    else recall=null;
    state.shown=box.value=text;
    box.setSelectionRange(text.length,text.length);
    box.scrollTop=box.scrollHeight;
    $('uploadStatus').textContent='';
    updateSendButton();
});

// --- 送った質問のコピーと編集 ---
// 画面の発言から、添付名などの飾りを除いた元の文を引く。
const sentMessages=new WeakMap();
let editing=null;
function toolButton(text,label,run){
    const b=document.createElement('button');
    b.type='button';b.textContent=text;b.title=label;b.setAttribute('aria-label',label);b.onclick=run;
    return b;
}
function sentMessage(el,message){
    sentMessages.set(el,message);
    el.querySelector('.sentTools')?.remove();
    const tools=document.createElement('div');tools.className='sentTools';
    const v=message.versions;
    if(v){
        const go=(ident,label)=>{const b=toolButton(label[0],label[1],()=>chooseVersion(ident,b));b.dataset.version=ident||'';return b};
        const at=document.createElement('span');at.textContent=v.index+' / '+v.count;
        tools.append(go(v.previous,['‹','編集する前のやり取りへ戻す']),at,go(v.next,['›','編集した後のやり取りへ進む']));
    }
    const copy=toolButton('コピー','この質問をコピー',async()=>{
        clearTimeout(copy.timer);
        try{await navigator.clipboard.writeText(message.text);copy.textContent='コピー済み'}
        catch(err){alert('コピーできませんでした: '+((err&&err.message)||err)+'。文を選択してコピーしてください。');return}
        copy.timer=setTimeout(()=>copy.textContent='コピー',2000);
    });
    const edit=toolButton('編集','この質問を編集して送り直す',()=>beginEdit(el));
    edit.dataset.edit='1';
    tools.append(copy,edit);el.append(tools);
    syncSentTools();
}
// 生成中や読み込み中に、送る先が入れ替わる操作をさせない。
function sentToolsReason(){
    return busy?'生成中は使えません。停止するか完了を待ってください'
        :uploading||importingChat||loadingHistory||deletingProject?'読み込みや添付が終わるまで使えません':null;
}
function syncSentTools(){
    const reason=sentToolsReason();
    for(const b of document.querySelectorAll('.sentTools [data-edit],.sentTools [data-version]')){
        const saved=!!b.closest('.msg').dataset.id;
        b.disabled=!!reason||(b.dataset.edit?!saved:!b.dataset.version);
        b.title=reason?reason:b.getAttribute('aria-label');
    }
}
function showEditBar(){
    $('editBar').hidden=!editing;
    if(!editing)return;
    $('editText').textContent='送った質問を編集中。送信すると、ここから後のやり取りが新しい回答に替わる（質問の下の「‹」で元に戻せる）。'
        +(editing.acted?'前の回答で始めた操作は、取り消されない。':'')
        +(editing.lost.length?'削除済みの添付は付かない: '+editing.lost.join('、')+'。':'');
}
async function beginEdit(el){
    const message=sentMessages.get(el),id=Number(el.dataset.id);
    if(!message||!id||sentToolsReason())return;
    cancelEdit();
    const chat=current;
    let files=message.attachments||[],lost=[];
    if(files.length){
        try{
            const alive=new Set((await api('/api/chats/'+chat+'/attachments')).map(x=>x.id));
            lost=files.filter(x=>!alive.has(x.id)).map(x=>x.name);files=files.filter(x=>alive.has(x.id));
        }catch(err){alert('この質問の添付を確認できませんでした: '+err.message+'。');return}
        if(current!==chat||sentToolsReason())return;
    }
    let acted=false;
    for(let next=el.nextElementSibling;next;next=next.nextElementSibling)acted=acted||next.textContent.includes('【ツール実行記録】');
    editing={id,chat,text:message.text,draft:$('input').value,attached,acted,lost};
    attached=files.map(x=>({...x}));drawChips();
    $('input').value=message.text;recall=null;
    showEditBar();updateSendButton();
    $('input').focus();$('input').setSelectionRange(message.text.length,message.text.length);
}
// 編集をやめて、編集の前に打っていた文と添付へ戻す。keep なら、直した文も下書きに残す。
function cancelEdit(keep=false){
    if(!editing)return;
    const edit=editing,typed=$('input').value;editing=null;
    $('input').value=[edit.draft,keep&&typed!==edit.text?typed:''].filter(Boolean).join('\n\n');
    attached=edit.attached;saveDraft();drawChips();showEditBar();updateSendButton();
}
$('cancelEdit').onclick=()=>{cancelEdit();$('input').focus()};
$('input').addEventListener('keydown',e=>{
    if(e.key==='Escape'&&editing&&!e.isComposing){e.preventDefault();e.stopPropagation();cancelEdit()}
});
// 編集した質問から後ろを画面から外す。until（作りかけの表示）から後ろは残す。
function dropReplaced(id,until=null){
    const all=[...$('messages').children],at=all.findIndex(x=>Number(x.dataset.id)>=id),end=until?all.indexOf(until):all.length;
    if(at>=0)for(const x of all.slice(at,end<0?all.length:end))x.remove();
}
// 編集した質問の送信が終わった後。会話に入らなかったら、元のやり取りと編集中の欄へ戻す。
async function finishEdit(edit,v,text){
    if(current!==edit.chat)return;
    if(!v.userMsg.dataset.id){
        try{await showHistory()}catch{return}
        loadPlan(edit.chat);
        $('messages').append(v.reply);bottom();
        if(stopFailed)return;
        editing=edit;attached=edit.sent;drawChips();
        $('input').value=text;showEditBar();updateSendButton();
        return;
    }
    if(!$('input').value)$('input').value=edit.draft;
    if(!attached.length)attached=edit.attached;
    drafts.delete(edit.chat);drawChips();updateSendButton();loadPlan(edit.chat);
    try{
        const id=Number(v.userMsg.dataset.id),page=await api('/api/chats/'+edit.chat+'/messages?after='+(id-1));
        const saved=page.messages.find(m=>m.id===id);
        if(saved&&v.userMsg.isConnected)sentMessage(v.userMsg,{text:saved.content,attachments:saved.attachments||[],versions:saved.versions});
    }catch{/* 切り替えの印だけが出ない。開き直すと出る。 */}
}
async function chooseVersion(ident,button){
    if(!ident||button.disabled||sentToolsReason())return;
    cancelEdit(true);
    const chat=current;
    for(const b of document.querySelectorAll('.sentTools [data-version]'))b.disabled=true;
    try{
        const {after}=await api('/api/chats/'+chat+'/versions/'+ident,{method:'POST'});
        if(current!==chat)return;
        await showHistory();loadPlan(chat);
        const first=()=>[...$('messages').children].find(x=>Number(x.dataset.id)>after);
        // 続きが長いと、切り替えた質問が最新の20件に入らない。
        if(older!==null&&Number($('messages').firstElementChild?.dataset.id)>after)await showHistory('?after='+after);
        first()?.scrollIntoView({block:'nearest'});
        first()?.querySelector('[data-version]:not(:disabled)')?.focus({preventScroll:true});
    }catch(err){alert('切り替えられませんでした: '+err.message+'。')}
    finally{syncSentTools()}
}
