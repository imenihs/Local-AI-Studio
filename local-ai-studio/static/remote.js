// 外部プロジェクト開発画面。状態確認と許可範囲内の操作を行う。
// 設定変更は remote-settings.js 側で、許可ネットワーク直接アクセス、
// または admin ロールでログインした場合だけ可能（サーバー側で判定）。
"use strict";

const $ = (id) => document.getElementById(id);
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

function card(title, enabled, detail) {
  return `<div class="card"><strong>${title}</strong><br>` +
    `<span class="${enabled ? "on" : "off"}">${enabled ? "有効" : "無効（ローカルconfigで有効化）"}</span>` +
    `<br>${detail}</div>`;
}

async function loadStatus() {
  const s = await api("/api/v1/remote/status");
  $("status-cards").innerHTML =
    card("A: SSH", s.ssh_enabled, "ターゲット: " + (s.ssh_targets.join(", ") || "未登録")) +
    card("C: エージェント", s.agent_enabled, "登録: " + s.agents.length + "台") +
    card("B: GitHub", s.github_enabled, "ソース: " + (s.github_sources.join(", ") || "未登録")) +
    card("ホスト試験実行", s.host_test_execution_enabled, "二重opt-in");
  const fill = (id, names) => {
    $(id).innerHTML = names.map((n) => `<option>${n}</option>`).join("");
  };
  fill("ssh-target", s.ssh_targets);
  fill("github-source", s.github_sources);
  $("agents").innerHTML = s.agents.length
    ? "<table><tr><th>ID</th><th>名前</th><th>状態</th></tr>" +
      s.agents.map((a) => `<tr><td>${a.agent_id || ""}</td><td>${a.name || ""}</td>` +
        `<td>${a.revoked_at ? "失効済み" : "有効"}</td></tr>`).join("") + "</table>"
    : "<p>登録エージェントなし（下の設定で登録できます）</p>";
}

async function loadAgentJobs() {
  const { jobs } = await api("/api/v1/remote/agent/jobs?limit=50");
  const cls = (j) => j.status === "done" ? "pass"
    : (j.status === "failed" || j.status === "cancelled") ? "fail" : "notrun";
  $("agent-jobs").innerHTML = jobs.length
    ? "<table><tr><th>ジョブ</th><th>操作</th><th>状態</th><th></th></tr>" +
      jobs.map((j) => `<tr><td>${j.job_id}</td><td>${j.operation}</td>` +
        `<td class="${cls(j)}">${j.status}</td>` +
        `<td><button data-cancel="${j.job_id}">キャンセル</button></td></tr>`).join("") + "</table>"
    : "<p>ジョブなし</p>";
  document.querySelectorAll("[data-cancel]").forEach((b) => {
    b.onclick = async () => {
      show("agent-result", await api("/api/v1/remote/agent/jobs/" + b.dataset.cancel, { method: "DELETE" }));
      loadAgentJobs();
    };
  });
}

$("refresh").onclick = () => loadStatus().catch((e) => show("ssh-result", String(e)));
$("ssh-plan").onclick = async () => {
  try {
    show("ssh-result", await post("/api/v1/remote/ssh/plan", {
      target: $("ssh-target").value, job_id: $("ssh-job").value,
      files: [], base_sha: $("ssh-sha").value || null,
    }));
  } catch (e) { show("ssh-result", String(e)); }
};
$("ssh-run").onclick = async () => {
  try {
    show("ssh-result", await post("/api/v1/remote/ssh/operation", {
      target: $("ssh-target").value, operation: $("ssh-operation").value,
      job_id: $("ssh-job").value || null, base_sha: $("ssh-sha").value || null,
      params: JSON.parse($("ssh-params").value || "{}"),
    }));
  } catch (e) { show("ssh-result", String(e)); }
};
$("agent-submit").onclick = async () => {
  try {
    show("agent-result", await post("/api/v1/remote/agent/jobs", {
      agent_id: $("agent-id").value, operation: $("agent-operation").value,
      args: JSON.parse($("agent-args").value || "{}"),
    }));
    loadAgentJobs();
  } catch (e) { show("agent-result", String(e)); }
};
$("agent-jobs-refresh").onclick = () => loadAgentJobs().catch((e) => show("agent-result", String(e)));
$("github-verify").onclick = async () => {
  try {
    show("github-result", await post("/api/v1/remote/github/verify", {
      source: $("github-source").value, sha: $("github-sha").value,
      job_id: $("github-job").value, profile: $("github-profile").value || "default",
    }));
  } catch (e) { show("github-result", String(e)); }
};

// B方式の出口実行。書き込み系は確認ダイアログを経て confirm=true で送る。
// サーバー側でも allow_github_write + confirm が必須で、競合・検証不合格・
// 先端不一致は明示エラーになる（自動解決・上書きはしない）。
const ghCommon = () => ({
  source: $("github-source").value,
  job_id: $("github-job").value,
  profile: $("github-profile").value || "default",
});
async function ghExit(path, data, confirmText) {
  if (confirmText && !confirm(confirmText)) return;
  try {
    show("github-result", await post(path, data));
  } catch (e) { show("github-result", String(e)); }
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
  "固定作業ブランチを基底SHAから作成しますか？\n同名ブランチがある場合は上書きせず停止します。");
$("github-pr-create").onclick = () => ghExit(
  "/api/v1/remote/github/pull-request/create",
  { ...ghCommon(), sha: $("github-sha").value,
    title: $("github-pr-title").value, body: $("github-pr-body").value,
    confirm: true },
  "検証合格SHAでPRを作成しますか？\n検証記録（SHA＋ジョブID）が本文へ添付されます。");
$("github-pr-merge").onclick = () => ghExit(
  "/api/v1/remote/github/pull-request/merge",
  { ...ghCommon(), pr_number: Number($("github-pr-number").value),
    sha: $("github-sha").value, method: $("github-merge-method").value,
    confirm: true },
  "PRをマージしますか？\n競合がある場合は自動解決せず停止します。マージ後はマージ後SHAの再検証が必要です。");
$("github-branch-delete").onclick = () => ghExit(
  "/api/v1/remote/github/branch/delete",
  { source: $("github-source").value, sha: $("github-sha").value || null,
    job_id: $("github-job").value || null, confirm: true },
  "固定作業ブランチを削除しますか？\nマージ済み証拠がある場合だけ削除し、次回は同名で作り直します。");

loadStatus().catch((e) => { $("status-cards").textContent = String(e); });
