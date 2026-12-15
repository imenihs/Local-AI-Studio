// 外部プロジェクト開発画面。状態確認と許可範囲内の操作を行う。
// 設定変更は remote-settings.js 側で、許可ネットワーク直接アクセス、
// または admin ロールでログインした場合だけ可能（サーバー側で判定）。
"use strict";

const $ = (id) => document.getElementById(id);
// 方式ごとに表示を切り替える。URLのハッシュで戻る・進む・直リンクも機能する。
function activateRemotePanel() {
  const panels = [...document.querySelectorAll(".remote-panel")];
  const requested = location.hash.slice(1);
  const selected = panels.some(p => p.id === requested) ? requested : "status";
  panels.forEach(p => { p.hidden = p.id !== selected; });
  document.querySelectorAll("[data-panel]").forEach(a => {
    if (a.dataset.panel === selected) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}
window.addEventListener("hashchange", () => { activateRemotePanel(); window.scrollTo(0,0); });
activateRemotePanel();
const htmlText = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function fillSelect(id, entries) {
  const el = $(id), before = el.value;
  el.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
  if (entries.some(([value]) => value === before)) el.value = before;
}
function agentLabel(a) {
  if (a.revoked_at) return "失効済み";
  if (a.online === true) return "オンライン";
  return a.last_seen_at ? "オフライン" : "未接続";
}
function agentLastSeen(a) {
  return a.last_seen_at ? new Date(a.last_seen_at * 1000).toLocaleString("ja-JP") : "—";
}
const show = (id, value) => {
  $(id).textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
};

// 公開パス配下（中継経由）でも動くよう、API は画面の場所を基準にする。
const appBase = new URL(".", location.href).pathname;
const appPath = (path) => appBase + path.replace(/^\//, "");
const remoteWeb = appBase !== "/";
// ブラウザ認証: 直接アクセスでは '/' や '/dev' と同じ localai_key を使う。
// 中継経由（remoteWeb）では Bearer キーを送らず、ユーザログイン
// セッションに任せる（設定変更は admin ロールの場合だけサーバーが許可）。
// 直接アクセスでキーが無い・失効している場合は 401 を受けて一度だけ
// 入力を求め、sessionStorage に保持して再試行する。
let apiKey = remoteWeb ? "" : (sessionStorage.getItem("localai_key") ||
  localStorage.getItem("localai_key") || "");
let keyPrompt = null;

function askKey() {
  // 状態取得と設定取得が同時に401になっても入力は1回だけにする。
  if (!keyPrompt) {
    keyPrompt = Promise.resolve().then(() => {
      const entered = remoteWeb ? "" : (prompt(
        "Local AI Studio の APIキー（api-key.txt の値）を入力してください。ユーザログイン済みの場合はキャンセルして、トップ画面（/）でログインしてください") || "").trim();
      if (entered) {
        apiKey = entered;
        sessionStorage.setItem("localai_key", entered);
      }
      return entered;
    }).finally(() => { keyPrompt = null; });
  }
  return keyPrompt;
}

async function api(path, options = {}, retried = false) {
  const headers = { ...(options.headers || {}),
    ...(apiKey ? { Authorization: "Bearer " + apiKey } : {}) };
  const res = await fetch(appPath(path), { ...options, headers });
  if (res.status === 401 && !retried && await askKey()) {
    return api(path, options, true);
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(body.detail || body.error ||
      ("HTTP " + res.status + " " + res.statusText));
  }
  return body;
}
const post = (path, data) => api(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(data),
});

// エラー時に「次にやること」を添える。サーバーの文言だけでは次の一手が
// 分からないため、代表的な失敗を手順へ対応付ける（判定は表示専用で、
// 権限・成否の最終判定はサーバー側のまま）。
function nextAction(message) {
  const m = String(message || "");
  const rules = [
    [/401|Unauthorized|APIキー/, "トップ画面（/）でログインし直すか、APIキー設定を確認してください。"],
    [/403|Forbidden|許可ネットワーク|admin/, "設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセスか、adminロールでのログインが必要です。トップ画面でadminログインしてから開き直してください。"],
    [/無効です|有効化/, "該当方式の「有効化」チェックを入れて「設定を保存」を押してから、もう一度実行してください。"],
    [/未登録|登録されていません|not found|見つかりません/i, "手順1で登録して「一覧へ追加」→手順2で保存まで済んでいるか確認してください。"],
    [/host key|known_hosts|ホスト鍵/i, "対象PCのホスト鍵が未登録か変わっています。このPCのターミナルで一度 ssh 接続して鍵を確認・登録してから再実行してください。"],
    [/Permission denied|認証|鍵ファイル|key_file|identity/i, "ユーザー名と鍵ファイルパス（~/.ssh/config の User / IdentityFile と同じか）、対象PC側に公開鍵が登録されているかを確認してください。"],
    [/timed out|timeout|接続できません|Connection refused|unreachable|名前解決/i, "ホスト（IP）とポートが正しいか、対象PCが起動してSSHが待ち受けているか、LAN/VPNに接続できているかを確認してください。"],
    [/JSON|SyntaxError/i, "JSON欄の書式（引用符・カンマ・波括弧）を確認してください。入力例をそのまま書き換えるのが確実です。"],
    [/SHA|40桁/, "コミットSHAは40桁のフルSHAで入力してください（短縮形は使えません）。"],
    [/競合|CONFLICTING|DIRTY|mergeable/i, "競合は自動解決しません。GitHub上で競合を解消し、新しい先端SHAを再検証してから進めてください。"],
    [/gh |gh CLI|auth login/i, "このPCで gh auth login が済んでいるか、git の認証（SSH鍵／資格情報ヘルパー）が通るかを確認してください。"],
    [/検証.*(不合格|記録|合格)|not_run/, "先に「取得して検証」で対象SHA＋ジョブIDの合格記録を作ってください。未実施・不合格のままPR・マージはできません。"],
  ];
  for (const [pattern, hint] of rules) {
    if (pattern.test(m)) return hint;
  }
  return "入力値と手順の進み具合（上部のバッジ）を確認し、直してから再実行してください。";
}
function showError(id, error) {
  const message = String(error && error.message ? error.message : error);
  show(id, message + "\n\n次にやること: " + nextAction(message));
}

// 進み具合バッジ。登録・有効化は状態から自動判定し、接続確認だけは
// この画面で成功した時点で「済」にする（サーバーに履歴は残らないため）。
let lastStatus = null;
let sshProbeTarget = null;
let agentProbeTarget = null;
let githubVerification = null;
function updateStepBadges() {
  const s = lastStatus || {};
  const done = {
    "ssh-1": (s.ssh_targets || []).length > 0,
    "ssh-2": !!s.ssh_enabled,
    "ssh-3": !!s.ssh_enabled && !!$("ssh-target").value && sshProbeTarget === $("ssh-target").value,
    "agent-1": !!s.agent_enabled,
    "agent-2": (s.agents || []).some((a) => a.agent_id && !a.revoked_at),
    "agent-3": !!s.agent_enabled && !!$("agent-probe-target").value && agentProbeTarget === $("agent-probe-target").value,
    "gh-1": (s.github_sources || []).length > 0,
    "gh-2": !!s.github_enabled,
    "gh-3": !!s.github_enabled && githubVerification !== null && githubVerification === githubSelection(),
  };
  document.querySelectorAll("[data-step]").forEach((li) => {
    const badge = li.querySelector(".badge");
    if (!badge) return;
    const isDone = !!done[li.dataset.step];
    badge.textContent = isDone ? "確認済" : (li.dataset.step.endsWith("-3") ? "未確認" : "未設定");
    badge.className = "badge " + (isDone ? "done" : "todo");
  });
}

function githubSelection() { return JSON.stringify([$("github-source").value, $("github-sha").value.trim().toLowerCase(), $("github-job").value.trim(), $("github-profile").value || "default"]); }
function card(title, enabled, detail) {
  return `<div class="card"><strong>${title}</strong><br>` +
    `<span class="${enabled ? "on" : "off"}">${enabled ? "有効" : "無効"}</span>` +
    `<br>${detail}</div>`;
}

async function loadStatus() {
  const s = await api("/api/v1/remote/status");
  lastStatus = s;
  const agents = (s.agents || []).filter(a => a.agent_id);
  const active = agents.filter(a => !a.revoked_at);
  const listError = (s.agents || []).some(a => a.error);
  const next = (flow, label) => '<a href="#' + flow + '">' + label + ' →</a>';
  $("status-cards").innerHTML =
    card("SSH接続", s.ssh_enabled, "登録 " + s.ssh_targets.length + " 件<br>" + next("flow-ssh", "接続先を管理")) +
    card("エージェント", s.agent_enabled, (listError ? "端末一覧の取得失敗" :
      "登録 " + active.length + " 台 / オンライン " + active.filter(a => a.online === true).length + " 台")
      + "<br>" + next("flow-agent", "端末を管理")) +
    card("GitHub", s.github_enabled, "登録 " + s.github_sources.length + " 件<br>" + next("flow-github", "リポジトリを管理")) +
    card("ホスト試験実行", s.host_test_execution_enabled, "実行許可の状態。接続・試験の成功を示すものではありません。");
  for (const [id, enabled] of [["ssh-state",s.ssh_enabled],["agent-state",s.agent_enabled],["github-state",s.github_enabled]]) {
    $(id).textContent = enabled ? "方式：有効" : "方式：無効";
    $(id).className = "badge " + (enabled ? "done" : "todo");
  }
  fillSelect("ssh-target", s.ssh_targets.map(n => [n,n]));
  fillSelect("github-source", s.github_sources.map(n => [n,n]));
  fillSelect("agent-probe-target", active.map(a => [a.agent_id, a.name || a.agent_id]));
  $("agents").innerHTML = listError ? "<p class='fail'>端末一覧を取得できません。状態を更新してください。</p>" : agents.length
    ? "<table><tr><th>名前</th><th>接続状態</th><th>最終通信</th></tr>" +
      agents.map(a => "<tr><td>" + htmlText(a.name || a.agent_id) + "</td><td>" + htmlText(agentLabel(a))
      + "</td><td>" + htmlText(agentLastSeen(a)) + "</td></tr>").join("") + "</table>"
    : "<p class='note'>登録端末はありません。</p>";
  if (typeof configEditable !== "undefined" && !configEditable) {
    $("ssh-target-list").textContent = s.ssh_targets.join("、") || "登録なし";
    $("github-source-list").textContent = s.github_sources.join("、") || "登録なし";
  }
  if (typeof configEditable !== "undefined" && configEditable) {
    if (listError) $("settings-agents").textContent = "端末一覧の取得に失敗しました。";
    else renderSettingsAgents(agents);
  }
  updateStepBadges();
}
async function loadAgentJobs() {
  const selected = $("agent-probe-target").value;
  if (!selected) { $("agent-jobs").textContent = "登録端末がありません。"; return; }
  const response = await api("/api/v1/remote/agent/jobs?limit=50");
  if ($("agent-probe-target").value !== selected) return;
  const jobs = (response.jobs || []).filter(j => j.agent_id === selected);
  const probe = jobs.find(j => j.operation === "probe" && j.agent_id === selected);
  agentProbeTarget = probe && probe.status === "done" && probe.result?.ok === true ? selected : null;
  updateStepBadges();
  const cls = (j) => j.status === "done" ? "pass"
    : (j.status === "failed" || j.status === "cancelled") ? "fail" : "notrun";
  $("agent-jobs").innerHTML = jobs.length
    ? "<table><tr><th>ジョブ</th><th>操作</th><th>状態</th><th></th></tr>" +
      jobs.map((j) => `<tr><td>${htmlText(j.job_id)}</td><td>${htmlText(j.operation)}</td>` +
        `<td class="${cls(j)}">${htmlText(j.status)}</td>` +
        `<td>${["pending","leased","running"].includes(j.status) ? '<button data-cancel="' + htmlText(j.job_id) + '">キャンセル</button>' : "—"}</td></tr>`).join("") + "</table>"
    : "<p>ジョブなし</p>";
  document.querySelectorAll("[data-cancel]").forEach((b) => {
    b.onclick = async () => {
      if (!confirm("このジョブのキャンセルを要求しますか？")) return;
      try {
        show("agent-result", await api("/api/v1/remote/agent/jobs/" + encodeURIComponent(b.dataset.cancel), { method: "DELETE" }));
        await loadAgentJobs();
      } catch(e) { showError("agent-result",e); }
    };
  });
}

$("refresh").onclick = async () => {
  try { await loadStatus(); await loadSettings(); if (location.hash === "#flow-agent") await loadAgentJobs(); }
  catch (e) { showError("settings-result", e); }
};
$("ssh-target").onchange = updateStepBadges;
$("agent-probe-target").onchange = () => { agentProbeTarget = null; updateStepBadges(); loadAgentJobs().catch(e => showError("agent-result", e)); };
for (const id of ["github-source","github-sha","github-job","github-profile"]) $(id).addEventListener("input",updateStepBadges);
window.addEventListener("hashchange", () => { if (location.hash === "#flow-agent") loadAgentJobs().catch(e => showError("agent-result", e)); });

// 手順3の接続確認。probe の成否を言葉で示し、失敗時は次の一手を添える。
$("ssh-probe").onclick = async () => {
  const target = $("ssh-target").value;
  if (!target) {
    showError("ssh-result", new Error("ターゲットが未登録です"));
    return;
  }
  sshProbeTarget = null; updateStepBadges();
  $("ssh-probe").disabled = true;
  show("ssh-result", "接続確認中…");
  try {
    const r = await post("/api/v1/remote/ssh/operation", {
      target, operation: "probe", job_id: null, base_sha: null, params: {},
    });
    if (r.status === "succeeded") {
      sshProbeTarget = target;
      updateStepBadges();
      show("ssh-result", "接続OK: " + target +
        " へSSH接続できました。SSH方式の準備は完了です。\n\n" +
        JSON.stringify(r, null, 2));
    } else {
      show("ssh-result", "接続確認は成功していません（status: " + r.status + "）\n\n" +
        JSON.stringify(r, null, 2) +
        "\n\n次にやること: " + nextAction(JSON.stringify(r)));
    }
  } catch (e) { showError("ssh-result", e); } finally { $("ssh-probe").disabled = false; }
};
$("agent-probe").onclick = async () => {
  if ($("agent-probe").disabled) return;
  const agentId = $("agent-probe-target").value;
  if (!agentId) {
    showError("agent-result", new Error("エージェントが未登録です"));
    return;
  }
  $("agent-probe").disabled = true;
  try {
    agentProbeTarget = null; updateStepBadges();
    const r = await post("/api/v1/remote/agent/jobs", {
      agent_id: agentId, operation: "probe", args: {},
    });
    show("agent-result", "probeジョブを投入しました。下のジョブ一覧で done になれば接続OKです。" +
      "数十秒待って「ジョブ一覧を更新」を押してください。\n\n" +
      JSON.stringify(r, null, 2));
    await loadAgentJobs();
  } catch (e) { showError("agent-result", e); }
  finally { $("agent-probe").disabled = false; }
};
$("ssh-plan").onclick = async () => {
  try {
    show("ssh-result", await post("/api/v1/remote/ssh/plan", {
      target: $("ssh-target").value, job_id: $("ssh-job").value,
      files: [], base_sha: $("ssh-sha").value || null,
    }));
  } catch (e) { showError("ssh-result", e); }
};
$("ssh-run").onclick = async () => {
  try {
    show("ssh-result", await post("/api/v1/remote/ssh/operation", {
      target: $("ssh-target").value, operation: $("ssh-operation").value,
      job_id: $("ssh-job").value || null, base_sha: $("ssh-sha").value || null,
      params: JSON.parse($("ssh-params").value || "{}"),
    }));
  } catch (e) { showError("ssh-result", e); }
};
$("agent-submit").onclick = async () => {
  try {
    show("agent-result", await post("/api/v1/remote/agent/jobs", {
      agent_id: $("agent-id").value, operation: $("agent-operation").value,
      args: JSON.parse($("agent-args").value || "{}"),
    }));
    loadAgentJobs();
  } catch (e) { showError("agent-result", e); }
};
$("agent-jobs-refresh").onclick = () => loadAgentJobs().catch((e) => showError("agent-result", e));
const isSha = (v) => /^[0-9a-fA-F]{40}$/.test((v || "").trim());
function ghGuard({ sha = false, baseSha = false, job = false } = {}) {
  if (!$("github-source").value) return "ソースが未登録です";
  if (sha && !isSha($("github-sha").value)) return "コミットSHAは40桁で入力してください";
  if (baseSha && !isSha($("github-base-sha").value)) return "基底SHAは40桁で入力してください";
  if (job && !$("github-job").value.trim()) return "ジョブIDを入力してください（検証記録の束縛に使います）";
  return "";
}
$("github-verify").onclick = async () => {
  const problem = ghGuard({ sha: true, job: true });
  if (problem) { showError("github-result", new Error(problem)); return; }
  try {
    const selection = githubSelection();
    githubVerification = null; updateStepBadges();
    $("github-verify").disabled = true;
    show("github-result", "指定コミットを検証中…");
    const result = await post("/api/v1/remote/github/verify", {
      source: $("github-source").value, sha: $("github-sha").value,
      job_id: $("github-job").value, profile: $("github-profile").value || "default",
    });
    const v = result.verification || {};
    if (v.passed === true && v.status === "pass") githubVerification = selection;
    updateStepBadges();
    show("github-result", (githubVerification ? "検証合格" : "検証未合格（" + (v.status || "不明") + "）") + "\n\n" + JSON.stringify(result, null, 2));
  } catch (e) { showError("github-result", e); } finally { $("github-verify").disabled = false; }
};

// B方式の出口実行。書き込み系は確認ダイアログを経て confirm=true で送る。
// サーバー側でも allow_github_write + confirm が必須で、競合・検証不合格・
// 先端不一致は明示エラーになる（自動解決・上書きはしない）。
const ghCommon = () => ({
  source: $("github-source").value,
  job_id: $("github-job").value,
  profile: $("github-profile").value || "default",
});
async function ghExit(path, data, confirmText, guard = {}) {
  const problem = ghGuard(guard);
  if (problem) { showError("github-result", new Error(problem)); return; }
  if (confirmText && !confirm(confirmText)) return;
  try {
    show("github-result", await post(path, data));
  } catch (e) { showError("github-result", e); }
}
$("github-exit-status").onclick = () => ghExit(
  "/api/v1/remote/github/exit-status",
  { source: $("github-source").value,
    job_id: $("github-job").value || null,
    profile: $("github-profile").value || "default" });
$("github-branch-create").onclick = () => ghExit(
  "/api/v1/remote/github/branch/create",
  { source: $("github-source").value, base_sha: $("github-base-sha").value,
    job_id: $("github-job").value, confirm: true },
  "固定作業ブランチを基底SHAから作成しますか？\n同名ブランチがある場合は上書きせず停止します。",
  { baseSha: true, job: true });
$("github-pr-create").onclick = () => ghExit(
  "/api/v1/remote/github/pull-request/create",
  { ...ghCommon(), sha: $("github-sha").value,
    title: $("github-pr-title").value, body: $("github-pr-body").value,
    confirm: true },
  "検証合格SHAでPRを作成しますか？\n検証記録（SHA＋ジョブID）が本文へ添付されます。",
  { sha: true, job: true });
$("github-pr-merge").onclick = () => ghExit(
  "/api/v1/remote/github/pull-request/merge",
  { ...ghCommon(), pr_number: Number($("github-pr-number").value),
    sha: $("github-sha").value, method: $("github-merge-method").value,
    confirm: true },
  "PRをマージしますか？\n競合がある場合は自動解決せず停止します。マージ後はマージ後SHAの再検証が必要です。",
  { sha: true, job: true });
$("github-branch-delete").onclick = () => ghExit(
  "/api/v1/remote/github/branch/delete",
  { source: $("github-source").value, sha: $("github-sha").value || null,
    job_id: $("github-job").value || null, confirm: true },
  "固定作業ブランチを削除しますか？\nマージ済み証拠がある場合だけ削除し、次回は同名で作り直します。");

loadStatus().then(() => { if (location.hash === "#flow-agent") return loadAgentJobs(); }).catch((e) => { $("status-cards").textContent = "状態取得に失敗しました。"; showError("settings-result", e); });
