// モーダル・プロジェクト管理・初期化とログイン（APIキー／ログインコード）。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
// モーダル共通処理。保存失敗時は閉じずにエラーを表示し、入力を失わせない。
function show(title,fields,save){
    const feedback=document.createElement('p'),submit=$('modalForm').querySelector('button[type=submit]');
    feedback.setAttribute('role','alert');feedback.hidden=true;if(submit)submit.hidden=false;
    $('modalTitle').textContent=title;$('modalBody').replaceChildren(...fields,feedback);
    $('modalForm').onsubmit=async e=>{
        e.preventDefault();feedback.hidden=true;if(submit)submit.disabled=true;
        try{await save();$('modal').close()}
        catch(err){feedback.textContent=err.message||'保存できませんでした。';feedback.hidden=false}
        finally{if(submit)submit.disabled=false}
    };
    $('modal').showModal();
}
function field(title,tag,value){let label=document.createElement('label');label.textContent=title;let el=document.createElement(tag);el.value=value||'';label.append(el);return [label,el]}
function opt(select,value,text){let o=document.createElement('option');o.value=value;o.textContent=text;select.append(o)}
// プロジェクト一覧と選択状態の同期。消えたプロジェクトが選択中なら未分類へ戻す。
async function loadProjects(){projects=await api('/api/projects');$('project').replaceChildren();opt($('project'),'','未分類');for(let p of projects)opt($('project'),p.id,p.name+(p.owner_is_self?'':'［所有者: '+(p.owner_username||'なし')+'］'));if(!projects.some(p=>p.id===projectId))projectId='';$('project').value=projectId;await refresh()}
// 未送信の下書きはチャットごとに保持し、切替で別チャットへ持ち越さない（誤送信防止）。保存はメモリ内のみ。
function draftKey(){return current||'new:'+projectId}
function saveDraft(){const value=$('input').value;if(value)drafts.set(draftKey(),value);else drafts.delete(draftKey())}
function restoreDraft(){$('input').value=drafts.get(draftKey())||'';updateSendButton()}
function resetChat(){saveDraft();historyRequest++;loadingHistory=false;older=newer=null;current=null;attached=[];drawChips();clearMessages();$('input').value='';historyControls()}
$('project').onchange=async()=>{if(uploading){$('project').value=projectId;return}const next=$('project').value;await detachRun();resetChat();projectId=next;restoreDraft();await refresh()};
function projectDialog(p){if(busy)return;let [a,n]=field('プロジェクト名','input',p?.name),[b,r]=field('プロジェクトルール','textarea',p?.rules);n.required=true;show(p?'プロジェクト編集':'新規プロジェクト',[a,b],async()=>{let x=await api('/api/projects'+(p?'/'+p.id:''),{method:p?'PUT':'POST',body:JSON.stringify({name:n.value,rules:r.value})});resetChat();projectId=p?p.id:x.id;restoreDraft();await loadProjects()})}
$('addProject').onclick=()=>projectDialog();$('editProject').onclick=()=>{let p=projects.find(x=>x.id===projectId);if(p)projectDialog(p)};
$('deleteProject').onclick=async()=>{if(busy||!projectId||!confirm('プロジェクトを削除し、チャットを未分類へ移動しますか？ 参照リンクは解除されます。'))return;await api('/api/projects/'+projectId,{method:'DELETE'});resetChat();projectId='';restoreDraft();await loadProjects()};
$('rules').onclick=async()=>{let p=await api('/api/settings/rules');let [a,r]=field('すべてのモデル・チャット・外部APIに適用','textarea',p.rules);show('グローバルルール',[a],()=>api('/api/settings/rules',{method:'PUT',body:JSON.stringify({rules:r.value})}))};
$('editChat').onclick=()=>{if(busy||!current)return;let x=allChats.find(x=>x.id===current);if(!x)return;let [a,n]=field('チャット名','input',x.title),[b,p]=field('移動先','select','');opt(p,'','未分類');for(let z of projects)opt(p,z.id,z.name);p.value=x.project_id||'';n.required=true;show('チャット整理',[a,b],async()=>{await api('/api/chats/'+current,{method:'PATCH',body:JSON.stringify({title:n.value,project_id:p.value||null})});projectId=p.value;await loadProjects()})};
$('links').onclick=async()=>{if(busy||!current)return;if(!projectId){alert('先にプロジェクトへ移動してください');return}let ids=await api('/api/chats/'+current+'/links');let choices=allChats.filter(x=>x.project_id===projectId&&x.id!==current);let note=document.createElement('p');note.textContent='選択したチャットの要約・最近の会話・関連する過去発言を参考情報として利用します（最大10件）。';let boxes=[];let fields=[note];for(let x of choices){let l=document.createElement('label'),c=document.createElement('input');c.type='checkbox';c.checked=ids.includes(x.id);c.value=x.id;l.append(c,document.createTextNode(' '+x.title));boxes.push(c);fields.push(l)}show('関連チャット参照',fields,()=>api('/api/chats/'+current+'/links',{method:'PUT',body:JSON.stringify({source_ids:boxes.filter(x=>x.checked).map(x=>x.value)})}))};
$('cancelModal').onclick=()=>$('modal').close();
// /remote（他PC設定）への入口は admin/operator のユーザログイン時のみ表示する。
// 判定は /api/auth/me の kind/role で行い、APIキー・中継キーセッションでは出さない。
// ここは入口の出し分けだけで、権限の最終判定はサーバ側（ロール・共通ゲート）が行う。
async function refreshRemoteLink(){
    try{
        const me=await api('/api/auth/me');
        $('remoteSettings').hidden=!((me.kind==='user'||me.kind==='gateway_user')&&(me.role==='admin'||me.role==='operator'));
    }catch{$('remoteSettings').hidden=true}
}
// 初期化。401 ならログイン入力を開き、それ以外の失敗はステータス表示に留める。
async function init(){
    try{await loadProjects();signedIn=true;await refreshRemoteLink();await check()}
    catch(e){
        $('status').textContent=e.status===401?'認証が必要':e.message;
        if(e.status===401)$('login').click();
    }
}
$('login').onclick=()=>{
    if(busy)return;
    const [label,input]=field(remoteWeb?'Web UI 接続用キー または ログインコード':'自宅PCの api-key.txt の値','input',key);
    input.type='password';input.autocomplete='current-password';
    const [userLabel,userInput]=field('ユーザ名（ユーザログインの場合）','input','');
    userInput.autocomplete='username';
    const [passLabel,passInput]=field('パスワード（ユーザログインの場合）','input','');
    passInput.type='password';passInput.autocomplete='current-password';
    const userHint=document.createElement('small');
    userHint.textContent='ユーザ名とパスワードを入れた場合はユーザログインになり、ロール（chat/operator/admin）の範囲で使えます。キー欄は空で構いません。';
    const fields=[label,userLabel,passLabel,userHint];
    if(remoteWeb){
        const keyHint=document.createElement('small');
        keyHint.textContent='設置PCの runtime/keys/web-ui-connection-key.txt の内容か、自宅PCの「APIキー設定」で表示した8桁のログインコードを入力してください。';
        fields.push(keyHint);
    }
    if((!remoteWeb&&key)||(remoteWeb&&signedIn)){
        // Phone login without pasting the key: show a short-lived 8-digit code (login_code.py).
        // Home PC asks Studio; a browser signed in through the home server asks the relay.
        const phone=document.createElement('button');
        phone.type='button';phone.textContent='スマホ用ログインコードを表示';
        const out=document.createElement('p');out.hidden=true;
        phone.onclick=async()=>{
            try{
                let r;
                if(remoteWeb){
                    const response=await fetch(appPath('/session/code'));
                    if(!response.ok)throw await responseError(response);
                    r=await response.json();
                }else r=await api('/api/remote-login-code');
                const until=new Date(r.expires*1000).toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
                out.textContent='ログインコード: '+r.code.slice(0,4)+' '+r.code.slice(4)+'（'+until+' まで有効・1回限り。押すたびに新しいコードになる）。ログインしたい端末で '+r.url+' を開き、「APIキー設定」に入力してください。';
            }catch(err){out.textContent=err.message}
            out.hidden=false;
        };
        fields.push(phone,out);
        if(!remoteWeb){
            const forget=document.createElement('button');
            forget.type='button';forget.textContent='このPCに記憶したキーを消す';
            forget.onclick=()=>{localStorage.removeItem(keySlot);sessionStorage.removeItem(keySlot);key='';location.reload()};
            fields.push(forget);
        }
    }
    if(remoteWeb&&signedIn){
        const logout=document.createElement('button');
        logout.type='button';logout.textContent='ログアウト';
        logout.onclick=async()=>{
            try{
                const response=await fetch(appPath('/session'),{method:'DELETE'});
                if(!response.ok)throw await responseError(response);
                location.reload();
            }catch(err){
                const feedback=$('modalBody').querySelector('[role=alert]');
                feedback.textContent=err.message;feedback.hidden=false;
            }
        };
        fields.push(logout);
    }
    if(!remoteWeb&&signedIn&&!key){
        const logout=document.createElement('button');
        logout.type='button';logout.textContent='ユーザログアウト';
        logout.onclick=async()=>{
            try{
                const response=await fetch('/api/auth/logout',{method:'POST'});
                if(!response.ok)throw await responseError(response);
                location.reload();
            }catch(err){alert(err.message)}
        };
        fields.push(logout);
    }
    show('APIキー設定',fields,async()=>{
        const username=userInput.value.trim();
        if(username){
            // ユーザログイン。直接接続は Studio の /api/auth/login、中継経由は
            // 中継の /session へ JSON で送る。どちらも Cookie セッションになる。
            const url=remoteWeb?appPath('/session'):'/api/auth/login';
            const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username,password:passInput.value})});
            if(!response.ok)throw await responseError(response);
            if(!remoteWeb){key='';localStorage.removeItem(keySlot);sessionStorage.removeItem(keySlot)}
            signedIn=true;passInput.value='';$('input').value='';drafts.clear();resetChat();await loadProjects();await refreshRemoteLink();await check();
            return;
        }
        const raw=input.value.trim();
        if(!raw)throw Error('APIキーか、ユーザ名とパスワードを入力してください。');
        // A login code may be typed with spaces, hyphens or full-width digits ("１２３４ ５６７８").
        const folded=raw.normalize('NFKC');
        const entered=remoteWeb&&/^[0-9\s-]+$/.test(folded)?folded.replace(/[\s-]/g,''):raw;
        if(remoteWeb){
            const response=await fetch(appPath('/session'),{method:'POST',headers:{Authorization:'Bearer '+entered}});
            if(!response.ok)throw await responseError(response);
        }else{
            const previous=key;key=entered;
            try{await api('/api/chats')}
            catch(err){key=previous;throw err}
            localStorage.setItem(keySlot,key);sessionStorage.removeItem(keySlot);
        }
        signedIn=true;input.value='';$('input').value='';drafts.clear();resetChat();await loadProjects();await refreshRemoteLink();await check();
    });
};
