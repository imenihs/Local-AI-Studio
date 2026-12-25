// Local AI Studio 開発管理画面: 共通基盤・アカウント表示・意味欄・開発計画入力（設計ID Rでdev.htmlから分割）。
'use strict';
const $=id=>document.getElementById(id), apiBase='/api/v1/dev', activeStates=['queued','running'];
const appBase=new URL('.',location.href).pathname;const appPath=path=>appBase+path.replace(/^\//,'');const remoteWeb=appBase!=='/';const keySlot='localai_key';if(remoteWeb)sessionStorage.removeItem('localai_key:'+appBase);let key=remoteWeb?'':sessionStorage.getItem(keySlot)||'', signedIn=true, selected=null, detail=null, diffLoadedFor=null, offset=0, pageSize=30, cursor=0, events=[], diff='', refreshing=false, selectedWorkflow=null, workflowData=null, formRetry=null, generation=0, prevJobStates=null, unreadJobs=new Set(), notifyMessages=[];
$('key').value=key;
const fmtDate=v=>v==null?'—':new Date(v*1000).toLocaleString('ja-JP'), sec=v=>v==null?'—':Number(v).toFixed(1)+' s', value=v=>v==null?'—':String(v), pretty=v=>JSON.stringify(v,null,2), text=(id,v)=>{$(id).textContent=v==null?'—':approvalNotice&&String(v).includes(approvalNotice)?approvalNotice:String(v);};
// 「毎回確認」で承認待ちになったときの説明（§88）。各ボタンの「失敗しました。
// もう一度実行してください」に包まれると誤解を招くので、説明だけを表示する。
let approvalNotice='';
function error(e){text('globalError',e?String(e.message||e):'')}
// API 共通入口。no-store で取得し、204 は null、エラーはサーバの detail を優先して表示する。
// 中継経由（remoteWeb）では Bearer キーを送らずセッションに任せる。
// detailは文字列とは限らない（入力検証エラーは[{loc,msg}]）。項目名付きで読める形へ整える。
function detailText(detail){if(typeof detail==='string')return detail;if(Array.isArray(detail))return detail.map(item=>{if(typeof item==='string')return item;const field=Array.isArray(item?.loc)?item.loc.filter(x=>x!=='body').join('.'):'';const message=item?.msg||item?.message||'';return message?(field?field+': '+message:message):''}).filter(Boolean).join('／');if(detail&&typeof detail==='object')return detail.msg||detail.message||'';return ''}
// detailが無い応答でも権限不足・対象なし・競合を「HTTP 403」等の
// 生表示にせず確認先を示す。通信断も生の英語で出さない（タスクBP）。
function httpErrorText(status){return status===401?'認証が必要です。接続キーとログインを確認してください。（HTTP 401）':status===403?'この操作を行う権限がありません。ログイン中のアカウントと権限を確認してください。（HTTP 403）':status===404?'対象が見つかりませんでした。削除済みか、表示が古い可能性があります。「更新」で確認してください。（HTTP 404）':status===409?'ほかの操作と競合しました。「更新」で現在の状態を確認してからもう一度お試しください。（HTTP 409）':status===429?'混み合っています。時間をおいてもう一度お試しください。（HTTP 429）':status>=500?'サーバー側でエラーが発生しました。時間をおいてもう一度お試しください。（HTTP '+status+'）':'通信エラー（HTTP '+status+'）'}
async function api(path,options={}){let r;try{r=await fetch(appPath(path),{...options,cache:'no-store',headers:{...(remoteWeb||!key?{}:{Authorization:'Bearer '+key}),'Content-Type':'application/json',...(options.headers||{})}})}catch(e){throw Error(navigator.onLine===false?'オフラインです。接続が戻ったらもう一度お試しください。':'サーバーに接続できませんでした。接続を確認してもう一度お試しください。')}if(r.status===204)return null;let data;try{data=await r.json()}catch{if(r.ok)throw Error('サーバー応答を読み取れませんでした。接続を確認してもう一度お試しください。');throw Error(httpErrorText(r.status))}if(!r.ok){const err=Error(detailText(data.detail)||data.error||httpErrorText(r.status));err.status=r.status;if(r.headers?.get?.('X-Error-Code')==='APPROVAL_REQUIRED'){approvalNotice=err.message;showApprovals()}throw err}return data}
// 作られた承認待ちのカードを、すぐに見える位置へ出す。
async function showApprovals(){try{await Approvals.refresh();const panel=$('approvalPanel');if(!panel.hidden)panel.scrollIntoView({block:'start'})}catch{}}
const post=(path,obj)=>api(path,{method:'POST',body:JSON.stringify(obj)});
// アカウント共通表示（担当AO）。メイン画面（担当AL/AK）と同じ主体・
// role・期限の文言契約で /api/auth/me を表示する。新規共有JSは公開
// ページ列挙（app.py/mcp_gateway.py）と配信経路の変更が要るため作らず、
// dev/remote 両画面に同じ DOM id・文言で置き、テストで parity を固定する。
// 取得失敗で画面本体を止めず、前主体の表示を残さない。username は
// textContent 経由でのみ表示する（innerHTML を使わない）。
let accountExpiresAt=null,accountTimer=null,accountLabel='主体を確認中…',accountBadgeTicket=0;
const accountRoleLabel=role=>({admin:'管理者',operator:'開発者',developer:'開発専用',chat:'チャット利用者'})[role]||'不明';
// 主体情報の応答が壊れていると username 等が [object Object] や
// undefined で表示された。表示前に検証し、既存の取得失敗案内へ
// 回す（タスクBZ）。
const validAccountMe=me=>!!me&&typeof me==='object'&&!Array.isArray(me)&&typeof me.kind==='string'&&!!me.kind&&typeof me.role==='string'&&!!me.role&&(me.username==null||typeof me.username==='string')&&(!['user','gateway_user'].includes(me.kind)||!!me.username)&&(me.categories==null||(Array.isArray(me.categories)&&me.categories.every(k=>typeof k==='string')));
// 工程表の役割・状態は生値（planning/running等）でなく日本語ラベルで出す。未知値は生値を残し、原因調査を妨げない。
const stepRoleLabels={planning:'計画',code:'実装',design:'設計',review:'レビュー',test_design:'テスト設計',general:'汎用'};
const stepStatusLabels={queued:'待機中',running:'実行中',completed:'完了',failed:'失敗',cancelled:'中止',interrupted:'中断',needs_review:'承認待ち',timeout:'時間上限超過',skipped:'未実行'};
const stepRoleLabel=role=>stepRoleLabels[role]||role||'—';
const stepStatusLabel=status=>stepStatusLabels[status]||status||'—';
// ジョブの処理段階（stage）はサーバ側の英語文のため、既知の値は日本語化し、未知値は生値を残す。
const jobStageLabels={'auto-promoted and committed':'正式反映・コミット済み','awaiting local review':'ローカルレビュー待ち','verification failed':'検証失敗',snapshot:'候補作成中',interrupted:'中断',queued:'待機中',running:'実行中',completed:'完了',failed:'失敗',cancelled:'中止'};
const jobStageLabel=stage=>jobStageLabels[stage]||stage||'—';
function accountRemaining(seconds){
    if(seconds<=0)return '期限切れ';
    const total=Math.ceil(seconds);
    if(total<60)return 'あと約'+total+'秒';
    const minutes=Math.ceil(total/60);
    if(minutes<60)return 'あと約'+minutes+'分';
    const hours=Math.floor(minutes/60),rest=minutes%60;
    return 'あと約'+hours+'時間'+(rest?rest+'分':'');
}
function renderAccountBadge(){
    const el=$('accountBadge');if(!el)return;
    if(!accountExpiresAt){el.textContent=accountLabel;el.classList.remove('warn');el.title=accountLabel.startsWith('主体表示の取得失敗')?accountLabel:'ログイン主体・ロール・セッション期限';return}
    const seconds=(accountExpiresAt-Date.now())/1000;
    if(seconds<=0){
        el.textContent=accountLabel+' / セッション期限切れ。再度ログインしてください';
        el.classList.add('warn');
        if(accountTimer){clearInterval(accountTimer);accountTimer=null}
        return;
    }
    const until=new Date(accountExpiresAt).toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
    const warn=seconds<=30*60;
    el.classList.toggle('warn',warn);
    const label=accountLabel+' / '+(warn?'まもなくセッション期限切れ ':'セッション期限 ')+until+'（'+accountRemaining(seconds)+'）'+(warn?'。再ログインで延長できます':'');
    if(el.textContent!==label)el.textContent=label;
    el.title='セッション期限: '+new Date(accountExpiresAt).toLocaleString('ja-JP');
}
function setAccountBadge(me){
    const individual=!!me&&(me.kind==='user'||me.kind==='gateway_user')&&!!me.username;
    const shared=!!me&&['api_key','gateway_key','mcp_key'].includes(me.kind);
    if(individual)accountLabel=me.username+' / '+(me.kind==='gateway_user'?'中継ユーザー':'直接ユーザー')+' / '+accountRoleLabel(me.role)+' ('+me.role+')';
    else if(shared)accountLabel='共有キー接続 / 個別アカウントではありません / '+accountRoleLabel(me.role)+'相当 ('+me.role+')';
    else if(me)accountLabel='認証方式不明 / 権限を確認できません';
    else accountLabel='未ログイン / 認証が必要';
    // 残り秒数を優先し、ブラウザとサーバの時計ずれで残り時間がずれないようにする。
    const remain=me?.session_expires_in_seconds,at=me?.session_expires_at;
    if(typeof remain==='number'&&Number.isFinite(remain)&&remain>0)accountExpiresAt=Date.now()+remain*1000;
    else if(typeof at==='number'&&Number.isFinite(at)&&at>0)accountExpiresAt=at*1000;
    else accountExpiresAt=null;
    if(!accountExpiresAt&&me)accountLabel+=' / セッション期限: 表示なし（中継・共有キーのため）';
    if(accountTimer){clearInterval(accountTimer);accountTimer=null}
    renderAccountBadge();
    if(accountExpiresAt)accountTimer=setInterval(renderAccountBadge,1000);
}
async function loadAccountBadge(){
    // 古い取得結果・失敗で新しい主体表示を上書きしない（タスクZ）。
    const ticket=++accountBadgeTicket;
    try{const me=await api('/api/auth/me');if(ticket!==accountBadgeTicket)return;if(!validAccountMe(me))throw Error('アカウント情報の応答を読み取れませんでした');setAccountBadge(me)}
    catch(e){if(ticket!==accountBadgeTicket)return;
        if(e.status===401)setAccountBadge(null);
        else{accountExpiresAt=null;if(accountTimer){clearInterval(accountTimer);accountTimer=null}accountLabel='主体表示の取得失敗: '+e.message+'。接続を確認して「更新」を押してください';renderAccountBadge()}
    }
}
// 背景タブではタイマーが間引かれるため、戻った時点で即時再描画する。
document.addEventListener('visibilitychange',()=>{if(!document.hidden){renderAccountBadge();if($('autoRefresh').checked)refresh()}});
// 入力中のジョブ指示・開発計画・コミットメッセージは画面内にしか
// 無いため、再読み込み・タブを閉じる操作で黙って消えないよう離脱前に
// 確認する（remote画面の設定未保存警告とそろえる、タスクCK）。
// コミット対象パスは状態取得で自動入力されるため対象に含めない。
addEventListener('beforeunload',e=>{if(jobFormDirty()||workflowDirty()||$('gitMessage').value.trim()){e.preventDefault();e.returnValue=''}});

// DOM 組み立ては textContent 経由で行い innerHTML を使わない（ジョブ名等の文字列による XSS 防止）。
function node(tag,txt,cls){let n=document.createElement(tag);if(txt!=null)n.textContent=txt;if(cls)n.className=cls;return n}
function metrics(target,rows){$(target).replaceChildren(...rows.map(([label,v,sub])=>{let d=node('div');d.append(node('small',label),node('strong',v));if(sub)d.append(node('small',sub));return d}))}
function badge(status,label){return node('span',label||status,'badge '+status)}
// イベントログ・差分のテキスト保存（Blob 経由、URL は使用後に解放する）。
function save(name,body){const url=URL.createObjectURL(new Blob([body],{type:'text/plain;charset=utf-8'}));let a=node('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
function lines(id){return $(id).value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean)}
// 意味ごとの入力欄（設計ID R）。編集範囲・パッチ・開発計画はJSONを
// 直接書かせず、ファイル・行・置換前後・工程などの欄で編集し、
// 送信直前だけサーバー形式へ変換する。
function fieldError(el,message){el.setAttribute('aria-invalid','true');el.focus();throw new Error(message)}
function labeledInput(labelText,cls,attrs={}){const label=node('label',labelText);const input=document.createElement(attrs.tag||'input');input.className=cls;for(const[k,v]of Object.entries(attrs)){if(k!=='tag')input.setAttribute(k,v)}input.addEventListener('input',()=>input.removeAttribute('aria-invalid'));label.append(input);return[label,input]}
function removeRowButton(row,label){const b=node('button','削除');b.type='button';b.setAttribute('aria-label',label+'を削除');b.onclick=()=>row.remove();return b}
function addRangeRow(container,file='',start='',end=''){
    const row=node('div',null,'fields range-row');
    const [fl,fi]=labeledInput('ファイル','range-file',{value:file,placeholder:'app.py',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});
    const [sl,si]=labeledInput('開始行','range-start',{type:'number',inputmode:'numeric',min:'1',value:start});
    const [el,ei]=labeledInput('終了行','range-end',{type:'number',inputmode:'numeric',min:'1',value:end});
    row.append(fl,sl,el,removeRowButton(row,'編集範囲'));container.append(row);return row;
}
function collectRanges(container,label){
    const ranges={};
    for(const row of container.querySelectorAll('.range-row')){
        const file=row.querySelector('.range-file'),start=row.querySelector('.range-start'),end=row.querySelector('.range-end');
        if(!file.value.trim()&&!start.value&&!end.value)continue;
        if(!file.value.trim())fieldError(file,label+'のファイル名を入力してください');
        const s=Number(start.value),e=Number(end.value);
        if(!Number.isInteger(s)||s<1)fieldError(start,label+'「'+file.value.trim()+'」の開始行は1以上の整数で入力してください');
        if(!Number.isInteger(e)||e<s)fieldError(end,label+'「'+file.value.trim()+'」の終了行は開始行以上の整数で入力してください');
        if(ranges[file.value.trim()])fieldError(file,label+'「'+file.value.trim()+'」が重複しています。1ファイル1範囲にしてください');
        ranges[file.value.trim()]={start:s,end:e};
    }
    return ranges;
}
// 改名の行では「ファイル」に新しい名前を入れる。中身も直すときは、同じ
// 新しい名前で置換の行を足す（§105）。
function addPatchRow(container,file='',kind='edits',oldText='',newText='',from=''){
    const row=node('div',null,'fields patch-row');
    const [fl,fi]=labeledInput('ファイル','patch-file',{value:file,placeholder:'sample.py',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});
    const kindLabel=node('label','編集方法');const kindSelect=document.createElement('select');kindSelect.className='patch-kind';
    for(const[v,t]of[['edits','置換（置換前→置換後）'],['content','全文（新規ファイル）'],['rename','改名（名前を変える）']]){const o=node('option',t);o.value=v;kindSelect.append(o)}
    kindSelect.value=kind;kindLabel.append(kindSelect);
    const [ol,oi]=labeledInput('置換前','patch-old',{tag:'textarea',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});oi.value=oldText;
    const [nl,ni]=labeledInput('置換後／全文','patch-new',{tag:'textarea',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});ni.value=newText;
    const [ml,mi]=labeledInput('元の名前','patch-from',{value:from,autocapitalize:'off',autocorrect:'off',spellcheck:'false'});
    const sync=()=>{const k=kindSelect.value;ol.hidden=k!=='edits';nl.hidden=k==='rename';ml.hidden=k!=='rename';fl.firstChild.textContent=k==='rename'?'新しい名前':'ファイル'};kindSelect.onchange=sync;sync();
    row.append(kindLabel,ml,fl,ol,nl,removeRowButton(row,'編集'));container.append(row);return row;
}
function collectPatches(container,label){
    const patches={};
    for(const row of container.querySelectorAll('.patch-row')){
        const file=row.querySelector('.patch-file'),kind=row.querySelector('.patch-kind').value;
        const oldText=row.querySelector('.patch-old'),newText=row.querySelector('.patch-new');
        const from=row.querySelector('.patch-from'),rename=kind==='rename';
        // 隠した欄に残った文字は使わない。編集方法を変えた後の書きかけのため。
        if(!file.value.trim()&&!(rename?from.value.trim():oldText.value||newText.value))continue;
        if(!file.value.trim())fieldError(file,label+(rename?'の新しい名前を入力してください':'のファイル名を入力してください'));
        const name=file.value.trim();
        if(kind==='content'){
            if(patches[name])fieldError(file,label+'「'+name+'」は全文指定のため1件だけにしてください');
            patches[name]={content:newText.value};
        }else if(rename){
            const old=from.value.trim();
            if(!old)fieldError(from,label+'「'+name+'」の元の名前を入力してください');
            if(old.toLowerCase()===name.toLowerCase())fieldError(from,label+'「'+name+'」は、大文字と小文字のほかも変えてください');
            if(patches[name]?.content!=null)fieldError(file,label+'「'+name+'」に全文と改名は混在できません');
            if(patches[name]?.from)fieldError(file,label+'「'+name+'」の改名は1件だけにしてください');
            patches[name]={from:old,edits:patches[name]?.edits||[]};
        }else{
            if(!oldText.value)fieldError(oldText,label+'「'+name+'」の置換前を入力してください');
            if(patches[name]?.content!=null)fieldError(file,label+'「'+name+'」に全文と置換は混在できません');
            (patches[name]??={edits:[]}).edits.push({old:oldText.value,new:newText.value});
        }
    }
    return patches;
}
// 改名した2つの名前を、新規と消すファイルの一覧に足す。同じ名前を2か所に
// 書かせない。すでに書いてあれば、そのまま使う。
function declareRenames(patches,newFiles,deleted){
    for(const [name,p] of Object.entries(patches))if(p.from){
        if(!newFiles.includes(name))newFiles.push(name);
        if(!deleted.includes(p.from))deleted.push(p.from);
    }
}
function setRangeRows(container,ranges){container.replaceChildren();for(const[name,r]of Object.entries(ranges||{}))addRangeRow(container,name,r.start,r.end);if(!container.children.length)addRangeRow(container)}
function setPatchRows(container,patches){container.replaceChildren();for(const[name,p]of Object.entries(patches||{})){if(p.content!=null)addPatchRow(container,name,'content','',p.content);else{if(p.from)addPatchRow(container,name,'rename','','',p.from);for(const e of p.edits||[])addPatchRow(container,name,'edits',e.old,e.new)}}if(!container.children.length)addPatchRow(container)}
$('addRange').onclick=()=>addRangeRow($('rangeRows')).querySelector('.range-file').focus();
$('addPatch').onclick=()=>addPatchRow($('patchRows')).querySelector('.patch-file').focus();
setRangeRows($('rangeRows'),{});setPatchRows($('patchRows'),{});

// 指示書の矛盾について、どちらに従うか（§84）。番号は保留されたときのエラーに出る。
function collectDecisions(id,fail){
    return lines(id).map(line=>{
        const hit=line.match(/^\[?([0-9a-f]{12})\]?\s*[:：]\s*(.{1,500})$/);
        if(!hit)fail('「12桁の番号: 判断と理由（500文字まで）」の形で、1行に1件書いてください: '+line.slice(0,40));
        return {id:hit[1],decision:hit[2]};
    });
}
// 開発計画も工程ごとの意味欄で編集する。代替経路（fallback）も
// 方式・指示・受入条件・範囲・パッチの欄に分ける。
function addWorkflowStep(step={}){
    const box=node('fieldset',null,'workflow-step');box.append(node('legend','工程'));
    const fields=node('div',null,'fields');
    const [gl,goal]=labeledInput('改修目標','wf-goal',{tag:'textarea',maxlength:'8000'});goal.value=step.goal||'';
    const [fl,files]=labeledInput('既存ファイル（1行1件）','wf-files',{tag:'textarea',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});files.value=(step.files||[]).join('\n');
    const [nl,news]=labeledInput('新規ファイル（1行1件）','wf-new-files',{tag:'textarea',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});news.value=(step.new_files||[]).join('\n');
    const [dl,gone]=labeledInput('消すファイル（1行1件・パッチ方式だけ）','wf-deleted-files',{tag:'textarea',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});gone.value=(step.deleted_files||[]).join('\n');
    const [wl,workspace]=labeledInput('ワークスペース','wf-workspace',{value:step.workspace||'self',autocapitalize:'off',autocorrect:'off',spellcheck:'false'});
    const modeLabel=node('label','実装経路');const mode=document.createElement('select');mode.className='wf-mode';
    for(const[v,t]of[['auto','自動'],['direct','直接'],['patch','パッチ']]){const o=node('option',t);o.value=v;mode.append(o)}
    mode.value=step.mode||'auto';modeLabel.append(mode);
    const [pl,plan]=labeledInput('設計・実装指示','wf-plan',{tag:'textarea'});plan.value=step.plan||'';
    const [al,acceptance]=labeledInput('受入条件','wf-acceptance',{tag:'textarea'});acceptance.value=step.acceptance||'';
    const reviewLabel=node('label',null,'inline');const review=document.createElement('input');review.type='checkbox';review.className='wf-local-review';review.checked=step.local_review??true;reviewLabel.append(review,document.createTextNode('ローカルLLMレビューを行う'));
    fields.append(gl,fl,nl,dl,wl,modeLabel,pl,al,reviewLabel);box.append(fields);
    const rangeBox=node('div');rangeBox.append(node('p','編集行範囲（任意）','muted subtle'));const rangeRows=node('div',null,'wf-range-rows');rangeBox.append(rangeRows);
    const addRange=node('button','＋ 編集範囲');addRange.type='button';addRange.onclick=()=>addRangeRow(rangeRows).querySelector('.range-file').focus();rangeBox.append(addRange);box.append(rangeBox);
    setRangeRows(rangeRows,step.ranges);
    const patchBox=node('div');patchBox.append(node('p','厳密な編集内容（パッチ方式では必須）','muted subtle'));const patchRows=node('div',null,'wf-patch-rows');patchBox.append(patchRows);
    const addPatch=node('button','＋ 編集');addPatch.type='button';addPatch.onclick=()=>addPatchRow(patchRows).querySelector('.patch-file').focus();patchBox.append(addPatch);box.append(patchBox);
    setPatchRows(patchRows,step.patches);
    const fb=step.fallback||{};
    const fbBox=node('fieldset');fbBox.append(node('legend','代替経路（任意・失敗時に最大1回）'));
    const fbFields=node('div',null,'fields');
    const fbModeLabel=node('label','代替方式');const fbMode=document.createElement('select');fbMode.className='wf-fallback-mode';
    for(const[v,t]of[['','なし'],['direct','直接'],['patch','パッチ']]){const o=node('option',t);o.value=v;fbMode.append(o)}
    fbMode.value=fb.mode||'';fbModeLabel.append(fbMode);
    const [fpl,fbPlan]=labeledInput('代替の設計・実装指示','wf-fallback-plan',{tag:'textarea'});fbPlan.value=fb.plan||'';
    const [fal,fbAcceptance]=labeledInput('代替の受入条件','wf-fallback-acceptance',{tag:'textarea'});fbAcceptance.value=fb.acceptance||'';
    fbFields.append(fbModeLabel,fpl,fal);fbBox.append(fbFields);
    const fbRangeRows=node('div',null,'wf-fallback-range-rows');fbBox.append(node('p','代替の編集行範囲（任意）','muted subtle'),fbRangeRows);
    const fbAddRange=node('button','＋ 編集範囲');fbAddRange.type='button';fbAddRange.onclick=()=>addRangeRow(fbRangeRows).querySelector('.range-file').focus();fbBox.append(fbAddRange);
    setRangeRows(fbRangeRows,fb.ranges);
    const fbPatchRows=node('div',null,'wf-fallback-patch-rows');fbBox.append(node('p','代替の厳密な編集内容（パッチ方式では必須）','muted subtle'),fbPatchRows);
    const fbAddPatch=node('button','＋ 編集');fbAddPatch.type='button';fbAddPatch.onclick=()=>addPatchRow(fbPatchRows).querySelector('.patch-file').focus();fbBox.append(fbAddPatch);
    setPatchRows(fbPatchRows,fb.patches);
    box.append(fbBox,removeRowButton(box,'工程'));
    $('workflowSteps').append(box);return box;
}
$('addWorkflowStep').onclick=()=>addWorkflowStep().querySelector('.wf-goal').focus();
addWorkflowStep();
function workflowDirty(){return [...$('workflowForm').querySelectorAll('input,textarea')].some(el=>el.type!=='checkbox'&&el.value.trim()&&el.value.trim()!=='self')}
function collectWorkflowRequest(){
    const title=$('workflowTitle');
    if(!title.value.trim())fieldError(title,'計画名を入力してください');
    const steps=[...$('workflowSteps').querySelectorAll('.workflow-step')].map((box,i)=>{
        const at='工程'+(i+1);
        const step={goal:box.querySelector('.wf-goal').value.trim(),
            files:box.querySelector('.wf-files').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean),
            new_files:box.querySelector('.wf-new-files').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean),
            workspace:box.querySelector('.wf-workspace').value.trim()||'self',
            mode:box.querySelector('.wf-mode').value,
            local_review:box.querySelector('.wf-local-review').checked};
        const plan=box.querySelector('.wf-plan').value.trim(),acceptance=box.querySelector('.wf-acceptance').value.trim();
        if(plan)step.plan=plan;if(acceptance)step.acceptance=acceptance;
        const ranges=collectRanges(box.querySelector('.wf-range-rows'),at+'の編集行範囲');
        if(Object.keys(ranges).length)step.ranges=ranges;
        const patches=collectPatches(box.querySelector('.wf-patch-rows'),at+'の厳密な編集内容');
        const deleted=box.querySelector('.wf-deleted-files').value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
        if(step.mode==='patch')declareRenames(patches,step.new_files,deleted);
        if(deleted.length)step.deleted_files=deleted;
        // 消すだけの工程には編集が無い。空のまま送り、入力漏れと区別する。
        if(Object.keys(patches).length||deleted.length&&step.mode==='patch')step.patches=patches;
        const fbMode=box.querySelector('.wf-fallback-mode').value;
        if(fbMode){
            const fb={mode:fbMode};
            const fbPlan=box.querySelector('.wf-fallback-plan').value.trim(),fbAcceptance=box.querySelector('.wf-fallback-acceptance').value.trim();
            if(fbPlan)fb.plan=fbPlan;if(fbAcceptance)fb.acceptance=fbAcceptance;
            const fbRanges=collectRanges(box.querySelector('.wf-fallback-range-rows'),at+'の代替の編集行範囲');
            if(Object.keys(fbRanges).length)fb.ranges=fbRanges;
            const fbPatches=collectPatches(box.querySelector('.wf-fallback-patch-rows'),at+'の代替の厳密な編集内容');
            if(Object.keys(fbPatches).length)fb.patches=fbPatches;
            step.fallback=fb;
        }
        return step;
    });
    const req={title:title.value.trim(),steps};
    const decisions=collectDecisions('workflowDecisions',m=>fieldError($('workflowDecisions'),'指示書の判断は'+m));
    if(decisions.length)req.instruction_decisions=decisions;
    if($('workflowParent').value.trim())req.parent_job_id=$('workflowParent').value.trim();
    return req;
}
// 開発計画は投入（フォーム無効化）前に構造まで検証する。構造不足は
// サーバーの汎用英語エラーでしか分からなかったため、欄名と直し方を示す。
function workflowFieldError(message){const el=$('workflowTitle');el.setAttribute('aria-invalid','true');el.focus();throw new Error(message)}
function validateWorkflowRequest(){
    const req=collectWorkflowRequest();
    if(req.title.length>200)workflowFieldError('計画名は200文字以内で入力してください。');
    if(req.steps.length<1||req.steps.length>12)workflowFieldError('工程は1〜12件で入力してください（現在: '+req.steps.length+'件）。');
    let workspace=null;
    req.steps.forEach((step,i)=>{
        const at='工程'+(i+1);
        if(!step.goal||step.goal.length>8000)workflowFieldError(at+'の改修目標は空白でない8000文字以内で入力してください。');
        const deleted=step.deleted_files||[],count=step.files.length+step.new_files.length+deleted.length;
        if(count<1||count>8)
            workflowFieldError(at+'の既存・新規ファイルは合わせて1〜8件で入力してください。消すファイルも数に入ります。');
        if(deleted.length&&(step.mode!=='patch'||step.fallback&&step.fallback.mode!=='patch'))
            workflowFieldError(at+'でファイルを消すには、実装経路をパッチにしてください。代替経路を使うときは、代替方式もパッチにします。');
        const names=[...step.files,...step.new_files,...deleted].map(n=>n.toLowerCase());
        if(new Set(names).size!==names.length)workflowFieldError(at+'の対象ファイルが重複しています（大文字小文字違いも同じ扱い）。');
        if(step.mode!=='auto')for(const k of ['plan','acceptance'])
            if(!step[k]||step[k].length>8000)workflowFieldError(at+'は '+step.mode+' 方式のため '+(k==='plan'?'設計・実装指示':'受入条件')+' が必須です。空白でない8000文字以内で入力してください。');
        if(step.mode==='patch'){
            const keys=step.patches?Object.keys(step.patches):null;
            if(!keys||keys.length!==step.files.length+step.new_files.length||keys.some(k=>![...step.files,...step.new_files].includes(k)))
                workflowFieldError(at+'の厳密な編集内容の対象が既存・新規ファイルと一致しません。宣言した全ファイル分を入れてください。');
        }
        if(step.workspace.length>64)workflowFieldError(at+'のワークスペースは64文字以内で入力してください。');
        if(workspace===null)workspace=step.workspace;
        else if(step.workspace!==workspace)workflowFieldError('開発計画の全工程は同じワークスペースにしてください（工程1: '+workspace+'、'+at+': '+step.workspace+'）。');
    });
    $('workflowTitle').removeAttribute('aria-invalid');
    return req;
}
// モデル入出力ログの表示文。本文記録 OFF・取得不能・保存上限による抜粋を区別して示す。
function logText(p){if(!p)return '未取得';if(p.capture==='disabled')return '本文記録OFF（'+value(p.chars)+'文字）';if(p.text==null)return '取得不能';return p.text+(p.truncated?'\n[保存上限による抜粋]':'')}
function switchTab(name){document.querySelectorAll('[data-tab]').forEach(b=>{const on=b.dataset.tab===name;b.setAttribute('aria-selected',String(on));b.tabIndex=on?0:-1});document.querySelectorAll('.tab').forEach(t=>t.hidden=t.id!=='tab-'+name)}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>switchTab(b.dataset.tab));
// タブは矢印キー・Home・Endでも移動できる（roving tabindex）。
document.querySelector('.tabs').addEventListener('keydown',e=>{const tabs=[...document.querySelectorAll('[data-tab]')];const i=tabs.indexOf(document.activeElement);if(i<0)return;let j=null;if(e.key==='ArrowRight')j=(i+1)%tabs.length;else if(e.key==='ArrowLeft')j=(i-1+tabs.length)%tabs.length;else if(e.key==='Home')j=0;else if(e.key==='End')j=tabs.length-1;if(j===null)return;e.preventDefault();switchTab(tabs[j].dataset.tab);tabs[j].focus()});
// 稼働状況の取得。開発機能・本文ログ・直接パッチの有効／無効と、無効時の対処をそのまま表示する。
// 記録ファイルが壊れた・読めないことを画面に出す。止まった理由が health の応答にしか
// 無いと、記録が減ったことに気づけない。中身は出さず、場所と次の操作だけを伝える。
const recordStoreLabels={delegation_sessions:'委任の記録',work_sessions:'作業の記録'};
function renderRecordNote(stores){
  const lines=[];
  for(const [name,store] of Object.entries(stores&&typeof stores==='object'?stores:{})){
    if(!store||typeof store!=='object')continue;
    const label=recordStoreLabels[name]||name,moved=Array.isArray(store.corrupt_quarantined)?store.corrupt_quarantined:[];
    if(store.start_error)lines.push(label+'（runtime/'+store.file+'）を起動時に読めませんでした。このファイルを使っているプログラムを閉じてください。次に読めたときに、自動で続きを処理します。');
    if(moved.length)lines.push(label+'が壊れていたため、'+moved.length+'件を退避しました: '+moved.map(x=>'runtime/'+x).join('、')+'。新しい記録は使えます。必要な内容だけ手で戻し、確認が済んだファイルを消すと、この表示は消えます。');
  }
  $('recordNote').hidden=!lines.length;text('recordNote',lines.join('\n'));
}
// 独立ガードの写し（A-02）。設定を変えられる相手にだけ届く。ほかの人と更新前の
// 本体では拒否か404になるので、何も出さない。
let guardState=null,guardAsked=false;
function renderGuardNote(r,error){
  guardState=r;const s=r&&r.state;
  const lines={different:'Studio が起動できなくなったときに使う独立ガードの写しが、今の本体と違います。今の本体で、正式反映と「反映を元に戻す」が正しく動いていれば、写しを更新してください。',missing:'独立ガードの写しがありません。無いと、Studio が起動できなくなったときに、反映を元に戻せません。',unreadable:'独立ガードの写しを読めませんでした。localai-supervisor フォルダのファイルを使っているプログラムを閉じて、ページを読み込み直してください。'};
  $('guardNote').hidden=!lines[s];text('guardText',(lines[s]||'')+(error||''));
  $('guardCopy').hidden=!['different','missing'].includes(s);text('guardCopy',s==='missing'?'写しを作る':'写しを更新');
}
async function loadGuard(){try{renderGuardNote(await api(apiBase+'/release-guard'))}catch(e){$('guardNote').hidden=true}}
$('guardCopy').onclick=async()=>{const before=guardState,name=$('guardCopy').textContent;if(!before)return;$('guardCopy').disabled=true;try{renderGuardNote(await post(apiBase+'/release-guard/copy',{confirm:true,digest:before.digest}))}catch(e){renderGuardNote(before,' 「'+name+'」に失敗しました: '+e.message)}finally{$('guardCopy').disabled=false}};
async function loadHealth(){let h=await api(apiBase+'/health');if(!h||typeof h!=='object'||typeof h.version!=='string'||!Number.isFinite(h.active_jobs)||!Number.isFinite(h.active_workflows)||!(h.gpu_locked===null||typeof h.gpu_locked==='boolean')||typeof h.log_model_text!=='boolean'||typeof h.patch_enabled!=='boolean'||typeof h.development_enabled!=='boolean')throw Error('稼働状況の応答を読み取れませんでした');text('healthText','接続済み / '+h.version);renderRecordNote(h.record_stores);if(!guardAsked){guardAsked=true;loadGuard()}if(h.version)text('appVersion','v'+h.version);metrics('serverInfo',[['実行・待機ジョブ',value(h.active_jobs)],['実行中の開発計画',value(h.active_workflows)],['GPU排他',h.gpu_locked===null?'不明':h.gpu_locked?'使用中':'空き'],['本文ログ',h.log_model_text?'ON':'OFF'],['直接パッチ',h.patch_enabled?'許可':'無効']]);text('serverNote',h.development_enabled?'開発機能ON。認証された端末から候補を操作できる。':'開発機能OFF。config.json の development.enabled を true にして再起動。');text('captureNote',h.log_model_text?'本文ログON。ローカルモデルの出力を抜粋・マスクして表示。機密情報の検出は完全ではない。':'本文ログOFF。config.json の development.log_model_text を true にして再起動すると入力・思考（thinking）・回答が記録される。')}
// ジョブ状態遷移の通知。初回取得と表示集合の変化（検索・フィルタ・ページ移動）では
// 既存ジョブを新規遷移と誤認しないよう、前回表示にあったジョブの遷移だけを通知する。
// ブラウザ通知の許可は勝手に要求せず、画面内バナー（aria-live）とタブタイトルで知らせる。
const notifyLabels={recovery_required:'正式反映が途中で止まりました（要復旧）',awaiting_review:'承認待ちになりました',integrated:'完了し統合済みになりました',failed:'失敗しました',cancelled:'中止されました',interrupted:'中断しました',completed:'完了しました'};
function updateNotifyTitle(){document.title=(unreadJobs.size?'('+unreadJobs.size+') ':'')+'Local AI Studio | 開発管理'}
function renderJobNotify(){$('jobNotify').hidden=!notifyMessages.length;text('jobNotifyText',notifyMessages.join('\n'));updateNotifyTitle()}
function detectJobTransitions(rows){
  const current=new Map(rows.map(r=>[r.id,r.category||r.status]));
  if(prevJobStates){
    for(const r of rows){
      const before=prevJobStates.get(r.id),after=current.get(r.id);
      if(before&&before!==after&&notifyLabels[after]){
        if(r.id!==selected)unreadJobs.add(r.id);
        notifyMessages.push(notifyLabels[after]+': '+((r.goal||r.id).slice(0,80)));
      }
    }
    notifyMessages=notifyMessages.slice(-5);
    if(notifyMessages.length)renderJobNotify();
  }
  prevJobStates=current;
}
$('jobNotifyClose').onclick=()=>{notifyMessages=[];unreadJobs.clear();renderJobNotify();$('refresh').focus();loadJobs().catch(showJobsLoadError)};
