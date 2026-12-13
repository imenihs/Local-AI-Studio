// 状態・認証ヘッダ・API 共通入口。画面全体で共有する変数と $ / api / msg / refresh を置く。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
// Local AI Studio チャット画面。サーバ API（app.py）との通信と表示だけを担い、生成・保存はサーバ側で行う。
// remoteWeb（中継経由）ではキーをブラウザに保持せずセッションに任せ、自宅直接接続時のみ Bearer キーを送る。
// ユーザー／モデル由来の文字列は原則 textContent で入れ、innerHTML はサーバ側で無害化済みの描画結果だけに使う。
const appBase=new URL('.',location.href).pathname;const appPath=path=>appBase+path.replace(/^\//,'');const remoteWeb=appBase!=='/';const keySlot='localai_key';if(remoteWeb)sessionStorage.removeItem('localai_key:'+appBase);const $=id=>document.getElementById(id);let attached=[],uploading=false;let current=null,busy=false,controller=null,projectId='',projects=[],allChats=[];let key=remoteWeb?'':localStorage.getItem(keySlot)||sessionStorage.getItem(keySlot)||'';let signedIn=false;
// 認証ヘッダ生成。中継経由では送らない（セッション認証済みのため、キーを露出させない）。
function bearer(){return remoteWeb||!key?{}:{Authorization:'Bearer '+key}}
function auth(){return {...bearer(),'Content-Type':'application/json'}}
// エラー応答を日本語メッセージ化する。401 はキー確認を促し、status を保持して呼び出し側で分岐できるようにする。
async function responseError(response){
    let detail;
    try{detail=(await response.json()).detail}catch{}
    let err=Error(typeof detail==='string'?detail:response.status===401?'APIキーを確認してください。':'通信エラー（HTTP '+response.status+'）');
    err.status=response.status;
    return err;
}
// API 共通入口。認証ヘッダ付与とエラー変換をここに集約する。
// 同一行に圧縮された bottom（最下部へスクロール）／msg（発言追加）／refresh（チャット一覧再描画）もここにある。
async function api(path,opts={}){let r=await fetch(appPath(path),{...opts,headers:{...auth(),...opts.headers}});if(!r.ok)throw await responseError(r);return r.json()}function bottom(){$('scroll').scrollTop=$('scroll').scrollHeight}function msg(role,content){let d=document.createElement('div');d.className='msg '+role;d.textContent=content;$('messages').append(d);bottom();return d}// 所有者分離: 一覧はサーバ側で自分の分だけに絞られる。admin/共有資格で他人の分や所有者なしが見える場合は所有者を表示する。
async function refresh(){allChats=await api('/api/chats');let rows=allChats.filter(x=>(x.project_id||'')===projectId);$('list').replaceChildren();for(let x of rows){let row=document.createElement('div');row.className='chatitem';let b=document.createElement('button');b.textContent=x.title+(x.owner_is_self?'':'［所有者: '+(x.owner_username||'なし')+'］');b.className=x.id===current?'active':'';b.onclick=async()=>{if(uploading)return;await detachRun();load(x.id)};let ren=document.createElement('button');ren.textContent='✎';ren.ariaLabel='名前を変更';ren.title='名前を変更';ren.onclick=async()=>{if(busy||uploading)return;let title=prompt('チャット名',x.title);if(title===null||!title.trim()||title.trim()===x.title)return;try{await api('/api/chats/'+x.id,{method:'PATCH',body:JSON.stringify({title:title.trim(),project_id:x.project_id||null})});await refresh()}catch(e){alert(e.message)}};let del=document.createElement('button');del.textContent='×';del.ariaLabel='削除';del.onclick=async()=>{if(!busy&&!uploading&&confirm('この履歴を削除しますか？')){await api('/api/chats/'+x.id,{method:'DELETE'});if(current===x.id)resetChat();await refresh()}};row.append(b,ren,del);$('list').append(row)}}
let older=null,newer=null,historyRequest=0,loadingHistory=false;
