// チャットの上の帯（設計ID N、画面の配置.md「チャットの上の帯と入力欄の下」）。
// 「⋯」の中の操作は、いま開いているチャットに効く。対象が分かるよう、題名を同じ帯に出す。
(function(){
    const menu=$('chatMenu'),opener=menu.querySelector('summary');
    const close=()=>{menu.open=false};
    // 開いた画面を閉じたとき、フォーカスは「⋯」へ戻す。押したボタンは隠れているため。
    menu.addEventListener('click',e=>{
        if(!e.target.closest('.chatMenuItems button'))return;
        close();modalReturnFocus=opener;
    });
    document.addEventListener('pointerdown',e=>{if(!menu.contains(e.target))close()});
    menu.addEventListener('focusout',e=>{if(e.relatedTarget&&!menu.contains(e.relatedTarget))close()});
    menu.addEventListener('keydown',e=>{
        if(e.key!=='Escape'||!menu.open)return;
        e.preventDefault();e.stopPropagation();close();opener.focus();
    });
})();
let titledChat=null;
function syncChatTitle(){
    const title=$('chatTitle'),found=current?allChats.find(x=>x.id===current):null;
    // 検索で絞り込むと、開いているチャットが一覧から外れる。その間は前の題名を残す。
    if(found)title.textContent=found.title;
    else if(!current||titledChat!==current)title.textContent='';
    title.title=title.textContent;titledChat=current;
}
function syncChatHeader(reason){
    syncChatTitle();
    $('chatMenuNote').textContent=!current?'チャットを開くと使えます':reason||'';
}
