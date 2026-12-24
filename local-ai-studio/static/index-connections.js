// 「アカウント設定」の中の、本人のログインでつないだ外部アプリ（§91）。
async function accountConnections(){
    const box=document.createElement('section'),title=document.createElement('h3'),list=document.createElement('div'),notice=accountText('');
    title.textContent='つないだ外部アプリ';box.className='accountConnections';list.className='accountUserList';notice.setAttribute('role','status');
    box.append(title,notice,list);
    const day=at=>new Date(at*1000).toLocaleDateString('ja-JP');
    async function refresh(){
        const found=await api('/api/auth/connections');
        if(!found||!Array.isArray(found.connections))throw Error('一覧を読み取れませんでした');
        box.hidden=!found.connections.length&&!notice.textContent;
        list.replaceChildren(...found.connections.map(item=>{
            const row=document.createElement('div');row.className='accountUserRow';
            const name=item.client+' / '+day(item.created)+' に許可 / 最後に使った日 '+day(item.last_used);
            const cut=accountButton('切る',async()=>{
                if(modalSaving||!confirm('「'+item.client+'」の接続を切りますか？ もう一度使うには、アプリ側で接続し直します。'))return;
                cut.disabled=true;setModalActionBusy(true);
                try{await api('/api/auth/connections/'+encodeURIComponent(item.id),{method:'DELETE'});notice.textContent='「'+item.client+'」の接続を切りました。';await refresh()}
                catch(e){cut.disabled=false;notice.textContent='接続を切れませんでした: '+e.message+'。'}
                finally{setModalActionBusy(false)}
            },'「'+item.client+'」の接続を切る');
            row.append(accountText(name),cut);return row;
        }));
    }
    // 前の版のサーバーには、この一覧が無い。
    try{await refresh()}catch(e){box.hidden=e.status===404;notice.textContent='つないだ外部アプリを表示できませんでした: '+e.message+'。'}
    return box;
}
