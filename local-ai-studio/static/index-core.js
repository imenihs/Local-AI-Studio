// 状態・認証ヘッダ・API 共通入口。画面全体で共有する変数と $ / api / msg / refresh を置く。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
// Local AI Studio チャット画面。サーバ API（app.py）との通信と表示だけを担い、生成・保存はサーバ側で行う。
// remoteWeb（中継経由）ではキーをブラウザに保持せずセッションに任せ、自宅直接接続時のみ Bearer キーを送る。
// ユーザー／モデル由来の文字列は原則 textContent で入れ、innerHTML はサーバ側で無害化済みの描画結果だけに使う。
const appBase=new URL('.',location.href).pathname;const appPath=path=>appBase+path.replace(/^\//,'');const remoteWeb=appBase!=='/';const keySlot='localai_key';if(remoteWeb)sessionStorage.removeItem('localai_key:'+appBase);const $=id=>document.getElementById(id);let attached=[],uploading=false,importingChat=false,deletingProject=false;let current=null,busy=false,controller=null,projectId='',projects=[],allChats=[];const drafts=new Map(); // 未送信下書きはメモリ内のみ保持する（共有PCへ残さない）。キーはチャットID、新規チャット分は 'new:'+projectId。
let key=remoteWeb?'':localStorage.getItem(keySlot)||sessionStorage.getItem(keySlot)||'';let signedIn=false;
// 認証ヘッダ生成。中継経由では送らない（セッション認証済みのため、キーを露出させない）。
function bearer(){return remoteWeb||!key?{}:{Authorization:'Bearer '+key}}
function auth(){return {...bearer(),'Content-Type':'application/json'}}
// エラー応答を日本語メッセージ化する。401 はキー確認を促し、status を保持して呼び出し側で分岐できるようにする。
// detail は文字列とは限らない（入力検証エラーは [{loc,msg}] の配列で返る）。
// 配列・オブジェクトのまま Error へ渡すと「[object Object]」や汎用文言になり、
// どの入力が悪いか分からなくなるため、項目名付きで読み取れる形へ整える。
function detailText(detail){
    if(typeof detail==='string')return detail;
    if(Array.isArray(detail)){
        return detail.map(item=>{
            if(typeof item==='string')return item;
            const field=Array.isArray(item?.loc)?item.loc.filter(x=>x!=='body').join('.'):'';
            const message=item?.msg||item?.message||'';
            return message?(field?field+': '+message:message):'';
        }).filter(Boolean).join('／');
    }
    if(detail&&typeof detail==='object')return detail.msg||detail.message||'';
    return '';
}
async function responseError(response){
    let detail;
    try{detail=(await response.json()).detail}catch{}
    // detailが無い応答（中継・プロキシ等）でも権限不足・対象なし・競合を
    // 「通信エラー」と誤認させず、確認先を示す（タスクBP）。
    const fallback=response.status===401?'APIキーを確認してください。':response.status===403?'この操作を行う権限がありません。ログイン中のアカウントと権限を確認してください。（HTTP 403）':response.status===404?'対象が見つかりませんでした。削除済みか、表示が古い可能性があります。ページを再読み込みして確認してください。（HTTP 404）':response.status===409?'ほかの操作と競合しました。表示を再読み込みして、現在の状態を確認してからもう一度お試しください。（HTTP 409）':response.status===429?'混み合っています。時間をおいてもう一度お試しください。（HTTP 429）':response.status>=500?'サーバー側でエラーが発生しました。時間をおいてもう一度お試しください。（HTTP '+response.status+'）':'通信エラー（HTTP '+response.status+'）';
    const message=detailText(detail);
    let err=Error(message?message:fallback);
    err.status=response.status;
    return err;
}
// API 共通入口。認証ヘッダ付与とエラー変換をここに集約する。
// 同一行に圧縮された bottom（最下部へスクロール）／msg（発言追加）／refresh（チャット一覧再描画）もここにある。
// 通信断（fetch自体の失敗）を日本語化する。AbortErrorは呼び出し側の意図的な中断なのでそのまま通す。
function networkError(err){
    if(err?.name==='AbortError')return err;
    const e=Error(navigator.onLine===false?'オフラインです。接続が戻ったらもう一度お試しください。':'サーバーに接続できませんでした。接続を確認してもう一度お試しください。');
    e.network=true;e.cause=err;return e;
}
// api()を通らない直接fetch（添付・ダウンロード・ログイン等）でも、
// 通信断を生の英語（Failed to fetch等）で出さない（タスクBP）。
async function directFetch(url,opts){try{return await fetch(url,opts)}catch(e){throw networkError(e)}}
async function api(path,opts={}){
    // GETだけ通信断時に1回だけ自動再試行する。POST等は二重送信になるため再送しない。
    const retryable=!opts.method||opts.method==='GET';
    for(let attempt=0;;attempt++){
        try{
            let r=await fetch(appPath(path),{...opts,headers:{...auth(),...opts.headers}});
            if(!r.ok)throw await responseError(r);
            try{return await r.json()}catch{const e=Error('サーバー応答を読み取れませんでした。もう一度お試しください。');e.status=r.status;throw e}
        }catch(err){
            if(err?.name==='AbortError'||err?.status)throw err;
            if(retryable&&attempt===0&&navigator.onLine!==false){await new Promise(r=>setTimeout(r,800));continue}
            throw networkError(err);
        }
    }
}
// オフライン表示。接続が戻るまで画面下部に常時出し、入力・下書きが消えないことを明示する。
const offlineBanner=document.createElement('div');
offlineBanner.id='offlineBanner';offlineBanner.role='status';offlineBanner.setAttribute('aria-live','polite');
offlineBanner.textContent='オフラインです。接続が戻ると自動で再接続します。入力中の下書きはこの画面に残ります。';
offlineBanner.style.cssText='position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:50;max-width:min(92vw,560px);padding:10px 16px;border:1px solid var(--border);border-radius:10px;background:var(--side);color:inherit;box-shadow:0 4px 18px #0006;text-align:center';
function updateOfflineBanner(){offlineBanner.hidden=navigator.onLine!==false}
document.body.append(offlineBanner);updateOfflineBanner();
addEventListener('online',updateOfflineBanner);addEventListener('offline',updateOfflineBanner);function bottom(){$('scroll').scrollTop=$('scroll').scrollHeight}function msg(role,content){let d=document.createElement('div');d.className='msg '+role;d.textContent=content;$('messages').append(d);bottom();return d}// 所有者分離: 一覧はサーバ側で自分の分だけに絞られる。admin/共有資格で他人の分や所有者なしが見える場合は所有者を表示する。
// 履歴一覧の描画。検索はサーバ側（タイトル＋本文・複数語AND）で絞り、
// ここでは現在プロジェクト分だけを表示する。本文一致は snippet を添える。
// 検索の状態・件数は一覧の外に常設し、aria-liveで読み上げられるようにする。
// 一覧自体はプロジェクトで絞るため、他プロジェクトの一致件数も併記しないと
// 「一致なし」と誤認する（検索自体は全プロジェクトが対象）。
function setChatSearchStatus(text){
    const status=$('chatSearchStatus');if(!status)return;
    status.textContent=text||'';
    status.hidden=!text;
}
// 名前変更・削除の実行中チャット。再描画されても同じ行の切替・
// 名前変更・削除を再有効化しない（タスクAJ）。
const busyChats=new Set();
// 一覧の行ボタンは、ハンドラ側で止める条件（生成・添付・読み込み・
// 履歴読込・プロジェクト削除）と見た目をそろえる。従来は生成中でも
// 名前変更・削除が押せる見た目で、押しても無反応だった（タスクAR）。
// 切替（open）は生成中でも detach して移れるため生成中は止めない。
function chatListBlockedReason(action){
    if(action!=='open'&&busy)return '生成中は使えません';
    if(uploading)return '添付をアップロード中は使えません';
    if(importingChat)return 'チャットを読み込み中は使えません';
    if(loadingHistory)return '履歴を読み込み中は使えません';
    if(deletingProject)return 'プロジェクトを削除中は使えません';
    return null;
}
function syncChatListButtons(){
    document.querySelectorAll('#list .chatitem button').forEach(b=>{
        // 再読込失敗で止めた旧行（stale）は同期で戻さない。
        if(b.dataset.stale){b.disabled=true;return}
        const reason=chatListBlockedReason(b.dataset.action);
        const rowBusy=[...busyChats].some(v=>String(v)===b.dataset.chatId);
        b.disabled=rowBusy||!!reason;
        b.title=(b.dataset.label||b.textContent)
            +(rowBusy?'（このチャットを処理中です）':reason?'（'+reason+'）':'');
    });
}
// 名前変更・削除の成功後は一覧を作り直すため押したボタンが消え、
// フォーカスが body へ落ちてキーボード操作の続きが分からなくなる。
// 同じチャット（削除時は残った先頭）のボタンへ移す（タスクBQ）。
function focusChatListButton(chatId,action){
    const buttons=[...document.querySelectorAll('#list .chatitem button')];
    const target=buttons.find(b=>b.dataset.chatId===String(chatId)&&b.dataset.action===action&&!b.disabled)
        ||buttons.find(b=>b.dataset.action==='open'&&!b.disabled);
    (target||$('new')).focus({preventScroll:true});
}
function drawChatList(){
    const query=($('chatSearch')?.value||'').trim();
    const rows=allChats.filter(x=>(x.project_id||'')===projectId);
    const other=allChats.length-rows.length;
    setChatSearchStatus(query
        ?'「'+query+'」の検索結果: このプロジェクト'+rows.length+'件'
            +(other?'／他のプロジェクト'+other+'件（プロジェクトを切り替えると表示されます）':'')
        :'');
    $('list').replaceChildren();
    if(!rows.length){
        const empty=document.createElement('div');empty.className='listEmpty';
        empty.textContent=query
            ?(other
                ?'このプロジェクトに「'+query+'」に一致するチャットはありません。他のプロジェクトに'+other+'件あります。プロジェクトを切り替えるか、検索を消してください。'
                :'「'+query+'」に一致するチャットはありません（タイトルと本文を検索しています）。検索を消すと全件表示に戻ります。')
            :'このプロジェクトのチャットはまだありません。「＋ 新規チャット」か、下の入力欄から送信すると始まります。';
        $('list').append(empty);return;
    }
    for(let x of rows){let row=document.createElement('div');row.className='chatitem';let b=document.createElement('button');b.textContent=x.title+(x.owner_is_self?'':'［所有者: '+(x.owner_username||'なし')+'］');b.className=x.id===current?'active':'';if(x.id===current)b.setAttribute('aria-current','true');b.dataset.action='open';b.dataset.chatId=String(x.id);b.dataset.label='チャット「'+x.title+'」を開く';b.onclick=async()=>{if(uploading||importingChat||loadingHistory||deletingProject||busyChats.has(x.id)||b.disabled)return;b.disabled=true;try{await detachRun();await load(x.id)}finally{syncChatListButtons()}};let ren=document.createElement('button');ren.textContent='✎';ren.ariaLabel='チャット「'+x.title+'」の名前を変更';ren.dataset.action='rename';ren.dataset.chatId=String(x.id);ren.dataset.label=ren.ariaLabel;ren.onclick=async()=>{if(busy||uploading||importingChat||loadingHistory||deletingProject||busyChats.has(x.id)||ren.disabled)return;let title=prompt('チャット名',x.title);if(title===null)return;if(!title.trim()){alert('チャット名を入力してください（空白のみは使えません）。名前はそのままです。');return}if(title.trim()===x.title){alert('同じ名前のため変更していません。');return}const hadFocus=document.activeElement===ren;busyChats.add(x.id);b.disabled=true;ren.disabled=true;del.disabled=true;let renamed=false,refreshed=false;try{await api('/api/chats/'+x.id,{method:'PATCH',body:JSON.stringify({title:title.trim(),project_id:x.project_id||null})});renamed=true;await refresh();refreshed=true}catch(e){alert(renamed?'チャット「'+title.trim()+'」への名前変更は完了しましたが、一覧を更新できませんでした: '+e.message+'。ページを再読み込みしてください。':'チャット「'+x.title+'」の名前を変更できませんでした: '+e.message+'。名前はそのままです。')}finally{busyChats.delete(x.id);if(refreshed){drawChatList();if(hadFocus)focusChatListButton(x.id,'rename')}else if(!renamed){syncChatListButtons()}else{for(const x of [b,ren,del]){x.disabled=true;x.dataset.stale='1'}}}};let del=document.createElement('button');del.textContent='×';del.ariaLabel='チャット「'+x.title+'」を削除';del.dataset.action='delete';del.dataset.chatId=String(x.id);del.dataset.label=del.ariaLabel;del.onclick=async()=>{if(busy||uploading||importingChat||loadingHistory||deletingProject||busyChats.has(x.id)||del.disabled||!confirm('チャット「'+x.title+'」を削除しますか？この操作は取り消せません。'))return;const hadFocus=document.activeElement===del;busyChats.add(x.id);del.disabled=true;ren.disabled=true;b.disabled=true;let deleted=false,refreshed=false;try{await api('/api/chats/'+x.id,{method:'DELETE'});deleted=true;if(current===x.id)resetChat();drafts.delete(x.id);await refresh();refreshed=true}catch(e){alert(deleted?'チャット「'+x.title+'」の削除は完了しましたが、一覧を更新できませんでした: '+e.message+'。ページを再読み込みしてください。':'チャット「'+x.title+'」を削除できませんでした: '+e.message+'。一覧はそのままです。')}finally{busyChats.delete(x.id);if(refreshed){drawChatList();if(hadFocus)focusChatListButton(null,'open')}else if(!deleted){syncChatListButtons()}else{for(const x of [b,ren,del]){x.disabled=true;x.dataset.stale='1'}}}};row.append(b,ren,del);$('list').append(row);if(x.match_snippet){let sn=document.createElement('div');sn.className='chatSnippet';sn.textContent=x.match_snippet;$('list').append(sn)}}
    syncChatListButtons();
}
// 検索入力は300ms待ってからサーバへ問い合わせる（1文字ごとに叩かない）。
// 世代番号で、遅れて返った古い検索結果が新しい表示を上書きしないようにする。
// 一度でも一覧を表示できたか。検索失敗時に「直前の結果」と
// 「まだ表示できていない」を区別するため（タスクBI）。
let chatSearchTimer=null,chatSearchTicket=0,chatListLoaded=false;
// チャット一覧の応答が壊れていると、allChats へ入れた後に描画で
// 生の英語エラーになり、壊れた値が残って以後の操作も落ちる。
// 代入前に検証し、表示中の一覧をそのまま残す（タスクBS）。
function validChatRows(rows){
    if(!Array.isArray(rows)||rows.some(x=>!x||typeof x!=='object'
        ||x.id==null||typeof x.title!=='string'))
        throw Error('チャット一覧の応答を読み取れませんでした');
    return rows;
}
function chatListUrl(){const query=($('chatSearch')?.value||'').trim();return '/api/chats'+(query?'?q='+encodeURIComponent(query):'')}
function scheduleChatSearch(){
    clearTimeout(chatSearchTimer);
    // debounce中も検索中と分かるようにし、古い結果を最新と誤認させない。
    setChatSearchStatus(($('chatSearch')?.value||'').trim()?'検索中…':'');
    $('list').setAttribute('aria-busy','true');
    chatSearchTimer=setTimeout(async()=>{
        const ticket=++chatSearchTicket;
        try{
            const rows=validChatRows(await api(chatListUrl()));
            if(ticket!==chatSearchTicket)return;
            allChats=rows;chatListLoaded=true;drawChatList();
        }catch(e){
            // 失敗しても直前の一覧は残し、alertで入力を遮らず状態欄で知らせる。
            // 初回失敗では直前の結果が無いため区別し、次アクションも示す（タスクBI）。
            if(ticket===chatSearchTicket)
                setChatSearchStatus('検索に失敗しました: '+e.message+'。'+(chatListLoaded?'表示中の一覧は直前の結果で、検索語とは一致しない場合があります。':'一覧はまだ表示できていません。')+'接続とログイン状態を確認して、検索語を編集するかページを再読み込みしてください。');
        }finally{
            if(ticket===chatSearchTicket)$('list').removeAttribute('aria-busy');
        }
    },300)}
async function refresh(){
    const ticket=++chatSearchTicket;
    $('list').setAttribute('aria-busy','true');
    try{
        const rows=validChatRows(await api(chatListUrl()));
        if(ticket!==chatSearchTicket)return;
        allChats=rows;chatListLoaded=true;drawChatList();
    }finally{
        if(ticket===chatSearchTicket)$('list').removeAttribute('aria-busy');
    }
}
let older=null,newer=null,historyRequest=0,loadingHistory=false;
// 単独 $..$ の数式判定と変換。サーバ側 studio/markdown.py と同じ基準で通貨表記を除く:
// 本文の前後に空白がある・改行を含む・数字で始まり閉じ $ の直後も数字（$5から$10 型）なら数式にしない。
// 本物の数式だけ \(..\) へ書き換え、MathJax には $..$ を直接判定させない（index.html の inlineMath 参照）。
// $$..$$・\(..\)・\[..\] とエスケープ \$ はそのまま通す。
function convertInlineMath(text){
    let out='',i=0;
    while(i<text.length){
        if(text.startsWith('\\$',i)){out+='\\$';i+=2;continue}
        const closing=text.startsWith('$$',i)?'$$':text.startsWith('\\(',i)?'\\)':text.startsWith('\\[',i)?'\\]':null;
        if(closing){
            const end=text.indexOf(closing,i+2);
            if(end<0){out+=text.slice(i);break}
            out+=text.slice(i,end+2);i=end+2;continue;
        }
        if(text[i]!=='$'){out+=text[i];i++;continue}
        const end=text.indexOf('$',i+1);
        if(end<0){out+=text.slice(i);break}
        const body=text.slice(i+1,end),after=text[end+1]||'';
        if(!body||/\s/.test(body[0])||/\s/.test(body[body.length-1])||body.includes('\n')||(/\p{Nd}/u.test(body[0])&&/\p{Nd}/u.test(after))){
            // 通貨・通常文とみなす。開き $ だけ出して進み、閉じ候補の $ は次の開き候補として再判定する（サーバ側と同じ）。
            out+='$';i++;continue;
        }
        out+='\\('+body+'\\)';i=end+1;
    }
    return out;
}
// 数式描画の入口。typeset 前にテキストノード内の $..$ を判定・変換する。
// pre/code 等は MathJax の skipHtmlTags と同じく対象外にし、コード内の $ を書き換えない。
// 描画済みの mjx-container 内も再変換しない。
function prepareInlineMath(root){
    const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,{acceptNode(node){
        return node.parentElement?.closest('script,noscript,style,textarea,pre,code,mjx-container')?NodeFilter.FILTER_REJECT:NodeFilter.FILTER_ACCEPT;
    }});
    const nodes=[];while(walker.nextNode())nodes.push(walker.currentNode);
    for(const node of nodes)if(node.nodeValue.includes('$'))node.nodeValue=convertInlineMath(node.nodeValue);
}
async function typesetMath(el){
    // MathJax 読み込み前でも変換だけ済ませ、読み込み時の自動 typeset で拾えるようにする。
    prepareInlineMath(el);
    if(window.MathJax?.typesetPromise)await MathJax.typesetPromise([el]);
}
