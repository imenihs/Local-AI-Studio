// チャットの作業計画（自律作業設計 §2.1・§107）。モデルが update_work_plan で書いた
// 最新の版を、入力欄の上に出す。中身はモデルの申告なので、見出しにそう書く。
const planStates={todo:['○','これから'],doing:['▶','作業中'],done:['✓','済み'],dropped:['－','やめた']};
let planRequest=0;
function showPlan(plan){
    const box=$('workPlan'),steps=Array.isArray(plan?.steps)?plan.steps.filter(s=>s&&typeof s.title==='string'):[];
    planRequest++;
    box.hidden=!steps.length;
    if(!steps.length){box.replaceChildren();return}
    const make=(tag,text,name)=>{const e=document.createElement(tag);if(text!=null)e.textContent=text;if(name)e.className=name;return e};
    const kept=box.querySelector('details'),panel=make('details'),head=make('summary'),list=make('ol');
    const done=steps.filter(s=>s.state==='done').length,left=steps.filter(s=>s.state==='todo'||s.state==='doing').length;
    head.textContent='AIの作業計画: '+(left?'残り'+left+'件':'残りなし')+'（済み'+done+'件・AIの申告）';
    for(const s of steps){
        const [mark,label]=planStates[s.state]||['?','不明'],row=make('li',null,'plan-'+(planStates[s.state]?s.state:'todo'));
        const sign=make('span',mark+' ');sign.setAttribute('aria-hidden','true');
        row.append(sign,make('span',s.title),make('span','（'+label+'）','planState'));
        if(s.result)row.append(make('div',s.result,'planResult'));
        list.append(row);
    }
    // 開閉は本人が選んだまま。初めて出すときは、残りがあれば開く。
    panel.open=kept?kept.open:!!left;
    const clear=make('button','計画を消す');clear.type='button';clear.onclick=()=>clearPlan(clear);
    panel.append(head);
    if(plan.reason)panel.append(make('p','変えた理由: '+plan.reason,'planResult'));
    panel.append(list,clear);
    box.replaceChildren(panel);
}
// チャットを開いたときに読む。計画が読めなくても、会話は使える。
async function loadPlan(id){
    showPlan(null);
    const ticket=planRequest;
    try{
        const found=await api('/api/chats/'+id+'/plan');
        if(ticket===planRequest&&current===id)showPlan(found?.plan);
    }catch{}
}
async function clearPlan(button){
    const id=current;
    if(!confirm('AIの作業計画を消しますか？AIは、この計画を次の回答で使わなくなります。'))return;
    button.disabled=true;
    try{await api('/api/chats/'+id+'/plan',{method:'DELETE'});if(current===id){showPlan(null);$('input').focus()}}
    catch(e){button.disabled=false;alert('計画を消せませんでした: '+e.message)}
}
