// 外部プロジェクト開発画面。状態確認と許可範囲内の操作を行う。
// 設定変更は remote-settings.js 側で、localhost直接アクセスの場合だけ可能。
"use strict";

const $ = (id) => document.getElementById(id);
const show = (id, value) => {
  $(id).textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
};

// ブラウザ認証: '/' や '/dev' と同じ localai_key を使う。/remote は
// 許可ネットワーク（localhost/LAN/VPN）からの直接アクセス専用なので、
// ホスト名で絞らず保存済みキーを付ける。キーが無い・失効している場合は
// 401 を受けて一度だけ入力を求め、sessionStorage に保持して再試行する。
let apiKey = sessionStorage.getItem("localai_key") ||
  localStorage.getItem("localai_key") || "";
let keyPrompt = null;

function askKey() {
  // 状態取得と設定取得が同時に401になっても入力は1回だけにする。
  if (!keyPrompt) {
    keyPrompt = Promise.resolve().then(() => {
      const entered = (prompt(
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
  const res = await fetch(path, { ...options, headers });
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

loadStatus().catch((e) => { $("status-cards").textContent = String(e); });
