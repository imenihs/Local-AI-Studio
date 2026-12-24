// ローカルルール（§92）。本人がチャットで話した決まりと覚え書きの一覧と、
// 回答の下に出す「変えた内容」「使った別のチャット」。
const localRuleKinds={rule:'決まり',note:'覚え書き'};
const localRuleActions={add:'ローカルルールに覚えました',edit:'ローカルルールを書き換えました',delete:'ローカルルールを消しました'};
const localRuleRange=rule=>!rule.project_id?'全部のチャット':rule.project?'プロジェクト「'+rule.project+'」':'消したプロジェクト（どのチャットにも効きません）';
// 別のプロジェクトのチャットは、プロジェクトの表示も合わせて切り替える。
async function openSourceChat(id){
    if(uploading||importingChat||loadingHistory||deletingProject)return;
    let chat=allChats.find(x=>x.id===id);
    if(!chat)try{chat=(await api('/api/chats')).find(x=>x.id===id)}catch(e){alert('チャットを開けませんでした: '+e.message+'。');return}
    if(!chat){alert('このチャットは、もうありません。');return}
    await detachRun();
    if((chat.project_id||'')!==projectId){projectId=chat.project_id||'';$('project').value=projectId;rememberProject();syncProjectButtons()}
    await load(id);
}
function localRuleUndo(change,done){
    const undo=accountButton('取り消す',async()=>{
        undo.disabled=true;
        try{const data=await api('/api/local-rules/changes/'+encodeURIComponent(change.id)+'/undo',{method:'POST'});change.undone=true;done('',data)}
        catch(e){undo.disabled=false;done('取り消せませんでした: '+e.message+'。')}
    },'この変更を取り消す');
    return undo;
}
function localRuleChangeText(change){
    return change.items.map(item=>localRuleActions[item.action]+'：'+item.body
        +(item.before.length?'（前の内容：'+item.before.join(' / ')+'）':'')).join('\n');
}
// 回答の下の控え。生成中の表示と、開き直した履歴の両方で使う。
function answerNotes(notes){
    const box=document.createElement('div');box.className='answerNotes';
    if(!notes||!Array.isArray(notes.changes)||!Array.isArray(notes.chats))return box;
    for(const change of notes.changes){
        const row=document.createElement('div'),text=accountText(''),result=accountText('');
        result.setAttribute('role','status');
        const draw=()=>{text.textContent=(change.undone?'取り消しました：':'')+localRuleChangeText(change)};
        draw();row.append(text);
        if(!change.undone){const undo=localRuleUndo(change,error=>{result.textContent=error;if(!error){undo.remove();draw()}});row.append(undo)}
        row.append(result);box.append(row);
    }
    if(notes.chats.length){
        const row=document.createElement('div');row.append(accountText('使った別のチャット：'));
        for(const chat of notes.chats)row.append(accountButton(chat.title,()=>openSourceChat(chat.id),'チャット「'+chat.title+'」を開く'));
        box.append(row);
    }
    return box;
}
async function localRulesDialog(){
    if(busy||uploading||$('localRules').disabled)return;
    const ticket=beginModalOpen();
    const valid=data=>{if(!data||!Array.isArray(data.rules)||!Array.isArray(data.changes))throw Error('一覧を読み取れませんでした');return data};
    let data;
    try{data=valid(await api('/api/local-rules'))}
    catch(e){if(modalOpenCurrent(ticket))alert('ローカルルールを表示できませんでした: '+e.message+'。');return}
    if(!modalOpenCurrent(ticket))return;
    const total=accountText(''),notice=accountText(''),list=document.createElement('div'),history=document.createElement('details'),title=document.createElement('summary'),changes=document.createElement('div');
    notice.setAttribute('role','status');list.className=changes.className='accountUserList localRuleList';
    title.textContent='最近の変更';history.append(title,changes);
    // 押した操作の結果を、その場の一覧へ反映する。
    async function change(name,path,options){
        if(modalSaving)return false;
        setModalActionBusy(true);
        try{data=valid(await api(path,options));notice.textContent='';draw();return true}
        catch(e){notice.textContent=name+'ませんでした: '+e.message+'。';return false}
        finally{setModalActionBusy(false)}
    }
    function editor(rule,row){
        const [bodyLabel,body]=field('本文（'+data.body_max+'字まで）','textarea',rule.body),[kindLabel,kind]=field('種類','select',''),[rangeLabel,range]=field('効く範囲','select','');
        for(const [value,label] of Object.entries(localRuleKinds))opt(kind,value,label+(value==='rule'?'（従う）':'（参考にする）'));
        opt(range,'','全部のチャット');for(const p of projects)opt(range,p.id,'プロジェクト「'+p.name+'」');
        kind.value=rule.kind;range.value=projects.some(p=>p.id===rule.project_id)?rule.project_id:'';body.maxLength=data.body_max;
        row.replaceChildren(bodyLabel,kindLabel,rangeLabel,
            accountButton('保存',()=>change('保存でき','/api/local-rules/'+encodeURIComponent(rule.id),{method:'PUT',body:JSON.stringify({body:body.value,kind:kind.value,project_id:range.value||null})})),
            accountButton('やめる',draw));
        body.focus();
    }
    function draw(){
        total.textContent=data.rules.length?data.used+' / '+data.limit+'字':'まだありません。チャットで「これからは〜して」のように言うと、AIがここに書きます。';
        list.replaceChildren(...data.rules.map(rule=>{
            const row=document.createElement('div'),body=accountText(rule.body),meta=accountText(localRuleKinds[rule.kind]+' / '+localRuleRange(rule));
            row.className='localRuleRow';meta.className='hint';row.append(body,meta);
            for(const source of rule.sources){
                const from=accountText((source.title?'「'+source.title+'」':'消したチャット')+'で '+source.date+' に覚えた：「'+source.quote+'」');from.className='hint';row.append(from);
                if(source.title)row.append(accountButton('元のチャットを開く',()=>{$('modal').close();openSourceChat(source.chat_id)},'元のチャット「'+source.title+'」を開く'));
            }
            row.append(accountButton('直す',()=>editor(rule,row),'「'+rule.body+'」を直す'),
                accountButton('消す',()=>change('消せ','/api/local-rules/'+encodeURIComponent(rule.id),{method:'DELETE'}),'「'+rule.body+'」を消す'));
            return row;
        }));
        history.hidden=!data.changes.length;
        changes.replaceChildren(...data.changes.map(item=>{
            const row=document.createElement('div'),who=item.actor==='ai'?'AI':'あなた';row.className='localRuleRow';
            row.append(accountText(new Date(item.created*1000).toLocaleString('ja-JP')+' '+who+(item.undone?'（取り消し済み）':'')+'\n'+localRuleChangeText(item)));
            if(!item.undone)row.append(accountButton('取り消す',()=>change('取り消せ','/api/local-rules/changes/'+encodeURIComponent(item.id)+'/undo',{method:'POST'}),'この変更を取り消す'));
            return row;
        }));
    }
    draw();
    show('ローカルルール',[accountText('あなたがチャットで話した決まりと覚え書きです。ほかのチャットにも効きます。見られるのは、あなただけです。'),total,notice,list,history],()=>{},{submitHidden:true});
}
$('localRules').onclick=localRulesDialog;
