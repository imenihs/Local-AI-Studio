// 添付・ファイル一覧・要約・IDE連携などのボタン操作と初期化呼び出し。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
// 添付チップの表示と取り外し。送信対象は attached のみ。圧縮行には添付・ファイル一覧・要約・IDE 連携のハンドラが続く。
// 切り捨て（抽出上限到達）はチップ名とtitleで明示し、全内容が渡ったと誤解させない。
function drawChips(){$('chips').replaceChildren();for(let f of attached){let chip=document.createElement('span');chip.className='chip';chip.textContent=f.name+(f.possibly_truncated?'（先頭のみ抽出）':'');if(f.indexed_chars!=null)chip.title=f.indexed_chars+'文字を抽出'+(f.possibly_truncated?'（上限のため先頭のみ）':'');let b=document.createElement('button');b.type='button';b.textContent='×';b.ariaLabel='添付「'+f.name+'」を送信対象から外す';b.title=b.ariaLabel;b.disabled=busy||uploading||importingChat||loadingHistory||deletingProject;b.title=b.disabled?chipRemoveReason():b.ariaLabel;b.onclick=()=>{if(busy||uploading||importingChat||loadingHistory||deletingProject)return;attached=attached.filter(x=>x.id!==f.id);drawChips()};chip.append(b);$('chips').append(chip)}}
$('attach').onclick=()=>{if(!busy&&!uploading&&!importingChat&&!loadingHistory&&!deletingProject)$('fileInput').click()};
// 添付経路はファイル選択・Ctrl+V貼り付け・ドラッグ&ドロップで共通化する。
// 対応画像はサーバ抽出（studio/documents.py）と同じ PNG/JPEG/WebP のみ。
// DOMに触らない純粋関数。テストで切り出して実行する。
// paste-drop:start
const SUPPORTED_IMAGE_TYPES={'image/png':'.png','image/jpeg':'.jpg','image/webp':'.webp'};
function supportedImageExt(file){
  if(SUPPORTED_IMAGE_TYPES[file.type])return SUPPORTED_IMAGE_TYPES[file.type];
  const match=/\.(png|jpe?g|webp)$/i.exec(file.name||'');
  return match?'.'+match[1].toLowerCase():'';
}
function isImageFile(file){
  return (file.type||'').startsWith('image/')||/\.(png|jpe?g|webp|gif|bmp|tiff?|heic|heif|avif)$/i.test(file.name||'');
}
function pastedImageName(type,date,index){
  const pad=n=>String(n).padStart(2,'0');
  const stamp=date.getFullYear()+pad(date.getMonth()+1)+pad(date.getDate())+'-'+pad(date.getHours())+pad(date.getMinutes())+pad(date.getSeconds());
  const subtype=(type||'').split('/')[1]||'';
  const ext=SUPPORTED_IMAGE_TYPES[type]||(/^[a-z0-9.+-]+$/.test(subtype)?'.'+subtype.replace('jpeg','jpg'):'.png');
  return '貼り付け画像_'+stamp+(index?'-'+(index+1):'')+ext;
}
function clipboardImageFiles(data,date=new Date()){
  if(!data)return [];
  let files=[];
  for(const item of [...(data.items||[])]){
    if(item.kind==='file'&&(item.type||'').startsWith('image/')){
      const file=item.getAsFile();
      if(file)files.push(file);
    }
  }
  if(!files.length&&data.files)files=[...data.files].filter(file=>(file.type||'').startsWith('image/'));
  return files.map((file,i)=>new File([file],pastedImageName(file.type,date,i),{type:file.type,lastModified:date.getTime()}));
}
function hasDraggedFiles(data){return !!data&&[...(data.types||[])].includes('Files')}
function droppedFiles(data){return data&&data.files?[...data.files]:[]}
// paste-drop:end
// 添付・ページ画像化の応答が壊れていると、壊れた値が attached に入って
// チップ描画や送信で落ちたり、生の構文エラーだけが出たりした。入れる前に
// 検証し、保存だけ完了している可能性と確認手順を示す（タスクBT）。
function validAttachment(x){return !!x&&typeof x==='object'&&x.id!=null&&typeof x.name==='string'}
// 複数添付は1件ずつ進捗（n/総数: ファイル名）を出し、失敗しても残りを続ける。
// 上限20MB・空ファイル・未対応画像形式・画像2枚・添付8件は送信前に弾き、
// 結果は成功件数と失敗理由一覧でまとめて知らせる（上限の数値を文言に含める）。
async function attachFiles(files,options={}){
  if(!files.length)return;
  if(busy||uploading){alert('生成中または添付中は追加できません。完了してから、もう一度貼り付け・ドロップ・添付してください。');return}
  // 読み込み・履歴読込の完了時に表示チャットが切り替わるため、その間に
  // 添付を始めると旧チャットへ上げたファイルが新チャットの送信対象に
  // 混ざる。完了してから添付してもらう（タスクAK）。
  if(importingChat){alert('チャットを読み込み中は添付できません。完了してから、もう一度貼り付け・ドロップ・添付してください。');return}
  if(loadingHistory){alert('履歴を読み込み中は添付できません。完了してから、もう一度貼り付け・ドロップ・添付してください。');return}
  if(deletingProject){alert('プロジェクトを削除中は添付できません。完了してから、もう一度貼り付け・ドロップ・添付してください。');return}
  // 共有範囲は開始時点で固定する。複数ファイルの途中で選択を変えると
  // 後半だけプロジェクト共有になるなど意図しない範囲へ添付されるため、
  // 実行中は選択欄も止める。対象チャットも作成後に固定する（タスクZ）。
  const scope=$('scope').value;
  uploading=true;$('scope').disabled=true;updateSendButton();
  let failures=[],done=0;
  try{
    if(!current)await create();
    const chatId=current;
    for(let i=0;i<files.length;i++){
      let file=files[i];
      $('uploadStatus').textContent='添付中 '+(i+1)+'/'+files.length+': '+file.name;
      try{
        if(attached.length>=8)throw Error('添付は一度に8ファイルまでです。添付済みのファイルを外すか、送信してから追加してください。');
        if(!file.size)throw Error('空のファイルです。');
        if(file.size>20*1024*1024)throw Error('上限20MBを超えています（'+(file.size/1048576).toFixed(1)+'MB）。分割するか圧縮してください。');
        if(options.imagesOnly&&!isImageFile(file))throw Error('画像ファイルではありません。貼り付けで添付できるのはPNG・JPEG・WebP画像です。');
        if(isImageFile(file)&&!supportedImageExt(file))throw Error('対応していない画像形式です（'+(file.type||file.name)+'）。添付できる画像はPNG・JPEG・WebPです。');
        if(supportedImageExt(file)&&attached.filter(x=>x.kind==='image').length>=2)throw Error('画像は一度に2枚までです。添付済みの画像を外すか、送信してから追加してください。');
        if(supportedImageExt(file)&&scope==='project')throw Error('画像はチャット専用です。共有範囲を「このチャット」にしてから添付してください。');
        let data=new FormData();data.append('file',file);data.append('scope',scope);
        let r=await directFetch(appPath('/api/chats/'+chatId+'/attachments'),{method:'POST',headers:bearer(),body:data});
        if(!r.ok)throw await responseError(r);
        let uploaded;try{uploaded=await r.json()}catch{throw Error('添付の応答を読み取れませんでした。保存だけ完了している可能性があるため、再添付する前に「資料」で同名ファイルがあるか確認してください。')}
        if(!validAttachment(uploaded))throw Error('添付の応答を読み取れませんでした。保存だけ完了している可能性があるため、再添付する前に「資料」で同名ファイルがあるか確認してください。');
        attached.push(uploaded);done++;drawChips();
      }catch(e){
        failures.push(file.name+': '+e.message);
        // 8件上限に達したら残りも添付できないため、未添付件数を明示して止める。
        if(attached.length>=8){if(i+1<files.length)failures.push('残り'+(files.length-i-1)+'ファイルは未添付です。');break}
      }
    }
  }catch(e){failures.push('チャットを作成できませんでした: '+e.message)}
  finally{uploading=false;$('scope').disabled=false;$('uploadStatus').textContent='';updateSendButton()}
  if(failures.length)alert((done?done+'ファイルを添付しました。\n':'')+'添付できなかったファイル:\n'+failures.join('\n'));
}
$('fileInput').onchange=()=>{
  let files=[...$('fileInput').files];$('fileInput').value='';
  attachFiles(files);
};
// 画像を含む貼り付けだけを添付に回す。テキストのみはpreventDefaultせず通常貼り付け。
$('input').addEventListener('paste',e=>{
  const files=clipboardImageFiles(e.clipboardData);
  if(!files.length)return;
  e.preventDefault();
  attachFiles(files,{imagesOnly:true});
});
// ドラッグ&ドロップ添付。ファイルのドラッグ時だけオーバーレイを出し、
// テキスト選択のドラッグ等では表示もpreventDefaultもしない。
const dropOverlay=document.createElement('div');
dropOverlay.id='dropOverlay';
dropOverlay.textContent='ここにドロップして添付（画像はPNG・JPEG・WebP、1ファイル20MBまで、最大8ファイル・画像2枚まで）';
dropOverlay.style.cssText='position:fixed;inset:12px;z-index:50;display:none;align-items:center;justify-content:center;pointer-events:none;border:3px dashed var(--accent);border-radius:16px;background:rgba(20,22,26,.72);color:#fff;font-size:20px;font-weight:bold;text-align:center;padding:24px';
document.body.append(dropOverlay);
let dragDepth=0;
function hideDropOverlay(){dragDepth=0;dropOverlay.style.display='none'}
const chatMain=document.querySelector('main');
chatMain.addEventListener('dragenter',e=>{
  if(!hasDraggedFiles(e.dataTransfer))return;
  e.preventDefault();dragDepth++;dropOverlay.style.display='flex';
});
chatMain.addEventListener('dragover',e=>{
  if(!hasDraggedFiles(e.dataTransfer))return;
  e.preventDefault();e.dataTransfer.dropEffect=(busy||uploading||importingChat||loadingHistory||deletingProject)?'none':'copy';dropOverlay.style.display='flex';
});
chatMain.addEventListener('dragleave',e=>{
  if(!hasDraggedFiles(e.dataTransfer))return;
  dragDepth--;if(dragDepth<=0)hideDropOverlay();
});
chatMain.addEventListener('drop',e=>{
  if(!hasDraggedFiles(e.dataTransfer))return;
  e.preventDefault();hideDropOverlay();
  const files=droppedFiles(e.dataTransfer);
  if(files.length)attachFiles(files);
});
// チャット外へ落としてもブラウザがファイルを開いて会話を失わないよう止めるだけにする。
addEventListener('dragover',e=>{if(hasDraggedFiles(e.dataTransfer))e.preventDefault()});
addEventListener('drop',e=>{if(hasDraggedFiles(e.dataTransfer)){e.preventDefault();hideDropOverlay()}});
// 資料管理の取得・ページ画像化・削除は互いに重ねない。重ねると削除済み
// 資料の取得失敗や、保存（選択反映）後にページ画像化・削除の完了が
// 添付対象とモーダル表示を上書きする。実行中は選択・保存・閉じるも止め、
// modalSaving でEsc閉鎖と別モーダルの上書きも防ぐ（タスクAL）。
// 資料削除後は一覧を開き直す。開き直しの取得失敗を削除失敗と
// 取り違えて押し直させないよう、削除済みの対象を保持する（タスクBK）。
// 資料行の範囲・種別・文字数や要約済みIDが壊れていると undefined /
// [object Object] 表示になり、削除可否も誤るため描画前に検証する（タスクCA）。
let filesReopenAfterDelete=null;
$('files').onclick=async()=>{if(busy||uploading||importingChat||loadingHistory||deletingProject||!current)return;const chatId=current,ticket=beginModalOpen();const reopenedAfterDelete=filesReopenAfterDelete&&filesReopenAfterDelete.chatId===chatId?filesReopenAfterDelete.name:'';filesReopenAfterDelete=null;let rows;try{rows=await api('/api/chats/'+chatId+'/attachments')}catch(e){if(modalOpenCurrent(ticket))alert(reopenedAfterDelete?'資料「'+reopenedAfterDelete+'」の削除は完了しましたが、一覧を再表示できませんでした: '+e.message+'。削除を押し直す必要はありません。「資料」をもう一度押して確認してください。':'資料一覧を取得できませんでした: '+e.message+'。もう一度押して再試行してください。');return}if(!modalOpenCurrent(ticket)||current!==chatId)return;if(!Array.isArray(rows)||rows.some(f=>!f||typeof f!=='object'||f.id==null||typeof f.name!=='string'||typeof f.scope!=='string'||typeof f.kind!=='string'||f.chat_id==null||!Number.isFinite(f.indexed_chars)||f.indexed_chars<0||typeof f.possibly_truncated!=='boolean')){alert(reopenedAfterDelete?'資料「'+reopenedAfterDelete+'」の削除は完了しましたが、一覧の応答を読み取れませんでした。削除を押し直す必要はありません。「資料」をもう一度押して確認してください。':'資料一覧の応答を読み取れませんでした。資料はそのままです。もう一度「資料」を押して再試行してください。');return}let fields=[],checks=[],fileButtons=[],fileActionRunning=false;const setFileAction=v=>{fileActionRunning=v;modalSaving=v;for(const x of fileButtons)x.disabled=v;for(const [c] of checks)c.disabled=v;const submit=$('modalForm').querySelector('button[type=submit]');if(submit){submit.disabled=v;submit.title=v?'資料を操作中です。完了を待ってください':'保存'}$('cancelModal').disabled=v;$('cancelModal').title=v?'資料を操作中は閉じられません。完了を待ってください':'閉じる';if(v)$('modal').setAttribute('aria-busy','true');else $('modal').removeAttribute('aria-busy')};for(let f of rows){let l=document.createElement('label'),c=document.createElement('input');c.type='checkbox';c.checked=attached.some(x=>x.id===f.id);checks.push([c,f]);l.append(c,document.createTextNode(' '+f.name+' / '+f.scope+' / '+(f.kind==='image'?'画像':(f.kind==='pdf'?'PDF / ':'')+f.indexed_chars+'文字'+(f.possibly_truncated?' / 先頭のみ抽出':''))));let dl=document.createElement('button');dl.type='button';dl.textContent='取得';dl.ariaLabel='資料「'+f.name+'」を取得';dl.title=dl.ariaLabel;dl.onclick=async()=>{if(fileActionRunning)return;setFileAction(true);try{let r=await directFetch(appPath('/api/chats/'+chatId+'/attachments/'+f.id+'/download'),{headers:bearer()});if(!r.ok)throw await responseError(r);let u=URL.createObjectURL(await r.blob()),a=document.createElement('a');a.href=u;a.download=f.kind==='image'?f.name.replace(/\.[^.]+$/,'.jpg'):f.name;a.click();setTimeout(()=>URL.revokeObjectURL(u),1000)}catch(e){alert('資料「'+f.name+'」を取得できませんでした: '+e.message+'。資料はそのまま残っています。')}finally{setFileAction(false)}};fileButtons.push(dl);l.append(dl);if(f.kind==='pdf'){let pg=document.createElement('button');pg.type='button';pg.textContent='ページ画像化';pg.ariaLabel='資料「'+f.name+'」のページを画像として添付';pg.title=pg.ariaLabel;pg.onclick=async()=>{if(fileActionRunning)return;let pageText=prompt('資料「'+f.name+'」で画像として添付するPDFページ番号（1から）');if(pageText===null)return;let page=Number(pageText);if(!Number.isInteger(page)||page<1){alert('PDFページ番号は1以上の整数で入力してください（入力: '+pageText+'）。資料は添付されていません。');return}if(attached.length>=8){alert('添付は最大8ファイルです。添付済みのファイルを外してから追加してください。');return}setFileAction(true);try{let x=await api('/api/chats/'+chatId+'/attachments/'+f.id+'/page-image',{method:'POST',body:JSON.stringify({page})});if(!validAttachment(x)){alert('資料「'+f.name+'」の'+page+'ページ画像化の応答を読み取れませんでした。添付だけ完了している可能性があるため、閉じて添付チップと「資料」を確認してから再試行してください。');return}attached.push(x);drawChips();$('modal').close()}catch(e){alert('資料「'+f.name+'」の'+page+'ページを画像化できませんでした: '+e.message+'。ページ番号を確認して再試行してください。')}finally{setFileAction(false)}};fileButtons.push(pg);l.append(pg)}if(f.chat_id===current){let b=document.createElement('button');b.type='button';b.textContent='削除';b.ariaLabel='資料「'+f.name+'」を削除';b.title=b.ariaLabel;b.onclick=async()=>{if(fileActionRunning||!confirm('資料「'+f.name+'」を完全に削除しますか？この操作は取り消せません。'))return;setFileAction(true);try{await api('/api/chats/'+chatId+'/attachments/'+f.id,{method:'DELETE'});attached=attached.filter(x=>x.id!==f.id);drawChips();filesReopenAfterDelete={name:f.name,chatId};$('modal').close();$('files').click()}catch(e){alert('資料「'+f.name+'」を削除できませんでした: '+e.message+'。資料は削除されていません。')}finally{setFileAction(false)}};fileButtons.push(b);l.append(b)}fields.push(l)}if(!fields.length)fields.push(document.createTextNode('資料はまだありません。入力欄への貼り付け・ファイルのドロップ・添付ボタンから追加すると、ここに表示されます。'));show('資料管理・次の質問で参照する画像/資料',fields,async()=>{let list=checks.filter(x=>x[0].checked).map(x=>x[1]);if(list.length>8)throw Error('添付は最大8ファイルです。選択を8件以下に減らしてください。');attached=list;drawChips()},{trackUnsaved:true,submitLabel:'選択を反映'})};
$('summary').onclick=async()=>{if(busy||uploading||importingChat||loadingHistory||deletingProject||!current)return;let id=current,ticket=beginModalOpen(),r;try{r=await api('/api/chats/'+id+'/summary')}catch(e){if(modalOpenCurrent(ticket))alert('チャット要約を取得できませんでした: '+e.message+'。もう一度押して再試行してください。');return}if(!modalOpenCurrent(ticket)||current!==id)return;if(!r||typeof r.content!=='string'||!Number.isFinite(r.through_id)||r.through_id<0){alert('チャット要約の応答を読み取れませんでした。要約は変更していません。もう一度押して再試行してください。');return}let [a,t]=field('現在の長期記憶（編集可）','textarea',r.content);t.className='summaryText';let info=document.createElement('p');info.textContent='要約済み発言ID: '+r.through_id+' / 全履歴は別途保持';let initial=r.content;let b=document.createElement('button');b.type='button';b.textContent='未要約分を更新';b.onclick=async()=>{if(b.disabled||modalSaving)return;if(t.value!==initial&&!confirm('編集中の長期記憶を、未要約分から更新した内容で置き換えますか？編集内容は失われます。'))return;b.disabled=true;t.disabled=true;setModalActionBusy(true);const submit=$('modalForm').querySelector('button[type=submit]');if(submit)submit.disabled=true;try{let x=await api('/api/chats/'+id+'/summary',{method:'POST'});if(!x||typeof x.content!=='string'||!Number.isFinite(x.through_id)||x.through_id<0)throw Error('要約更新の応答を読み取れませんでした');initial=x.content;t.value=x.content;info.textContent='要約済み発言ID: '+x.through_id;modalInitialHash=modalValuesHash();refreshModalUnsaved()}catch(e){alert('未要約分を更新できませんでした: '+e.message+'。表示中の要約はそのままです。')}finally{b.disabled=false;t.disabled=false;setModalActionBusy(false);if(submit)submit.disabled=false}};show('チャット要約・長期記憶',[info,a,b],()=>api('/api/chats/'+id+'/summary',{method:'PUT',body:JSON.stringify({rules:t.value})}),{trackUnsaved:true})};
$('ide').onclick=async()=>{
    if(busy||uploading||importingChat||loadingHistory||deletingProject)return;
    const ticket=beginModalOpen();
    try{
        const id=current,x=id?await api('/api/chats/'+id+'/ide'):null;
        if(!modalOpenCurrent(ticket)||(id&&current!==id))return;
        // 応答が壊れていると undefined のチャット名や記録設定の
        // ままモーダルが開いた。開く前に検証する（タスクBW）。
        if(id&&(!x||typeof x!=='object'||typeof x.title!=='string'||typeof x.record!=='boolean'))throw Error('VS Code（Continue）連携の応答を読み取れませんでした');
        const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e};
        // Rich text with `code` spans, built without innerHTML.
        const note=text=>{const p=el('p','ideNote');text.split('`').forEach((part,i)=>p.append(i%2?el('code','',part):document.createTextNode(part)));return p};
        // A button keeps its label; the result appears next to it for a few seconds.
        const ideActionButtons=[];let ideActionRunning=false;
        const action=(row,text,run,okText)=>{const b=el('button','',text),done=el('span','ideDone');done.setAttribute('role','status');b.type='button';let doneTimer=null;ideActionButtons.push(b);
            b.onclick=async()=>{if(ideActionRunning||modalSaving)return;ideActionRunning=true;setModalActionBusy(true);for(const x of ideActionButtons)x.disabled=true;clearTimeout(doneTimer);done.textContent='';try{await run();done.textContent='✓ '+okText;doneTimer=setTimeout(()=>{done.textContent=''},4000)}catch(e){done.textContent='「'+text+'」を実行できませんでした: '+e.message+'。もう一度押して再試行してください。'}finally{ideActionRunning=false;setModalActionBusy(false);for(const x of ideActionButtons)x.disabled=false}};
            row.append(b,done)};
        const step1=el('section','ideStep'),row1=el('div','ideButtons');
        action(row1,'Continue 設定をダウンロード',()=>downloadFrom('/api/continue-config','local-ai-studio.yaml'),'ダウンロードしました');
        step1.append(el('h4','','① Continue 設定（PCごとに最初の1回だけ）'),
            note('ダウンロードした `local-ai-studio.yaml` を `%USERPROFILE%\\.continue\\configs\\` に置き、Continue の設定切り替えで「Local AI Studio」を選ぶ。'),
            note('全アプリ共通で、自宅でも外出先でも同じファイルを使える。IDE 接続用キー入りなので、共有・Git 登録はしない。'),row1);
        const step2=el('section','ideStep');
        step2.append(el('h4','','② アプリごとのルールファイル'));
        if(!x){
            step2.append(note('使うチャットを開いてから「VS Code」を押すと、そのチャット用のルールファイルを取得できる。'));
        }else{
            const response=await directFetch(appPath('/api/chats/'+id+'/continue-rule'),{headers:bearer()});
            if(!response.ok)throw await responseError(response);
            const rule=await response.text();
            if(!modalOpenCurrent(ticket)||current!==id)return;
            if(!rule.trim())throw Error('ルールファイルの応答を読み取れませんでした');
            const ta=el('textarea','ideRule');ta.value=rule;ta.readOnly=true;
            const row2=el('div','ideButtons');
            action(row2,'ルールファイルをダウンロード',async()=>saveBlob(new Blob([rule],{type:'text/markdown;charset=utf-8'}),'local-ai-studio.md'),'ダウンロードしました');
            action(row2,'内容をコピー',()=>navigator.clipboard.writeText(rule),'コピーしました');
            const l=el('label'),record=el('input'),saved=el('span','ideDone');record.type='checkbox';record.checked=x.record;saved.setAttribute('role','status');
            record.onchange=async()=>{if(record.disabled)return;const wanted=record.checked;record.disabled=true;saved.textContent='保存中…';try{await api('/api/chats/'+id+'/ide',{method:'PUT',body:JSON.stringify({record:wanted})});saved.textContent=' ✓ 保存しました'}catch(e){record.checked=!wanted;saved.textContent=' 保存できませんでした: '+e.message+'。チェックは元に戻しました。もう一度操作して再試行してください。'}finally{record.disabled=false}};
            l.append(record,document.createTextNode(' Continue の最終回答をこのチャットに保存（入力のコードも保存され得る）'),saved);
            step2.append(note('開発するアプリのフォルダに `.continue/rules/local-ai-studio.md` として置く。Continue で質問すると「'+x.title+'」チャットのプロジェクトルール・要約・参照チャットが使われる。'),
                note('中身はチャット ID だけでキーは含まないため、アプリのリポジトリに登録してよい。'),ta,row2,l);
        }
        show('VS Code（Continue）連携',[step1,step2,note('Agent は Qwen、Edit/Apply は Mellum、専門チームは Chat モードで使う。')],async()=>{});
        const submit=$('modalForm').querySelector('button[type=submit]');if(submit)submit.hidden=true;  // nothing to save: actions apply immediately
    }catch(e){if(modalOpenCurrent(ticket))alert('VS Code（Continue）連携の情報を取得できませんでした: '+e.message+'。もう一度「VS Code」を押して再試行してください。')}
};

// チャット単体の書き出し/読み込み（担当AR）。書き出しは添付実体を含まない
// ことをモーダルで明示し、読み込みは上限・JSON parse失敗・未復元警告を出す。
async function downloadExport(format,chatId){
    const r=await directFetch(appPath('/api/chats/'+chatId+'/export?format='+format),{headers:bearer()});
    if(!r.ok)throw await responseError(r);
    const blob=await r.blob();
    // 空の成功応答を保存してモーダルを閉じると、書き出せたと誤認する。
    // ファイル名の符号化が壊れている場合も生の英語エラーにせず既定名で保存する（タスクCB）。
    if(!blob.size)throw Error('書き出し内容が空でした。接続を確認してもう一度押してください。');
    const star=(r.headers.get('content-disposition')||'').match(/filename\*=UTF-8''([^;]+)/);
    let fileName='chat.'+(format==='markdown'?'md':'json');
    if(star){try{fileName=decodeURIComponent(star[1])||fileName}catch{}}
    saveBlob(blob,fileName);
}
$('exportChat').onclick=()=>{
    // 押せない理由を取り違えないよう、生成中・添付中・読み込み中・
    // 未選択を分けて知らせる（従来は生成中でも「開いてください」だった）。
    if(busy){alert('生成中は書き出せません。停止するか完了を待ってから、もう一度「書出」を押してください。');return}
    if(uploading){alert('添付をアップロード中は書き出せません。完了を待ってから、もう一度「書出」を押してください。');return}
    if(importingChat){alert('チャットを読み込み中は書き出せません。完了を待ってから、もう一度「書出」を押してください。');return}
    if(loadingHistory){alert('履歴を読み込み中は書き出せません。完了を待ってから、もう一度「書出」を押してください。');return}
    if(deletingProject){alert('プロジェクトを削除中は書き出せません。完了を待ってから、もう一度「書出」を押してください。');return}
    if(!current){alert('書き出すチャットを開いてください');return}
    const chatId=current;
    const note=document.createElement('p');
    note.textContent='このチャットの本文をファイルに書き出します。添付ファイルの実体は含まれず、名前だけが記録されます。再び読み込めるのはJSON形式です。';
    const row=document.createElement('div');row.className='ideButtons';
    const formatButtons=[];
    for(const [format,label] of [['json','JSONで書き出す（読み込み用）'],['markdown','Markdownで書き出す（閲覧用）']]){
        const b=document.createElement('button');b.type='button';b.textContent=label;
        // 両形式を同時に押すと二重ダウンロードになるため、実行中は両方止める。
        // 対象チャットはモーダルを開いた時点で固定する。
        b.onclick=async()=>{if(modalSaving)return;setModalActionBusy(true);for(const x of formatButtons)x.disabled=true;try{await downloadExport(format,chatId);$('modal').close()}catch(e){alert('チャットを'+(format==='json'?'JSON':'Markdown')+'で書き出せませんでした: '+e.message+'。チャットはそのままです。もう一度押して再試行してください。')}finally{setModalActionBusy(false);for(const x of formatButtons)x.disabled=false}};
        formatButtons.push(b);
        row.append(b);
    }
    show('チャット書き出し',[note,row],async()=>{});
    $('modalForm').querySelector('button[type=submit]').hidden=true;
};
$('importChat').onclick=()=>{
    if(importingChat)return;
    if(busy){alert('生成中はチャットを読み込めません。停止するか完了を待ってから、もう一度「チャット読込（JSON）」を押してください。');return}
    if(uploading){alert('添付をアップロード中はチャットを読み込めません。完了を待ってから、もう一度「チャット読込（JSON）」を押してください。');return}
    if(loadingHistory){alert('履歴を読み込み中はチャットを読み込めません。完了を待ってから、もう一度「チャット読込（JSON）」を押してください。');return}
    if(deletingProject){alert('プロジェクトを削除中はチャットを読み込めません。完了を待ってから、もう一度「チャット読込（JSON）」を押してください。');return}
    $('importFile').click();
};
$('importFile').onchange=async()=>{
    const file=$('importFile').files[0];$('importFile').value='';
    if(!file||busy||uploading||importingChat||loadingHistory||deletingProject)return;
    // 読み込み中は二重読み込みと、送信・切替との競合を防ぐ
    // （完了時に読み込んだチャットへ移るため、途中で送ると表示が競合する）。
    importingChat=true;$('importChat').disabled=true;updateSendButton();
    try{
    let x,importedMaybe=false;
    try{
        if(file.size>4*1024*1024)throw Error('上限4MBを超えています（'+(file.size/1048576).toFixed(1)+'MB）。分割して書き出したJSONを選んでください。');
        let payload;
        try{payload=JSON.parse(await file.text())}
        catch{throw Error('JSONとして読めませんでした。チャット書き出し（JSON）のファイルを選んでください。')}
        if(payload&&typeof payload==='object'&&!Array.isArray(payload))payload.project_id=projectId||null;
        x=await api('/api/chats/import',{method:'POST',body:JSON.stringify(payload)});importedMaybe=true;
        // 応答が壊れていると undefined のチャットを開こうとし、警告も
        // 失う。読み込みだけ完了している可能性があるため、再読み込みで
        // 重複させないよう一覧確認へ誘導する（タスクBV）。
        if(!x||typeof x!=='object'||x.id==null||x.id===''||(x.warnings!=null&&(!Array.isArray(x.warnings)||x.warnings.some(w=>typeof w!=='string'))))throw Error('チャット読み込みの応答を読み取れませんでした');
    }catch(e){alert(importedMaybe?'ファイル「'+file.name+'」の読み込みだけ完了している可能性があります: '+e.message+'。再読み込みする前に一覧で同じチャットが増えていないか確認してください。':'ファイル「'+file.name+'」を読み込めませんでした: '+e.message+'。既存のチャットはそのままです。ファイルを確認して再試行してください。');return}
    // 読み込み成功後の表示失敗を読み込み失敗と混同しない（タスクS）。
    try{await load(x.id)}catch(e){alert('ファイル「'+file.name+'」の読み込みは完了しましたが、チャットを開けませんでした: '+e.message+'。一覧から開いてください。');return}
    if(x.warnings?.length)alert('読み込みました。\n'+x.warnings.join('\n'));
    }finally{importingChat=false;$('importChat').disabled=false;updateSendButton()}
};
// 開発管理画面への入口はここ1つ。戻る導線は遷移先の「← チャット」。
// /remote への入口はアカウントメニューのシステム設定側（index-ui.js）。
$('devJobs').onclick=()=>{location.href=appPath('/dev')};
// モデル選択と思考設定の連動（担当AV）。Mellumは思考（thinking）非対応
// （healthのthinking_supported=false）のため、選択中は思考設定を無効化して
// 理由をtitleで示す。元の思考設定値は保持し、他モードへ戻すとそのまま使える。
// 選択は次回訪問時に復元する（保存値が現在の選択肢に無ければ無視する）。
const modeSelect=$('mode'),effortSelect=$('effort');
const modelPrefKey='localai_model_pref';
function syncEffortAvailability(){
    const noThinking=modeSelect.value==='mellum';
    // 生成中は思考設定を変えても実行中の生成に効かないため、モデル
    // 選択と同じく理由付きで止める（タスクAU）。生成中の理由を
    // Mellum 非対応より先に示し、完了後は元の理由へ戻す。
    const generating=typeof busy!=='undefined'&&busy;
    effortSelect.disabled=noThinking||generating;
    effortSelect.title=generating?'生成中は思考設定を変更できません。停止するか完了を待ってください':noThinking?'Mellumは思考（thinking）非対応のため思考設定は使えません':'思考の深さ（思考対応モデルのみ）';
    effortSelect.setAttribute('aria-disabled',String(noThinking||generating));
}
function saveModelPref(){try{localStorage.setItem(modelPrefKey,JSON.stringify({mode:modeSelect.value,effort:effortSelect.value}))}catch{}}
(function restoreModelPref(){
    try{
        const pref=JSON.parse(localStorage.getItem(modelPrefKey)||'null');
        if(pref&&[...modeSelect.options].some(o=>o.value===pref.mode))modeSelect.value=pref.mode;
        if(pref&&[...effortSelect.options].some(o=>o.value===pref.effort))effortSelect.value=pref.effort;
    }catch{}
    syncEffortAvailability();
})();
modeSelect.onchange=()=>{syncEffortAvailability();saveModelPref()};
effortSelect.onchange=saveModelPref;
// VRAM表示の要約（担当AV）。生JSONだけでは使用率や読込中モデルが読み取りにくい
// ため、要点を先に出し、生JSONは詳細（details）として残す。取得失敗は
// 「なし」と混同しないよう不明・エラーとして明示する。
function vramSummaryText(x){
    const lines=[],gpu=x&&x.gpu;
    if(gpu){
        const pct=gpu.total_mib?Math.round(gpu.used_mib/gpu.total_mib*100):null;
        lines.push('GPU: '+(gpu.name||'不明'));
        lines.push('VRAM使用: '+gpu.used_mib+' / '+gpu.total_mib+' MiB'+(pct===null?'':'（'+pct+'%）')+'、空き '+gpu.free_mib+' MiB');
        lines.push(gpu.others_used_mib==null?'内訳: 計測できませんでした':'内訳: Ollama '+gpu.ollama_used_mib+' MiB / 画面表示・他のアプリ '+gpu.others_used_mib+' MiB');
    }else lines.push('GPU: 取得できませんでした');
    if(Array.isArray(x&&x.loaded_models)){
        if(x.loaded_models.length)for(const m of x.loaded_models)lines.push('読込中: '+m.name+(m.ps_report_incomplete?'（VRAM 不明: Ollama の報告が不完全。実使用量は上の VRAM使用を参照）':m.size_vram!=null?'（VRAM '+Math.round(m.size_vram/1048576)+' MiB）':'')+(m.context_length?'、コンテキスト '+m.context_length:''));
        else lines.push('読込中モデル: なし');
    }else lines.push('読込中モデル: 不明（取得失敗）');
    if(x&&x.errors&&x.errors.length)lines.push('エラー: '+x.errors.join(' / '));
    if(x&&x.measured_at)lines.push('測定時刻: '+new Date(x.measured_at*1000).toLocaleTimeString());
    return lines.join('\n');
}
function benchmarkSummaryText(x){
    const lines=['実測プローブ: '+x.model+' / コンテキスト '+x.num_ctx+' / 結果 '+(x.status==='pass'?'合格（短時間プローブ）':x.status)];
    if(x.sampled_peak_mib!=null)lines.push('VRAMピーク: '+x.sampled_peak_mib+' MiB'+(x.sampled_min_free_mib!=null?'、最小空き '+x.sampled_min_free_mib+' MiB':''));
    if(x.load_seconds!=null)lines.push('読込時間: '+x.load_seconds.toFixed(1)+' 秒');
    if(x.generation_tps!=null)lines.push('生成速度: '+x.generation_tps+' t/s');
    if(x.error)lines.push('エラー: '+x.error);
    lines.push('※短時間プローブは全コンテキスト保証ではない');
    return lines.join('\n');
}
$('gpuInfo').onclick=async()=>{if(busy||uploading||$('gpuInfo').disabled)return;const ticket=beginModalOpen();try{let x=await api('/api/v1/vram');if(!modalOpenCurrent(ticket))return;if(!x||typeof x!=='object'||Array.isArray(x))throw Error('GPU情報の応答を読み取れませんでした');let out=document.createElement('pre');out.style.cssText='white-space:pre-wrap;max-height:50vh;overflow:auto';out.textContent=vramSummaryText(x);let raw=document.createElement('details'),rawTitle=document.createElement('summary'),rawBody=document.createElement('pre');rawTitle.textContent='生データ（JSON）';rawBody.style.cssText='white-space:pre-wrap;max-height:40vh;overflow:auto';rawBody.textContent=JSON.stringify(x,null,2);raw.append(rawTitle,rawBody);let [a,m]=field('モデル','select',''),[b,c]=field('計測コンテキスト','select','');for(let k of ['qwen','gemma','mellum'])opt(m,k,k);for(let k of [4096,8192,16384,24576,32768])opt(c,k,k);let run=document.createElement('button');run.type='button';run.textContent='短時間の実測プローブ';run.onclick=async()=>{if(run.disabled||modalSaving)return;const model=m.value,ctx=Number(c.value);run.disabled=true;m.disabled=true;c.disabled=true;setModalActionBusy(true);try{out.textContent='測定中…（'+model+' / コンテキスト '+ctx+'）';let result=await api('/api/v1/vram/benchmark',{method:'POST',body:JSON.stringify({model,num_ctx:ctx})});if(!result||typeof result!=='object'||typeof result.model!=='string'||typeof result.status!=='string'||!Number.isFinite(result.num_ctx)||(result.load_seconds!=null&&!Number.isFinite(result.load_seconds)))throw Error('実測プローブの応答を読み取れませんでした。測定だけ完了している可能性があるため、GPU情報を開き直して確認してください');out.textContent=benchmarkSummaryText(result);rawBody.textContent=JSON.stringify(result,null,2)}catch(e){out.textContent='実測プローブを実行できませんでした: '+model+' / コンテキスト '+ctx+' / '+e.message+'。モデルと計測コンテキストを確認して再試行してください。'}finally{run.disabled=false;m.disabled=false;c.disabled=false;setModalActionBusy(false)}};show('GPU測定（全コンテキスト保証ではない）',[out,a,b,run,raw],async()=>{},{submitHidden:true})}catch(e){if(modalOpenCurrent(ticket))alert('GPU情報を取得できませんでした: '+e.message+'。もう一度押して再試行してください。')}};

// ショートカット・フォーカス移動（担当AX）。既存は入力欄のEnter送信だけ
// で、検索・一覧・モーダルへはTabを何度も押す必要があった。全体
// ショートカットはCtrl/Cmd併用のみとし、通常入力やIME変換中
// （isComposing）・モーダル表示中には発火させない。
let modalReturnFocus=null;
function syncSidebarToggle(){$('toggle').setAttribute('aria-expanded',String($('sidebar').classList.contains('open')))}
new MutationObserver(syncSidebarToggle).observe($('sidebar'),{attributes:true,attributeFilter:['class']});
syncSidebarToggle();
// モーダルを開いた要素を覚え、閉じたらそこへ戻す（消えた・隠れた要素
// なら入力欄へ）。表示時は最初の入力欄、無ければ「閉じる」へ移す。
document.addEventListener('click',e=>{
    if($('modal').open)return;
    const target=e.target.closest?.('button,summary,a,input,select,textarea');
    if(target)modalReturnFocus=target;
},true);
new MutationObserver(()=>{
    if(!$('modal').open)return;
    const target=$('modalBody').querySelector('input:not([type=hidden]):not([disabled]),select:not([disabled]),textarea:not([disabled])')||$('cancelModal');
    target.focus();
}).observe($('modal'),{attributes:true,attributeFilter:['open']});
$('modal').addEventListener('close',()=>{
    const back=modalReturnFocus;
    const usable=back&&back.isConnected&&!back.disabled&&!back.closest('[hidden]');
    (usable?back:$('input')).focus({preventScroll:true});
});
function showShortcuts(){
    if($('modal').open)return;
    const list=document.createElement('ul');
    for(const text of [
        'Enter: 送信（Shift+Enter: 改行）',
        'Ctrl+Enter / Cmd+Enter: 送信（タッチ画面でも）',
        'Ctrl+K / Cmd+K: チャット検索へ移動',
        'Ctrl+/ / Cmd+/: この一覧を表示',
        '検索欄で↓: チャット一覧の先頭へ移動',
        'チャット一覧で↑↓・Home・End: チャット間を移動',
        'Esc: 検索を消す／サイドバーを閉じる／モーダルを閉じる',
    ]){const item=document.createElement('li');item.textContent=text;list.append(item)}
    const note=document.createElement('p');
    note.className='hint';
    note.textContent='IME変換中とモーダル表示中は、全体ショートカットは働きません。';
    show('キーボードショートカット',[list,note],async()=>{});
    $('modalForm').querySelector('button[type=submit]').hidden=true;
}
document.addEventListener('keydown',e=>{
    const mod=e.ctrlKey||e.metaKey;
    if(mod&&!e.altKey&&!e.isComposing){
        const key=e.key.toLowerCase();
        if(key==='k'&&!e.shiftKey&&!$('modal').open){
            e.preventDefault();
            $('sidebar').classList.add('open');
            $('chatSearch').focus();
            $('chatSearch').select();
            return;
        }
        if(key==='/'&&!e.shiftKey){e.preventDefault();showShortcuts();return}
        if(e.key==='Enter'&&document.activeElement===$('input')){
            e.preventDefault();
            $('form').requestSubmit();
            return;
        }
    }
    if(e.key==='Escape'&&!e.isComposing&&!$('modal').open){
        if(document.activeElement===$('chatSearch')&&$('chatSearch').value){
            e.preventDefault();
            $('chatSearch').value='';
            scheduleChatSearch();
        }else if($('sidebar').classList.contains('open')){
            e.preventDefault();
            $('sidebar').classList.remove('open');
            $('toggle').focus();
        }
    }
});
// チャット一覧はタイトルボタン間だけを矢印で移動する（名前変更・削除は
// 従来どおりTabで届く）。検索欄の↓は先頭チャットへ入る入口にする。
function chatTitleButtons(){return [...$('list').querySelectorAll('.chatitem>button:first-child')].filter(b=>!b.disabled)}
$('chatSearch').addEventListener('keydown',e=>{
    if(e.key!=='ArrowDown'||e.isComposing)return;
    const first=chatTitleButtons()[0];
    if(first){e.preventDefault();first.focus()}
});
$('list').addEventListener('keydown',e=>{
    if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return;
    const titles=chatTitleButtons();
    const index=titles.indexOf(document.activeElement);
    if(index<0)return;
    e.preventDefault();
    const next=e.key==='Home'?0
        :e.key==='End'?titles.length-1
        :Math.min(titles.length-1,Math.max(0,index+(e.key==='ArrowDown'?1:-1)));
    titles[next]?.focus();
});

// 未送信の下書きはメモリ内のみのため、再読み込み・タブを閉じる操作で
// 黙って消えないよう離脱前に確認する（remote画面の設定未保存警告と
// そろえる、タスクCK）。ログイン切替等で下書きを消してから
// 再読み込みする経路は drafts・入力欄とも空のため確認が出ない。
addEventListener('beforeunload',e=>{if(drafts.size||$('input').value){e.preventDefault();e.returnValue=''}});

// 承認カード（§72）。承認後に始まったジョブ・テスト・背景実行は、既存の完了通知で追う。
Approvals.mount($('approvals'),{chatId:()=>current,keyHeaders:bearer,onExecuted:record=>{
    const r=record.result||{};
    if(r.execution_id)watchChatExecution(r.execution_id,r.status);
    if(r.test_run_id)watchChatTest(r.test_run_id,r.status);
    else if(typeof r.id==='string'&&['queued','running'].includes(r.status))watchChatJob(r.id,r.status);
}});
init();setInterval(()=>{if(signedIn&&!accountWithoutChat(accountMe))check()},15000);
