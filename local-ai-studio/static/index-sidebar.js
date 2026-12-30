// 左の一覧の幅を、境目のドラッグか矢印キーで変える（設計ID N）。
// 幅はこの端末のブラウザに保存する。画面の広さは端末ごとに違うため、
// サーバーの設定にはしない。
(function(){
    const handle=$('sidebarResize'),side=$('sidebar'),slot='localai_sidebar_width';
    const DEFAULT=245,MIN=200,STEP=20;
    // 広げすぎて本文が読めなくならないよう、画面の半分までにする。
    const limit=()=>Math.max(MIN,Math.floor(innerWidth/2));
    let wanted=DEFAULT;
    function show(){
        const width=Math.min(limit(),Math.max(MIN,wanted));
        document.documentElement.style.setProperty('--sidebarWidth',width+'px');
        handle.setAttribute('aria-valuemin',String(MIN));
        handle.setAttribute('aria-valuemax',String(limit()));
        handle.setAttribute('aria-valuenow',String(width));
        return width;
    }
    function save(){try{localStorage.setItem(slot,String(wanted))}catch{}}
    function change(width){wanted=Math.min(limit(),Math.max(MIN,Math.round(width)));show()}
    try{const kept=Number(localStorage.getItem(slot));if(Number.isFinite(kept)&&kept>=MIN)wanted=kept}catch{}
    show();
    // ウインドウを狭めた間だけ縮める。選んだ幅は変えず、広げれば戻る。
    addEventListener('resize',show);
    let grip=null;
    handle.addEventListener('pointerdown',e=>{
        if(e.button!==0)return;
        grip=e.clientX-side.getBoundingClientRect().right;
        handle.setPointerCapture(e.pointerId);document.body.classList.add('resizingSidebar');
        e.preventDefault();handle.focus({preventScroll:true});
    });
    handle.addEventListener('pointermove',e=>{
        if(grip!==null)change(e.clientX-grip-side.getBoundingClientRect().left);
    });
    // 途中で取り消された場合も、つかんだままの状態を残さない。
    handle.addEventListener('lostpointercapture',()=>{
        if(grip===null)return;
        grip=null;document.body.classList.remove('resizingSidebar');save();
    });
    handle.addEventListener('dblclick',()=>{change(DEFAULT);save()});
    handle.addEventListener('keydown',e=>{
        const now=show(),to={ArrowLeft:now-STEP,ArrowRight:now+STEP,Home:MIN,End:limit()}[e.key];
        if(to===undefined||e.ctrlKey||e.metaKey||e.altKey)return;
        e.preventDefault();change(to);save();
    });
})();
