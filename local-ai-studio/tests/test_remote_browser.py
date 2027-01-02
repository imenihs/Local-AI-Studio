"""隔離ブラウザで /remote の画面操作を検証する。実設定、鍵、実ネットワークは使わない。

家族限定解禁の画面導線（資源割当パネル表示、実行前確認、
割当なし不可表示）も固定API fixtureで検証する。これは実ログインを
伴う認証後本番画面通し確認の代替にはならない。
"""
import functools
import http.server
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1] / "static"

# 実ブラウザで既存UIのスクリプトを実行する。APIのみ固定fixtureに差し替える。
MOCK = r"""
window.errors = [];
window.addEventListener('error', e => errors.push(e.message));
window.addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
const fixtureRole = new URL(location.href).searchParams.get('role');
let fixtureRemote = {
 allow_ssh:true, ssh_targets:{alpha:{host:'192.168.1.1',user:'tester',port:22,
 key_file:'C:/test/key',project_root:'/test',allowed:true,test_profiles:{default:{commands:[['php','-l','index.php'],['python','-m','unittest','-k','a b']]}},known_hosts_path:'C:/test/hosts',worktree_retention_days:9},
 beta:{host:'192.168.1.2',user:'tester',port:22,key_file:'C:/test/key',project_root:'/test',allowed:true,test_profiles:{}}},
 agent:{enabled:true,lease_seconds:120}, allow_github_source:true,
 github_sources:{repo:{repository_root:'C:/test/repo',worktree_root:'C:/test/work',branch:'feat/test',
 base_branch:'main',remote:'origin',enabled:true,allow_check_execution:true,allow_github_write:false,test_profiles:{},git_timeout_seconds:45}},
 audit_retention_days:14,worktree_retention_days:7
};
const fixtureAgents = [{agent_id:'a1',name:'Online PC',online:true,last_seen_at:1700000000},
 {agent_id:'a2',name:'Offline PC',online:false,last_seen_at:1600000000}];
let fixtureOwner='u-family-a', transferCheck={}, transferAnswer='ok';
let fixtureGrants = {
 users:[
  {user_id:'u-family-a',username:'family-a',role:'operator',disabled:false,workspaces:['self'],revision:3},
  {user_id:'u-family-b',username:'family-b',role:'operator',disabled:false,workspaces:[],revision:1}],
 available:['self','project'],
 diagnostics:[{workspace:'self',state:'active'}],
 execution_available:true};
let isolatedCheck=null;
const fixturePermissions=[
 {key:'git_tools',scope:'global',label:'Gitの状態・履歴・差分を見る',configured:false,effective:false,reason:null},
 {key:'allow_git_push',scope:'global',label:'リモートへ送る（push）',configured:true,effective:false,reason:'<b>先に</b>許可が要ります'},
 {key:'allowed',scope:'ssh_target:beta',label:'接続の許可',configured:true,effective:false,reason:'SSH接続が無効です'},
 {key:'allow_mcp_restart',scope:'global',label:'再起動する',configured:true,effective:true,reason:null}];
const fixtureCopies={retention_days:14,error:null,running:false,next_run_at:'2026-01-02T00:00:00+09:00',
 last_run:{at:'2026-01-01T00:00:00+09:00',days:14,candidates:230,files:9,bytes:1900000000,left:2,failed:0}};
const isolatedState=()=>({state:!isolatedCheck?'unchecked':isolatedCheck.ok?'ready':'unavailable',
 reason:isolatedCheck&&isolatedCheck.reason,last_check:isolatedCheck});
let fixtureBackup={configured:true,destination:'D:/bk',retention_days:14,keep_min:3,max_total_gb:30,schedule_interval_hours:24,
 schedule_enabled:true,next_run_at:null,running:false,last_run:null,incomplete:2,
 backups:[{name:'b1',created_at:'2026-01-01T00:00:00',expires_at:'2026-01-15T00:00:00',protected_by_keep_min:true,files:1,size_bytes:2500000000,error:null}]};
let calls=[], approvals=true, confirmMessages=[], jobs=[{job_id:'p1',agent_id:'a1',operation:'probe',status:'done',result:{ok:true}}];
window.confirm = message => {confirmMessages.push(String(message)); return approvals;};
window.fetch = async (url, opts={}) => {
 const path=new URL(url,location.href).pathname, method=opts.method||'GET';
 const payload=opts.body?JSON.parse(opts.body):null;
 calls.push({path,method,payload});
 const respond=(data,status=200)=>({ok:status<400,status,statusText:String(status),json:async()=>structuredClone(data)});
 if(path.endsWith('/remote/status')) return respond({
 ssh_enabled:fixtureRemote.allow_ssh,ssh_targets:Object.keys(fixtureRemote.ssh_targets),
 agent_enabled:fixtureRemote.agent.enabled,agents:fixtureAgents,github_enabled:fixtureRemote.allow_github_source,
 github_sources:Object.keys(fixtureRemote.github_sources),host_test_execution_enabled:true,
 isolated_exec:isolatedState(),candidate_copies:fixtureCopies,permissions:fixturePermissions,descriptor_version:1,targets:[{resource_id:'workspace:self',adapter_id:'local_workspace',
 enabled:true,online:true,capabilities:[{operation_id:'source.read',available:true,unavailable_reason:null},
 {operation_id:'exec.inspect',available:false,offered:true,unavailable_reason:'許可していません'},
 {operation_id:'exec.operational',available:false,offered:false,unavailable_reason:'提供していません'},
 {operation_id:'git.fetch',available:false,checked_on_use:true,unavailable_reason:'未確認'}],
 environments:[{mode:'inspect',available:true},{mode:'operational',available:false,unavailable_reason:'目的別の操作・承認・復旧契約で扱う'}]}]});
 if(path.endsWith('/remote/settings')){
   if(fixtureRole==='reader')return respond({detail:'Forbidden'},403);
   if(method==='PUT'){
     if(!payload.confirm)throw Error('missing confirm');
     fixtureRemote=structuredClone(payload.remote);
     return respond({remote:fixtureRemote,saved_to:'fixture'});
   }
   return respond({remote:fixtureRemote,agents:fixtureAgents});
 }
 if(path.endsWith('/remote/isolated-exec/check')&&method==='POST'){
   if(fixtureRole==='reader')return respond({detail:'Forbidden'},403);
   return respond(isolatedState());
 }
 if(path.endsWith('/admin/backup/status'))return respond(fixtureBackup);
 if(path.endsWith('/admin/backup/settings')&&method==='PUT'){
   if(payload.confirm!==true)throw Error('missing confirm');
   fixtureBackup={...fixtureBackup,...payload.settings};return respond(fixtureBackup);
 }
 if(path.endsWith('/remote/ssh/operation'))return respond({status:'succeeded'});
 if(path.endsWith('/remote/agent/jobs'))return respond({jobs});
 if(path.endsWith('/remote/github/verify'))return respond({verification:{passed:true,status:'pass'}});
 if(path.endsWith('/api/v1/admin/resource-grants')){
   if(fixtureRole==='reader')return respond({detail:'Forbidden'},403);
   return respond(fixtureGrants);
 }
 if(path.endsWith('/api/v1/admin/resource-grants/confirmations')){
   if(!payload.user_id||!payload.workspace)throw Error('missing confirmation target');
   return respond({confirmation_id:'fixture-confirmation'});
 }
 if(path.endsWith('/confirmations/fixture-confirmation/confirm')){
   if(payload.confirm!==true)throw Error('missing confirm');
   return respond({confirmed:true});
 }
 if(path.endsWith('/resource-grants/owners')){
   if(fixtureRole==='reader')return respond({detail:'Forbidden'},403);
   return respond({owners:[{workspace:'<b>proj</b>',granted:true,owners:[{user_id:fixtureOwner,username:fixtureOwner.slice(2)}]}]});
 }
 if(path.endsWith('/transfers/check'))return respond({workspace:payload.workspace,from:['family-a'],to:'family-b',covers:['other'],blockers:[],unversioned:false,counts:{jobs:3,candidates:2},digest:'d1',...transferCheck});
 if(path.endsWith('/resource-grants/transfers')){
   if(transferAnswer!=='ok')return respond({error:transferAnswer,code:'TRANSFER_BLOCKED'},409);
   fixtureOwner=payload.user_id;return respond({workspace:payload.workspace,to:'family-b',from:['family-a']});
 }
 if(path.includes('/api/v1/admin/resource-grants/')&&method==='PUT'){
   if(payload.confirm!==true)throw Error('missing confirm');
   const user=fixtureGrants.users.find(u=>path.endsWith('/'+u.user_id));
   if(!user)throw Error('unknown grant user');
   if(payload.expected_revision!==user.revision)throw Error('revision mismatch');
   user.workspaces=[...payload.local_workspace_ids]; user.revision+=1;
   return respond({revision:user.revision,execution_available:true});
 }
 throw Error('unexpected API: '+path);
};
"""
CHECK = r"""
(async()=>{
 const el=id=>document.getElementById(id);
 const assert=(condition,msg)=>{if(!condition)throw Error(msg)};
 const tick=()=>new Promise(r=>setTimeout(r,40));
 const nav=async id=>{location.hash=id;await tick();
   assert([...document.querySelectorAll('.remote-panel')].filter(x=>!x.hidden).map(x=>x.id).join()===id,'panel '+id);
   assert(document.querySelector('[data-panel="'+id+'"]').getAttribute('aria-current')==='page','current nav '+id);
 };
 const input=(id,v)=>{el(id).value=v;el(id).dispatchEvent(new Event('input',{bubbles:true}));};
 const badge=step=>document.querySelector('[data-step="'+step+'"] .badge').textContent;
 try {
  await tick(); await tick();
  for(const id of ['status','flow-ssh','flow-agent','flow-github','settings','resource-grants']) await nav(id);
  await nav('status');
  await tick(); await tick(); await tick();
  assert(el('target-capabilities').textContent.includes('self（このPC）'),'capability target shown: '+el('target-capabilities').textContent.slice(0,200)+' / cards: '+el('status-cards').textContent.slice(0,200)+' / errors: '+errors.join(';'));
  assert(el('target-capabilities').textContent.includes('隔離した調査コマンド: 許可していません'),'what is missing and why');
  assert(el('target-capabilities').querySelectorAll('td')[1].textContent.includes('取得して検証（使うときに隔離を確かめます）')&&!el('target-capabilities').textContent.includes('未確認'),'checked on use is not unusable');
  assert(!el('target-capabilities').textContent.includes('exec.'),'no internal names, nothing that does not exist');
  // 許可したのに使えないものだけを、変える場所のリンク付きで出す（§51）。
  const problems=[...el('permission-problem-list').querySelectorAll('tr')].slice(1);
  assert(!el('permission-problems').hidden&&problems.length===2,'only what is allowed but not usable');
  assert(problems[0].textContent.includes('<b>先に</b>許可が要ります')&&problems[0].querySelector('a').hash==='#permissions','place to change');
  assert(problems[1].textContent.includes('beta: 接続の許可')&&problems[1].querySelector('a').hash==='#flow-ssh','place of a target');
  await nav('flow-ssh');
  if(fixtureRole==='reader'){
   assert(el('ssh-editor').hidden,'reader editor hidden');
   assert(!document.querySelector('[data-ssh-edit]'),'reader no edit');
   assert(el('ssh-target').options.length===2,'reader operational list');
  } else {
   assert(!el('ssh-editor').hidden,'editor permission');
   document.querySelector('[data-ssh-edit="alpha"]').click();
   assert(el('ssh-editor').open && el('set-ssh-name').readOnly,'editor opened');
   assert(!el('set-ssh-profiles'),'no JSON textarea for profiles');
   assert(document.querySelector('#set-ssh-profile-rows [data-profile-name]').value==='default','profile name field');
   assert(document.querySelector('#set-ssh-profile-rows [data-profile-commands]').value.includes('php -l index.php'),'profile command field');
   assert(document.querySelector('#set-ssh-profile-rows [data-profile-commands]').value.includes('"a b"'),'quoted arg preserved');
   input('set-ssh-host','192.168.1.9');
   input('set-ssh-key','C:\\Users\\tester\\.ssh\\id_rsa');
   assert(!el('dirty-banner').hidden && el('settings-save').disabled,'unapplied state');
   await nav('flow-agent'); await nav('flow-ssh');
   assert(el('set-ssh-host').value==='192.168.1.9','draft survives nav');
   approvals=false;el('set-ssh-add').click();await tick();
   assert(!el('dirty-banner').hidden,'cancelled confirm preserves dirty');
   assert(!el('dirty-changes').textContent.includes('LANの外'),'untouched permission is not a change '+el('dirty-changes').textContent);
   assert(!calls.some(c=>c.method==='PUT'),'cancelled no PUT');
   approvals=true;el('settings-save').click();await tick();
   assert(fixtureRemote.ssh_targets.alpha.host==='192.168.1.9','saved');
   assert(fixtureRemote.ssh_targets.alpha.key_file==='C:/Users/tester/.ssh/id_rsa','key backslashes normalized, .ssh kept');
   assert(JSON.stringify(fixtureRemote.ssh_targets.alpha.test_profiles)===JSON.stringify({default:{commands:[['php','-l','index.php'],['python','-m','unittest','-k','a b']]}}),'profiles roundtrip');
   assert(fixtureRemote.ssh_targets.alpha.known_hosts_path==='C:/test/hosts','preserved hidden settings');
   assert(el('dirty-banner').hidden,'saved clears dirty');
   await nav('flow-github');
   document.querySelector('[data-gh-edit="repo"]').click();
   input('set-gh-branch','feat/changed');
   el('set-gh-add').click();await tick();
   assert(fixtureRemote.github_sources.repo.allow_check_execution===true,'check permission preserved');
   assert(fixtureRemote.github_sources.repo.git_timeout_seconds===45,'timeout preserved');
   await nav('flow-ssh');
   document.querySelector('[data-ssh-edit="alpha"]').click();
   input('set-ssh-host','not-saved'); el('settings-discard').click();await tick();
   assert(fixtureRemote.ssh_targets.alpha.host==='192.168.1.9','discard no write');
   assert(el('dirty-banner').hidden,'discard clears dirty');
   // LANの外への接続の許可は、接続先の欄で決める。
   await nav('flow-ssh');
   document.querySelector('[data-ssh-edit="alpha"]').click();
   assert(!el('set-ssh-public').checked,'public host default off');
   el('set-ssh-public').click();el('set-ssh-add').click();await tick();
   assert(el('dirty-changes').textContent.includes('LANの外への接続を変更 できることが増えます'),'public host change '+el('dirty-changes').textContent);
   el('settings-save').click();await tick();await tick();
   assert(fixtureRemote.ssh_targets.alpha.allow_public_host===true,'public host saved');
   // 共通設定: 元の値へ戻せば、未保存ではなくなる。短くするときは注意を出す。
   await nav('settings');
   const iso=()=>el('isolated-state').textContent;
   input('set-audit-retention','7');await tick();
   assert(!el('dirty-banner').hidden,'retention is unsaved');
   input('set-audit-retention','14');await tick();
   assert(el('dirty-banner').hidden,'reverting clears unsaved state');
   input('set-audit-retention','7');await tick();
   assert(el('dirty-changes').children.length===1&&el('dirty-changes').textContent.includes('14日 → 7日')&&el('dirty-changes').textContent.includes('消えます'),'shorter retention warns');
   input('set-audit-retention','14');
   // 候補の写しの片づけ: 前回の結果と、短くしたときの注意。
   const copies=el('copies-state').textContent;
   assert(copies.includes('230件・1.90 GB')&&copies.includes('ファイル2個')&&copies.includes('次回'),'copy cleanup state '+copies);
   input('set-copy-retention','7');await tick();
   assert(el('dirty-changes').textContent.includes('判断の済んだ候補の写しの保持: 14日 → 7日'),'copy retention change '+el('dirty-changes').textContent);
   confirmMessages.length=0;el('settings-save').click();await tick();await tick();
   assert(confirmMessages.length===0,'save asks nothing again');
   assert(el('settings-result').textContent.includes('候補の写しの保持: 14日 → 7日')&&!el('settings-result').textContent.includes('次にやること'),'result names the change '+el('settings-result').textContent);
   assert(fixtureRemote.candidate_copy_retention_days===7,'copy retention saved');
   isolatedCheck={ok:true,reason:null,checked_at:'2026-01-01T00:00:00+09:00'};
   el('isolated-check').click();await tick();
   assert(iso().includes('使えます')&&!el('isolated-check').disabled,'isolated ready '+iso());
   isolatedCheck={ok:false,reason:'<b>外部への通信</b>',checked_at:'2026-01-01T00:00:00+09:00'};
   el('isolated-check').click();await tick();
   // 登録の削除は、保存するまで戻せるので聞かない。変更点には消えると出す。
   await nav('flow-ssh');confirmMessages.length=0;
   document.querySelector('[data-ssh-del="beta"]').click();await tick();
   assert(el('dirty-changes').textContent.includes('SSH接続先「beta」: 削除'),'deletion listed');
   el('settings-discard').click();await tick();await tick();
   assert(confirmMessages.length===0&&document.querySelector('[data-ssh-del="beta"]'),'delete and undo without dialogs');
   // バックアップの設定: 使用量・残り・変更点・保存。
   await nav('backup');await tick();
   assert(el('backup-status').textContent.includes('2.5 GB（1件）/ 上限 30 GB')&&el('backup-status').textContent.includes('2件。途中で止まった'),'backup usage '+el('backup-status').textContent);
   input('backup-max-gb','10');await tick();
   assert(el('backup-changes').textContent.includes('30 GB → 10 GB')&&el('backup-changes').textContent.includes('消えます'),'smaller quota warns');
   assert(el('dirty-banner').hidden,'backup is not in the common banner');
   el('backup-save').click();await tick();await tick();
   assert(confirmMessages.length===0&&fixtureBackup.max_total_gb===10&&el('backup-dirty').hidden,'backup saved');
   assert(iso().includes('使えません')&&iso().includes('<b>外部への通信</b>'),'isolated reason as text '+iso());
  }
  // 家族限定解禁の画面導線: 資源割当パネル・実行前確認・割当なし不可表示。
  await nav('resource-grants');
  const grantBox=name=>document.querySelector('[data-grant-resource="'+name+'"]');
  const grantDiag=()=>el('grant-diagnostics').textContent;
  if(fixtureRole==='reader'){
   assert(!document.querySelector('[data-grant-resource]'),'reader no grant checkboxes');
   assert(el('grant-result').textContent.includes('Forbidden'),'reader grant error shown');
   assert(el('transfer-step').hidden,'reader sees no transfer');
  } else {
   assert(el('grant-user').options.length===2,'grant users listed');
   assert(el('grant-user').value==='u-family-a','grant first user');
   assert(grantBox('self').checked && !grantBox('project').checked,'assigned checkbox state');
   assert(grantDiag().includes('revision 3'),'grant revision shown');
   assert(grantDiag().includes('self:active'),'grant diagnostics shown');
   assert(grantDiag().includes('割当済み資源のみ可（実行前確認・資源上限あり）'),'assigned executable note');
   el('grant-user').value='u-family-b';
   el('grant-user').dispatchEvent(new Event('change'));await tick();
   assert(!grantBox('self').checked && !grantBox('project').checked,'unassigned checkbox state');
   assert(grantDiag().includes('不可（割当なし）'),'unassigned not executable note');
   // 実行前確認を取消したら割当は保存されない。
   grantBox('project').checked=true;
   approvals=false;confirmMessages.length=0;
   el('grant-save').click();await tick();
   assert(confirmMessages.length===1 && confirmMessages[0].includes('実行前確認') && confirmMessages[0].includes('資源上限'),'pre-execution confirm text');
   assert(!calls.some(c=>c.method==='PUT'&&c.path.includes('resource-grants')),'cancelled grant no PUT');
   assert(grantDiag().includes('不可（割当なし）'),'cancelled grant still unassigned');
   // 承認すると初回帰属確認→PUT(confirm=true)の順で保存される。
   approvals=true;confirmMessages.length=0;
   el('grant-save').click();await tick();await tick();
   assert(confirmMessages.some(m=>m.includes('内容帰属')),'attribution confirm shown');
   const grantCalls=calls.filter(c=>c.path.includes('resource-grants'));
   // 再読込GETが挟まるため、書込系だけの順序で帰属確認→PUTを固定する。
   const order=grantCalls.filter(c=>c.method!=='GET')
     .map(c=>c.method+' '+c.path.split('/').slice(-1)[0]);
   assert(JSON.stringify(order.slice(-3))===JSON.stringify(['POST confirmations','POST confirm','PUT u-family-b']),'grant save order '+order.join(','));
   const put=grantCalls.filter(c=>c.method==='PUT').slice(-1)[0];
   assert(put.payload.confirm===true && put.payload.expected_revision===1,'grant PUT confirm+revision');
   assert(JSON.stringify(put.payload.local_workspace_ids)===JSON.stringify(['project']),'grant PUT resources');
   assert(el('grant-result').textContent.includes('保存しました'),'grant saved message');
   assert(grantDiag().includes('割当済み資源のみ可'),'granted executable note');
   // 全解除すると割当なし不可表示に戻る。
   grantBox('project').checked=false;
   el('grant-save').click();await tick();await tick();
   assert(grantDiag().includes('不可（割当なし）'),'revoked back to unassigned note');
   // 持ち主を変える（M-04）。止まる理由と渡るものを見てから押す。
   const shown=id=>el(id).offsetParent!==null&&el(id).textContent;
   const sent=()=>calls.filter(c=>c.path.endsWith('/resource-grants/transfers'));
   assert(shown('transfer-step')&&el('transfer-workspace').textContent.includes('<b>proj</b>（今の持ち主: family-a）'),'who has it now');
   assert(!shown('transfer-plan'),'nothing to press before checking');
   el('transfer-user').value='u-family-b';el('transfer-user').dispatchEvent(new Event('change'));
   transferCheck={blockers:[{code:'UNCOMMITTED',message:'コミットしていない変更が2件あります'}]};
   el('transfer-check').click();await tick();await tick();
   assert(shown('transfer-blockers').includes('2件')&&el('transfer-run').disabled&&!shown('transfer-notes'),'blocked');
   transferCheck={unversioned:true};
   el('transfer-check').click();await tick();await tick();
   assert(shown('transfer-notes').includes('Git の履歴')&&shown('transfer-notes').includes('候補 2件')&&shown('transfer-notes').includes('other'),'what moves');
   assert(shown('transfer-accept-row')&&el('transfer-run').disabled,'must confirm without git');
   el('transfer-accept').click();assert(!el('transfer-run').disabled,'ready');
   el('transfer-workspace').dispatchEvent(new Event('change'));assert(!shown('transfer-plan'),'another choice needs another check');
   transferCheck={};el('transfer-check').click();await tick();await tick();
   assert(!shown('transfer-accept-row')&&!el('transfer-run').disabled,'with git no checkbox');
   transferAnswer='ジョブが動いています';el('transfer-run').click();await tick();await tick();
   assert(shown('transfer-result').includes('持ち主を変えられませんでした: ジョブが動いています')&&!shown('transfer-plan'),'refusal shown: '+el('transfer-result').textContent);
   transferAnswer='ok';el('transfer-check').click();await tick();await tick();
   el('transfer-run').click();el('transfer-run').click();await tick();await tick();await tick();
   assert(sent().length===2&&sent()[1].payload.confirm===true&&sent()[1].payload.digest==='d1'&&sent()[1].payload.user_id==='u-family-b','sent once with what was shown');
   assert(shown('transfer-result').includes('family-b に変えました')&&el('transfer-workspace').textContent.includes('family-b'),'result and the new owner');
  }
  await nav('flow-ssh');
  el('ssh-target').value='alpha';el('ssh-probe').click();await tick();
  assert(badge('ssh-3')==='確認済','probe alpha');
  el('ssh-target').value='beta';el('ssh-target').dispatchEvent(new Event('change'));
  assert(badge('ssh-3')!=='確認済','probe not shared');
  await nav('flow-agent');
  el('agent-probe-target').value='a1';el('agent-jobs-refresh').click();await tick();
  assert(badge('agent-3')==='確認済','agent a1 probe');
  el('agent-probe-target').value='a2';el('agent-probe-target').dispatchEvent(new Event('change'));await tick();
  assert(badge('agent-3')!=='確認済','agent not shared');
  // 高度操作: JSON欄なし・操作ごとの意味欄・送信直前変換・明示エラー。
  assert(!el('ssh-params') && !el('agent-args'),'no JSON fields');
  const setOp=(id,v)=>{el(id).value=v;el(id).dispatchEvent(new Event('change'));};
  const sshCalls=()=>calls.filter(c=>c.path.endsWith('/remote/ssh/operation'));
  const agentCalls=()=>calls.filter(c=>c.path.endsWith('/remote/agent/jobs')&&c.method==='POST');
  await nav('flow-ssh');
  el('ssh-target').value='alpha';
  setOp('ssh-operation','probe');
  assert(el('ssh-paths').closest('label').hidden,'ssh probe hides paths');
  setOp('ssh-operation','read_files');
  assert(!el('ssh-paths').closest('label').hidden,'ssh read_files shows paths');
  el('ssh-paths').value='src/a.py\nsrc/a.py';
  let before=sshCalls().length;
  el('ssh-run').click();await tick();
  assert(sshCalls().length===before,'duplicate paths not sent');
  assert(el('ssh-result').textContent.includes('入力エラー'),'duplicate paths explicit error');
  el('ssh-paths').value='src/a.py\nsrc/b.py';
  el('ssh-run').click();await tick();
  assert(JSON.stringify(sshCalls().slice(-1)[0].payload.params)===JSON.stringify({paths:['src/a.py','src/b.py']}),'ssh paths converted');
  setOp('ssh-operation','run_checks');
  input('ssh-job','job-1');el('ssh-profile').value='';
  before=sshCalls().length;el('ssh-run').click();await tick();
  assert(sshCalls().length===before,'missing profile not sent');
  el('ssh-profile').value='default';el('ssh-run').click();await tick();
  assert(sshCalls().slice(-1)[0].payload.params.profile==='default','ssh profile converted');
  setOp('ssh-operation','apply_files');
  input('ssh-sha','a'.repeat(40));
  const sshRow=document.querySelector('#ssh-file-rows .apply-file-row');
  sshRow.querySelector('.apply-path').value='src/new.py';
  sshRow.querySelector('.apply-content').value='print(1)\n';
  sshRow.querySelector('.apply-absent').checked=true;
  el('ssh-run').click();await tick();
  const sshApply=sshCalls().slice(-1)[0].payload;
  assert(JSON.stringify(sshApply.params)==='{}'&&sshApply.files[0].path==='src/new.py'&&sshApply.files[0].expect_absent===true,'ssh apply files top-level');
  await nav('flow-agent');
  assert(el('agent-submit').disabled,'agent submit disabled without id');
  el('agent-id').value='a1';el('agent-id').dispatchEvent(new Event('input'));
  assert(!el('agent-submit').disabled,'agent submit enabled with id');
  setOp('agent-operation','probe');
  assert(el('agent-workspace').closest('label').hidden,'agent probe hides workspace');
  setOp('agent-operation','create_worktree');
  el('agent-workspace').value='my-project';
  el('agent-worktree').value='job-2';el('agent-sha').value='b'.repeat(40);
  el('agent-submit').click();await tick();
  assert(JSON.stringify(agentCalls().slice(-1)[0].payload.args)===JSON.stringify({workspace:'my-project',worktree_id:'job-2',base_sha:'b'.repeat(40)}),'agent create_worktree converted');
  setOp('agent-operation','apply_files');
  const agentRow=document.querySelector('#agent-file-rows .apply-file-row');
  agentRow.querySelector('.apply-path').value='src/x.py';
  agentRow.querySelector('.apply-content').value='x=1\n';
  agentRow.querySelector('.apply-expected').value='c'.repeat(64);
  agentRow.querySelector('.apply-absent').checked=true;
  before=agentCalls().length;el('agent-submit').click();await tick();
  assert(agentCalls().length===before,'expected+absent conflict not sent');
  assert(el('agent-result').textContent.includes('入力エラー'),'conflict explicit error');
  agentRow.querySelector('.apply-absent').checked=false;
  el('agent-submit').click();await tick();
  const agentApply=agentCalls().slice(-1)[0].payload.args;
  assert(agentApply.worktree_id==='job-2'&&agentApply.files[0].must_not_exist===false&&agentApply.files[0].expected_sha256==='c'.repeat(64),'agent apply converted');
  setOp('agent-operation','remove_worktree');
  el('agent-force').checked=true;el('agent-submit').click();await tick();
  assert(agentCalls().slice(-1)[0].payload.args.force===true,'agent force converted');
  await nav('flow-github');
  input('github-sha','a'.repeat(40));input('github-job','test-job');
  el('github-verify').click();await tick();
  assert(badge('gh-3')==='確認済','sha pass');
  input('github-sha','b'.repeat(40));assert(badge('gh-3')!=='確認済','sha changed');
  assert(document.documentElement.scrollWidth<=innerWidth+2,'horizontal overflow');
  assert(errors.length===0,'JS errors '+errors.join(';'));
  document.body.dataset.browserTest='PASS';
 } catch(e) {document.body.dataset.browserTest='FAIL';document.body.append(document.createTextNode(String(e.stack||e)));}
})();
"""

def browser_path():
    candidates = [shutil.which(n) for n in ('msedge','chrome','chromium','chromium-browser','google-chrome')]
    if os.name == 'nt':
        drive = os.environ.get('SystemDrive','C:')
        for folder in ('Program Files','Program Files (x86)'):
            for tail in ('Microsoft/Edge/Application/msedge.exe','Google/Chrome/Application/chrome.exe'):
                candidates.append(str(Path(drive + '/') / folder / tail))
    return next((p for p in candidates if p and Path(p).is_file()), None)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class PageServer(http.server.ThreadingHTTPServer):
    """画面のファイルを配る。標準の待ち行列（5）では、混雑時にスクリプトの
    要求が断られ、画面が欠けたまま検査が始まる（98回中15回、128で0回）。"""
    request_queue_size = 128


class RemoteBrowserTest(unittest.TestCase):
    def test_browser_admin_and_readonly(self):
        browser = browser_path()
        if not browser:
            self.skipTest('Chromium/Edge not installed; browser operation unverified')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            static = root / 'static'
            static.mkdir()
            for name in ('remote.css','remote-components.css',
                         'remote-accessibility.css','remote.js',
                         'remote-ops.js','remote-admin.js',
                         'remote-settings-changes.js',
                         'remote-settings.js','remote-settings-save.js',
                         'remote-settings-grants.js'):
                shutil.copyfile(ROOT / name, static / name)
            html = (ROOT / 'remote.html').read_text(encoding='utf-8')
            html = html.replace('<head>', '<head><meta http-equiv="Content-Security-Policy" content="default-src \'self\'; script-src \'self\' \'unsafe-inline\'; style-src \'self\'; connect-src \'none\'">',1)
            html = html.replace('<script src="static/remote.js">','<script>'+MOCK+'</script><script src="static/remote.js">',1)
            # 画面を直接開いたとき用。操作の台本を入れない。
            (root/'direct.html').write_text(html,encoding='utf-8')
            html = html.replace('</body>', '<script>'+CHECK+'</script></body>',1)
            (root/'remote').write_text(html,encoding='utf-8')
            # 拡張子でtext/htmlを返し、本物のHTMLとして読み込ませる。
            (root/'remote.html').write_text(html,encoding='utf-8')
            handler=functools.partial(QuietHandler,directory=str(root))
            server=PageServer(('127.0.0.1',0),handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for role,width in (('admin',1280),('reader',430),('direct',1280)):
                    with self.subTest(role=role):
                        profile=root/('profile-'+role)
                        args=[browser,'--headless','--disable-gpu','--no-first-run',
                              '--no-default-browser-check','--disable-background-networking',
                              '--disable-component-update','--disable-sync','--no-proxy-server',
                              '--disable-extensions','--disable-crash-reporter',
                              '--user-data-dir='+str(profile),'--window-size='+str(width)+',900',
                              '--dump-dom','--virtual-time-budget=5000',
                              'http://127.0.0.1:'+str(server.server_port)+
                              ('/direct.html?role=admin#backup' if role=='direct'
                               else '/remote.html?role='+role)]
                        if os.name != 'nt' and os.geteuid()==0:
                            args.insert(1,'--no-sandbox')
                        run=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)
                        out=run.stdout.decode('utf-8',errors='replace')
                        self.assertEqual(run.returncode,0,run.stderr.decode('utf-8',errors='replace')[-1500:])
                        if role=='direct':
                            # 読み込み順の誤りは、画面を移ってからでは出ない。
                            self.assertIn('2.5 GB（1件）/ 上限 30 GB',out)
                            self.assertNotIn('is not defined',out)
                            continue
                        self.assertIn('data-browser-test="PASS"',out, out[-2500:])
            finally:
                server.shutdown();server.server_close();thread.join(timeout=5)
