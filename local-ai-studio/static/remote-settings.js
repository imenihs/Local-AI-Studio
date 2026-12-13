// remote設定（SSH/エージェント/GitHub）の管理画面。
// 設定変更APIはサーバー側で許可ネットワーク直接アクセス、または admin ログイン時のみ許可される。
// 保存前には内容確認ダイアログを出し、confirm=true の場合だけ送る。
"use strict";

let currentRemote = null;

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function renderSettings() {
  const r = currentRemote;
  $("set-allow-ssh").checked = !!r.allow_ssh;
  $("set-agent-enabled").checked = !!(r.agent && r.agent.enabled);
  $("set-agent-lease").value = (r.agent && r.agent.lease_seconds) || 120;
  $("set-allow-github").checked = !!r.allow_github_source;
  $("set-audit-retention").value = r.audit_retention_days || 14;
  $("set-worktree-retention").value = r.worktree_retention_days || 7;
  const sshNames = Object.keys(r.ssh_targets || {});
  $("ssh-target-list").innerHTML = sshNames.length
    ? "<table><tr><th>名前</th><th>接続先</th><th>許可</th><th>worktree保持</th><th></th></tr>" +
      sshNames.map((n) => {
        const t = r.ssh_targets[n];
        // 個別指定が無ければ全体設定（既定7日）が効くことを明示する。
        const retention = t.worktree_retention_days != null
          ? `${esc(t.worktree_retention_days)}日（個別）`
          : `${esc(r.worktree_retention_days || 7)}日（全体）`;
        return `<tr><td>${esc(n)}</td><td>${esc(t.user)}@${esc(t.host)}:${esc(t.port || 22)}</td>` +
          `<td>${t.allowed ? "許可" : "未許可"}</td><td>${retention}</td>` +
          `<td><button data-ssh-del="${esc(n)}">削除</button></td></tr>`;
      }).join("") + "</table>"
    : "<p>SSHターゲット未登録</p>";
  const ghNames = Object.keys(r.github_sources || {});
  $("github-source-list").innerHTML = ghNames.length
    ? "<table><tr><th>名前</th><th>固定作業ブランチ</th><th>基底</th><th>書き込み</th><th></th></tr>" +
      ghNames.map((n) => {
        const g = r.github_sources[n];
        return `<tr><td>${esc(n)}</td><td>${esc(g.branch)}</td>` +
          `<td>${esc(g.base_branch || "main")}</td>` +
          `<td>${g.allow_github_write ? "許可" : "未許可"}</td>` +
          `<td><button data-gh-del="${esc(n)}">削除</button></td></tr>`;
      }).join("") + "</table>"
    : "<p>GitHubソース未登録</p>";
  document.querySelectorAll("[data-ssh-del]").forEach((b) => {
    b.onclick = () => { delete currentRemote.ssh_targets[b.dataset.sshDel]; renderSettings(); };
  });
  document.querySelectorAll("[data-gh-del]").forEach((b) => {
    b.onclick = () => { delete currentRemote.github_sources[b.dataset.ghDel]; renderSettings(); };
  });
  $("settings-body").textContent =
    "現在の設定を読み込み済み。変更は「設定を保存」で反映されます。";
}

function renderSettingsAgents(agents) {
  $("settings-agents").innerHTML = agents.length
    ? "<table><tr><th>ID</th><th>名前</th><th>状態</th><th></th></tr>" +
      agents.map((a) => `<tr><td>${esc(a.agent_id)}</td><td>${esc(a.name)}</td>` +
        `<td>${a.revoked_at ? "失効済み" : "有効"}</td>` +
        `<td>${a.revoked_at ? "" : `<button data-revoke="${esc(a.agent_id)}">失効</button>`}</td></tr>`
      ).join("") + "</table>"
    : "<p>登録エージェントなし</p>";
  document.querySelectorAll("[data-revoke]").forEach((b) => {
    b.onclick = async () => {
      if (!confirm(`エージェント ${b.dataset.revoke} を失効しますか？`)) return;
      try {
        show("settings-result", await post(
          "/api/v1/remote/agents/" + b.dataset.revoke + "/revoke", { confirm: true }));
        loadSettings();
      } catch (e) { show("settings-result", String(e)); }
    };
  });
}

async function loadSettings() {
  try {
    const data = await api("/api/v1/remote/settings");
    currentRemote = data.remote;
    renderSettings();
    renderSettingsAgents(data.agents || []);
  } catch (e) {
    // 外部公開経由では設定APIは403になる。その旨を明示して操作させない。
    $("settings-body").textContent =
      "設定は許可ネットワーク（localhost/LAN/VPN）からのみ表示・変更できます（" + String(e) + "）";
  }
}

$("set-ssh-add").onclick = () => {
  try {
    const name = $("set-ssh-name").value.trim();
    if (!name) throw new Error("名前を入力してください");
    const target = {
      host: $("set-ssh-host").value.trim(),
      port: Number($("set-ssh-port").value || 22),
      user: $("set-ssh-user").value.trim(),
      key_file: $("set-ssh-key").value.trim(),
      project_root: $("set-ssh-root").value.trim(),
      allowed: $("set-ssh-allowed").checked,
      test_profiles: JSON.parse($("set-ssh-profiles").value || "{}"),
    };
    // 保持日数は空欄なら個別指定なし（全体設定が効く）。不正値は
    // サーバー側検証で明示エラーになり、部分保存はされない。
    const retention = $("set-ssh-retention").value.trim();
    if (retention !== "") target.worktree_retention_days = Number(retention);
    currentRemote.ssh_targets[name] = target;
    renderSettings();
    show("settings-result", `ターゲット ${name} を一覧へ追加しました（保存はまだです）`);
  } catch (e) { show("settings-result", String(e)); }
};

$("set-gh-add").onclick = () => {
  try {
    const name = $("set-gh-name").value.trim();
    if (!name) throw new Error("名前を入力してください");
    currentRemote.github_sources[name] = {
      repository_root: $("set-gh-repo").value.trim(),
      worktree_root: $("set-gh-worktree").value.trim(),
      // 作業ブランチはプロジェクト固定の1本（例 feat/work）。
      branch: $("set-gh-branch").value.trim(),
      base_branch: $("set-gh-base-branch").value.trim() || "main",
      remote: $("set-gh-remote").value.trim() || "origin",
      github_repo: $("set-gh-repo-slug").value.trim() || null,
      allow_github_write: $("set-gh-write").checked,
      enabled: true,
      test_profiles: JSON.parse($("set-gh-profiles").value || "{}"),
    };
    renderSettings();
    show("settings-result", `ソース ${name} を一覧へ追加しました（保存はまだです）`);
  } catch (e) { show("settings-result", String(e)); }
};

// サーバーURLの初期値はこの画面のオリジン（対象PCから届くURLへ編集可能）。
if (!$("set-agent-server-url").value) {
  $("set-agent-server-url").value = location.origin;
}

$("set-agent-register").onclick = async () => {
  const name = $("set-agent-name").value.trim();
  if (!name) { show("settings-result", "登録名を入力してください"); return; }
  const wantBundle = $("set-agent-bundle").checked;
  let bundle = null;
  if (wantBundle) {
    try {
      bundle = {
        server_url: $("set-agent-server-url").value.trim(),
        workspaces: JSON.parse($("set-agent-workspaces").value || "{}"),
        test_profiles: JSON.parse($("set-agent-profiles").value || "{}"),
      };
    } catch (e) {
      show("settings-result", "作業ルート/テストプロファイルのJSONが不正です: " + String(e));
      return;
    }
    if (!bundle.server_url) {
      show("settings-result", "サーバーURLを入力してください"); return;
    }
  }
  if (!confirm(`エージェント「${name}」を登録し、トークンを発行しますか？` +
      (wantBundle ? "\n配置バンドルも同時に生成してダウンロードします。" : ""))) return;
  try {
    const r = await post("/api/v1/remote/agents",
      bundle ? { name, confirm: true, bundle } : { name, confirm: true });
    if (r.bundle_base64) {
      // トークンはバンドル内設定にだけ入る。画面へは平文を出さない。
      const bytes = Uint8Array.from(atob(r.bundle_base64),
        (c) => c.charCodeAt(0));
      const url = URL.createObjectURL(
        new Blob([bytes], { type: "application/zip" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = r.bundle_filename || "local-ai-studio-agent.zip";
      a.click();
      URL.revokeObjectURL(url);
      show("agent-token",
        `agent_id: ${r.agent_id}\n` +
        `配置バンドル ${a.download} をダウンロードしました。\n` +
        "対象PCで展開し、README の手順で install を実行してください。" +
        "トークンはバンドル内 agent-config.json にだけ入っています。");
    } else {
      // 平文トークンはこの一度だけ表示する。再表示はできない。
      show("agent-token",
        `agent_id: ${r.agent_id}\ntoken: ${r.token}\n` +
        "※トークンはこの一度だけ表示されます。対象PCのエージェント設定へ控えてください。");
    }
    loadSettings();
  } catch (e) { show("settings-result", String(e)); }
};

$("settings-save").onclick = async () => {
  if (!currentRemote) { show("settings-result", "設定が読み込めていません"); return; }
  currentRemote.allow_ssh = $("set-allow-ssh").checked;
  currentRemote.agent = {
    ...(currentRemote.agent || {}),
    enabled: $("set-agent-enabled").checked,
    lease_seconds: Number($("set-agent-lease").value || 120),
  };
  currentRemote.allow_github_source = $("set-allow-github").checked;
  currentRemote.audit_retention_days = Number($("set-audit-retention").value || 14);
  currentRemote.worktree_retention_days = Number($("set-worktree-retention").value || 7);
  // 変更前確認: 保存内容の要約を見せてから送る。
  const summary =
    `SSH: ${currentRemote.allow_ssh ? "有効" : "無効"} / ターゲット ${Object.keys(currentRemote.ssh_targets).join(", ") || "なし"}\n` +
    `エージェント: ${currentRemote.agent.enabled ? "有効" : "無効"}\n` +
    `GitHub: ${currentRemote.allow_github_source ? "有効" : "無効"} / ソース ${Object.keys(currentRemote.github_sources).join(", ") || "なし"}\n` +
    `保持期間: 監査ログ ${currentRemote.audit_retention_days}日 / worktree ${currentRemote.worktree_retention_days}日`;
  if (!confirm("以下の設定で保存しますか？\n\n" + summary)) return;
  try {
    const r = await api("/api/v1/remote/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ remote: currentRemote, confirm: true }),
    });
    show("settings-result",
      `保存しました（${r.saved_to}、バックアップ: ${r.backup || "なし"}）`);
    currentRemote = r.remote;
    renderSettings();
    loadStatus().catch(() => {});
  } catch (e) { show("settings-result", String(e)); }
};

loadSettings();
