// Markdown 描画結果の表示、コードブロックのコピー／保存、ダウンロード。
// 読み込み順は index.html の <script> 並びで固定（core→history→run→ui→render→handlers）。
// 全ファイルでトップレベルの宣言（const/let/関数）を共有するため、defer/async は付けない。
const CODE_EXT={python:'py',py:'py',javascript:'js',js:'js',typescript:'ts',ts:'ts',tsx:'tsx',jsx:'jsx',c:'c',h:'h','c++':'cpp',cpp:'cpp',hpp:'hpp',csharp:'cs',cs:'cs','c#':'cs',java:'java',kotlin:'kt',go:'go',rust:'rs',html:'html',css:'css',json:'json',yaml:'yaml',yml:'yaml',toml:'toml',ini:'ini',xml:'xml',sql:'sql',bash:'sh',sh:'sh',shell:'sh',zsh:'sh',powershell:'ps1',ps1:'ps1',pwsh:'ps1',bat:'bat',batch:'bat',cmd:'bat',markdown:'md',md:'md',verilog:'v',systemverilog:'sv',vhdl:'vhd',arduino:'ino',cmake:'cmake',dockerfile:'Dockerfile',makefile:'Makefile',text:'txt',plaintext:'txt'};
// コードブロック保存時のファイル名推定（言語→拡張子、直前の記述に同拡張子の名前があればそれを使う）。
function codeFileName(pre){
    const lang=((pre.querySelector('code')?.className||'').match(/language-(\S+)/)||[])[1]?.toLowerCase()||'';
    const ext=CODE_EXT[lang]||'txt';
    if(ext==='Dockerfile'||ext==='Makefile')return ext;
    // Reuse a file name mentioned just before the block ("main.py:") when it has the same extension.
    const host=pre.previousElementSibling?.classList.contains('codeTools')?pre.previousElementSibling:pre;
    const prev=host.previousElementSibling?.textContent||'';
    const named=[...prev.matchAll(/[\w.-]+\.([A-Za-z0-9]{1,8})\b/g)].reverse().find(m=>m[1].toLowerCase()===ext);
    return named?named[0]:'code.'+ext;
}
// ダウンロードは Blob 経由。認証が要る取得は fetch してから保存する（リンク直行ではヘッダを付けられないため）。
function saveBlob(blob,name){const u=URL.createObjectURL(blob),a=document.createElement('a');a.href=u;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),1000)}
// 空の成功応答をそのまま保存すると、空ファイルを「ダウンロード
// しました」と誤表示する。保存前に中身があるか確かめる（タスクCB）。
async function downloadFrom(path,name){const r=await directFetch(appPath(path),{headers:bearer()});if(!r.ok)throw await responseError(r);const blob=await r.blob();if(!blob.size)throw Error('ダウンロードする内容が空でした。接続を確認してもう一度押してください。');saveBlob(blob,name)}
// innerHTML を使うのはサーバ側で無害化済みの HTML のみ。コードブロックへコピー／保存ボタンを付ける。
function applyHtml(el,html){
    el.innerHTML=html;
    el.classList.add('rendered');
    // 横スクロールする表はフォーカスできる要素が無いとキーボードで
    // 送れないため、領域自体をタブ到達可能にする（タスクCH）。
    for(const table of el.querySelectorAll('table')){table.tabIndex=0;table.setAttribute('aria-label','表（横スクロール可能）')}
    for(const pre of el.querySelectorAll('pre')){
        const code=pre.textContent,tools=document.createElement('div'),b=document.createElement('button'),d=document.createElement('button'),label=document.createElement('span');
        tools.className='codeTools';
        // 言語名を左端に表示し、何のコードか一目で分かるようにする。
        label.className='codeLang';label.textContent=((pre.querySelector('code')?.className||'').match(/language-(\S+)/)||[])[1]||'コード';
        const codeDesc=label.textContent+'のコード（'+code.split('\n').length+'行）';
        pre.tabIndex=0;pre.setAttribute('aria-label',codeDesc+'（スクロール可能）');
        b.type='button';b.className='copyCode';b.textContent='コードをコピー';b.ariaLabel=codeDesc+'をコピー';b.title=b.ariaLabel;
        let copyTimer=null;
        // 連打でコピーを重ねず、前回の「コピー済み」復帰タイマーが
        // 次のコピー表示を早々に消さないようにする（タスクAH）。
        b.onclick=async()=>{if(b.disabled)return;b.disabled=true;clearTimeout(copyTimer);try{await navigator.clipboard.writeText(code);b.textContent='コピー済み';b.ariaLabel=codeDesc+'をコピー済み';b.title=b.ariaLabel;copyTimer=setTimeout(()=>{b.textContent='コードをコピー';b.ariaLabel=codeDesc+'をコピー';b.title=b.ariaLabel},2000)}catch(e){alert('コピーできませんでした: '+((e&&e.message)||e)+'。コードを選択して手動でコピーしてください。')}finally{b.disabled=false}};
        d.type='button';d.textContent='ダウンロード';d.ariaLabel=codeDesc+'をダウンロード';d.title=d.ariaLabel;
        let saveTimer=null;
        // 保存名の不正文字と保存自体の失敗を無言・例外のままにせず、
        // 成功も「保存済み」で示す（コピー側とそろえる、タスクBC）。
        d.onclick=()=>{const name=prompt('ファイル名',codeFileName(pre));if(name===null)return;const fileName=name.trim();if(!fileName){alert('ファイル名を入力してください（空白のみは使えません）。コードは保存されていません。');return}if(/[\\/:*?"<>|]/.test(fileName)){alert('ファイル名に使えない文字（\\ / : * ? " < > |）が含まれています: '+fileName+'。コードは保存されていません。');return}clearTimeout(saveTimer);try{saveBlob(new Blob([code],{type:'text/plain;charset=utf-8'}),fileName);d.textContent='保存済み';d.ariaLabel=codeDesc+'を保存済み（'+fileName+'）';d.title=d.ariaLabel;saveTimer=setTimeout(()=>{d.textContent='ダウンロード';d.ariaLabel=codeDesc+'をダウンロード';d.title=d.ariaLabel},2000)}catch(e){alert('コードを保存できませんでした: '+((e&&e.message)||e)+'。ファイル名を変えてもう一度押してください。コードは保存されていません。')}};
        tools.append(label,b,d);pre.before(tools);
    }
}
// Markdown 描画はサーバへ依頼する。失敗時はプレーンテキスト表示に落とし、回答自体は失わない。
async function render(el,raw){
    try{
        const result=await api('/api/render',{method:'POST',body:JSON.stringify({text:raw})});
        // html が無い応答をそのまま入れると回答が "undefined" に
        // 置き換わる。検証してプレーンテキスト表示へ落とす（タスクBW）。
        if(!result||typeof result.html!=='string')throw Error('描画の応答を読み取れませんでした');
        applyHtml(el,result.html);
        await typesetMath(el);
    }catch{el.textContent=raw}
    bottom();
}
