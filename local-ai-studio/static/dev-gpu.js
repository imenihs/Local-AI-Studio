// Local AI Studio 開発管理画面: GPU と IDE 接続の診断。
// 遅いときに管理者が原因を見る場所。前はチャットのメニューにも同じ入口があり、
// 使う人には用の無いボタンだった（画面の配置.md）。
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
    for(const m of Array.isArray(x&&x.reduced_models)?x.reduced_models:[])lines.push('速さ: '+m.model+' は、画面表示・他のアプリの使用分（'+m.others_mib+' MiB）をよけて動かしています。GPUを使うアプリを閉じ、5分おいてから使うと速くなります');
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
// 要点を先に出し、元の値は開いたときだけ見せる。
function showGpu(summary,raw){
    text('diagnostic',summary);
    text('diagnosticRawText',pretty(raw));
    $('diagnosticRaw').hidden=false;
}
// 診断応答が壊れていると "null" 等を結果として表示してしまう。
// 表示前に検証し、取得失敗として再試行案内へ回す（タスクBX）。
let diagnosticTicket=0;
const diagnosticButtons=['vram','policy','vramHistory','ide'];
for(const [id,path,label] of [['vram','/api/v1/vram','GPU実測'],['policy','/api/v1/vram/policy','コンテキスト評価'],['vramHistory','/api/v1/vram/history','測定履歴'],['ide',apiBase+'/ide-diagnostics','IDE履歴']]){$(id).onclick=async()=>{const ticket=++diagnosticTicket;$('diagnosticRaw').hidden=true;for(const b of diagnosticButtons)$(b).disabled=true;for(const b of diagnosticButtons)$(b).title=label+'を取得中です';$('diagnostic').setAttribute('aria-busy','true');text('diagnostic',label+'を取得中…');try{const result=await api(path);if(ticket!==diagnosticTicket)return;if(!result||typeof result!=='object')throw Error(label+'の応答を読み取れませんでした');if(id==='vram')showGpu(vramSummaryText(result),result);else text('diagnostic',pretty(result))}catch(e){if(ticket===diagnosticTicket)text('diagnostic',label+'を取得できませんでした: '+e.message+'。接続と権限を確認して、もう一度「'+label+'」を押してください。')}finally{for(const b of diagnosticButtons)$(b).disabled=false;for(const [b,,l] of [['vram',,'GPU実測'],['policy',,'コンテキスト評価'],['vramHistory',,'測定履歴'],['ide',,'IDE履歴']])$(b).title=l+'を取得';$('diagnostic').removeAttribute('aria-busy')}}}
// モデルを読み込んで短く生成し、読み込みの時間と速さを測る。測る間は、ほかの推論が待つ。
$('gpuProbe').onclick=async()=>{
    const model=$('gpuModel').value,ctx=Number($('gpuContext').value),ticket=++diagnosticTicket;
    const controls=[...diagnosticButtons,'gpuProbe','gpuModel','gpuContext'];
    for(const b of controls)$(b).disabled=true;
    $('diagnosticRaw').hidden=true;$('diagnostic').setAttribute('aria-busy','true');
    text('diagnostic','測定中…（'+model+' / コンテキスト '+ctx+'）');
    try{
        const result=await api('/api/v1/vram/benchmark',{method:'POST',body:JSON.stringify({model,num_ctx:ctx})});
        if(ticket!==diagnosticTicket)return;
        if(!result||typeof result!=='object'||typeof result.model!=='string'||typeof result.status!=='string'||!Number.isFinite(result.num_ctx)||(result.load_seconds!=null&&!Number.isFinite(result.load_seconds)))throw Error('測定の応答を読み取れませんでした。測定だけ完了している可能性があるため、「測定履歴」で確認してください');
        showGpu(benchmarkSummaryText(result),result);
    }catch(e){
        if(ticket===diagnosticTicket)text('diagnostic','測定できませんでした: '+model+' / コンテキスト '+ctx+' / '+e.message);
    }finally{
        for(const b of controls)$(b).disabled=false;
        $('diagnostic').removeAttribute('aria-busy');
    }
};
