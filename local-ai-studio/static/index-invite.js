// 「ユーザー管理」の中の招待（§90）。リンクは作った直後だけ表示できる。
async function accountInvites(data){
    const box=document.createElement('section'),title=document.createElement('h3');
    title.textContent='招待';box.className='accountInvites';box.append(title);
    if(!data.can_invite){box.append(accountText('招待リンクを使うには、公開URLの設定が必要です。「＋ ユーザー登録」で追加してください。'));return box}
    const roles=data.roles.filter(r=>['admin','operator','developer','chat'].includes(r));
    const [label,role]=field('招待する人のロール','select','');
    for(const r of roles)opt(role,r,accountRoleLabel(r));
    role.value=roles.includes('chat')?'chat':roles[0];
    const list=document.createElement('div'),made=document.createElement('div'),notice=accountText('');
    list.className='accountUserList';made.hidden=true;notice.setAttribute('role','status');
    const [linkLabel,link]=field('招待リンク（1回だけ使えます）','input','');
    link.readOnly=true;link.onfocus=()=>link.select();
    const copy=accountButton('リンクをコピー',async()=>{
        try{await navigator.clipboard.writeText(link.value);notice.textContent='コピーしました。'}
        catch{link.focus();notice.textContent='コピーできませんでした。選択された文字を、手でコピーしてください。'}
    });
    made.append(linkLabel,accountText('この画面を閉じると、リンクはもう表示できません。'),copy);
    async function refresh(){
        const found=await api('/api/auth/invitations');
        if(!found||!Array.isArray(found.invitations))throw Error('招待の一覧を読み取れませんでした');
        list.replaceChildren(...found.invitations.map(i=>{
            const row=document.createElement('div');row.className='accountUserRow';
            const until=new Date(i.expires*1000).toLocaleString('ja-JP',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
            const name=accountRoleLabel(i.role)+' / '+until+' まで';
            const cancel=accountButton('取り消す',async()=>{
                if(modalSaving)return;
                cancel.disabled=true;setModalActionBusy(true);
                try{await api('/api/auth/invitations/'+encodeURIComponent(i.id),{method:'DELETE'});if(made.dataset.id===i.id)made.hidden=true;notice.textContent='招待を取り消しました。';await refresh()}
                catch(e){cancel.disabled=false;notice.textContent='取り消せませんでした: '+e.message+'。'}
                finally{setModalActionBusy(false)}
            },'招待「'+name+'」を取り消す');
            row.append(accountText(name),cancel);return row;
        }));
    }
    const create=accountButton('招待リンクを作る',async()=>{
        if(modalSaving||create.disabled)return;
        // 管理者の招待は、使った人が利用者と設定をすべて変えられる。
        if(role.value==='admin'&&!confirm('管理者として招待しますか？ 相手は、利用者と設定を変えられるようになります。'))return;
        create.disabled=true;setModalActionBusy(true);
        try{
            const invite=await api('/api/auth/invitations',{method:'POST',body:JSON.stringify({role:role.value})});
            if(typeof invite?.url!=='string')throw Error('応答を読み取れませんでした。一覧から取り消して、作り直してください');
            link.value=invite.url;made.dataset.id=invite.id;made.hidden=false;notice.textContent='招待リンクを作りました。';link.focus();
        }catch(e){notice.textContent='招待リンクを作れませんでした: '+e.message+'。'}
        finally{create.disabled=false;setModalActionBusy(false)}
        try{await refresh()}catch(e){notice.textContent+='招待の一覧を表示できませんでした: '+e.message+'。'}
    });
    box.append(label,create,made,notice,list);
    try{await refresh()}catch(e){notice.textContent='招待の一覧を表示できませんでした: '+e.message+'。'}
    return box;
}
// 持ち主の無いチャットとプロジェクトを引き継ぐ（§123）。無ければ出さない。
function accountUnowned(data){
    const {chats=0,projects=0}=data.unowned||{},people=data.users.filter(u=>!u.disabled);
    if(!chats&&!projects||!people.length)return null;
    const what=[chats&&'チャット'+chats+'件',projects&&'プロジェクト'+projects+'件'].filter(Boolean).join('と');
    const box=document.createElement('section'),title=document.createElement('h3'),notice=accountText('');
    title.textContent='持ち主の無いデータ';box.className='accountUnowned';notice.setAttribute('role','alert');
    const [label,who]=field('引き継ぐ人','select','');
    for(const u of people)opt(who,u.username,u.username);
    const take=accountButton('引き継ぐ',async()=>{
        if(modalSaving||take.disabled||!confirm(what+'を '+who.value+' に引き継ぎますか？ 引き継ぐと、読めるのはその人だけになります。'))return;
        const name=who.value;
        take.disabled=true;setModalActionBusy(true);
        try{await api('/api/auth/users/'+encodeURIComponent(name)+'/unowned',{method:'POST',body:JSON.stringify({confirm:true})})}
        catch(e){take.disabled=false;notice.textContent='引き継げませんでした: '+e.message+'。';return}
        finally{setModalActionBusy(false)}
        $('modal').close();
        await refresh();
        if(await openAccountUsers())$('accountNotice').textContent=what+'を '+name+' に引き継ぎました。';
    });
    box.append(title,accountText(what+'は、作ったときの持ち主が記録されていないため、だれの画面にも出ません。'),label,take,notice);
    return box;
}
