// remote設定（SSH/エージェント/GitHub）の管理画面。
// 設定変更APIはサーバー側で許可ネットワーク直接アクセス、または admin ログイン時のみ許可される。
// 保存前には内容確認ダイアログを出し、confirm=true の場合だけ送る。
"use strict";

let currentRemote = null;

// 未保存変更の表示。「一覧へ追加」しただけでは保存されないため、
// 保存が済むまで上部バナーで明示する。
let settingsDirty = false;
function setDirty(dirty) {
  settingsDirty = dirty;
  $("dirty-banner").hidden = !dirty;
}
// 設定フォームの入力変更はすべて未保存扱いにする。
document.addEventListener("change", (e) => {
  if (e.target.id && e.target.id.startsWith("set-")) setDirty(true);
});

// 必須項目の不足をまとめて示し、最初の不足欄へフォーカスする。
function requireFields(fields) {
  const missing = [];
  for (const [id, label] of fields) {
    const el = $(id);
    const empty = !el.value.trim();
    el.classList.toggle("invalid", empty);
    if (empty) missing.push(label);
  }
  if (missing.length) {
    const first = fields.find(([id]) => !$(id).value.trim());
    if (first) $(first[0]).focus();
    throw new Error("未入力: " + missing.join("、"));
  }
}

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
          `<td><button data-ssh-edit="${esc(n)}">編集</button>` +
          `<button data-ssh-del="${esc(n)}">削除</button></td></tr>`;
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
          `<td><button data-gh-edit="${esc(n)}">編集</button>` +
          `<button data-gh-del="${esc(n)}">削除</button></td></tr>`;
      }).join("") + "</table>"
    : "<p>GitHubソース未登録</p>";
  document.querySelectorAll("[data-ssh-del]").forEach((b) => {
    b.onclick = () => {
      if (!confirm(`SSHターゲット「${b.dataset.sshDel}」を削除しますか？（保存で反映）`)) return;
      delete currentRemote.ssh_targets[b.dataset.sshDel];
      setDirty(true);
      renderSettings();
    };
  });
  document.querySelectorAll("[data-gh-del]").forEach((b) => {
    b.onclick = () => {
      if (!confirm(`GitHubソース「${b.dataset.ghDel}」を削除しますか？（保存で反映）`)) return;
      delete currentRemote.github_sources[b.dataset.ghDel];
      setDirty(true);
      renderSettings();
    };
  });
  // 編集: 登録済みの値をフォームへ戻し、書き換えて「一覧へ追加」で上書きする。
  // 名前を変えた場合は別名として追加されるため、旧名は削除で消す。
  document.querySelectorAll("[data-ssh-edit]").forEach((b) => {
    b.onclick = () => {
      const n = b.dataset.sshEdit, t = currentRemote.ssh_targets[n] || {};
      $("set-ssh-name").value = n;
      $("set-ssh-host").value = t.host || "";
      $("set-ssh-port").value = t.port || 22;
      $("set-ssh-user").value = t.user || "";
      $("set-ssh-key").value = t.key_file || "";
      $("set-ssh-root").value = t.project_root || "";
      $("set-ssh-retention").value = t.worktree_retention_days ?? "";
      $("set-ssh-allowed").checked = !!t.allowed;
      $("set-ssh-profiles").value = JSON.stringify(t.test_profiles || {});
      $("set-ssh-add").textContent = `ターゲット「${n}」を更新（一覧へ反映）`;
      $("ssh-step1").scrollIntoView({ behavior: "smooth" });
      show("settings-result",
        `「${n}」を編集中です。書き換えて更新ボタン→手順2で保存してください。`);
    };
  });
  document.querySelectorAll("[data-gh-edit]").forEach((b) => {
    b.onclick = () => {
      const n = b.dataset.ghEdit, g = currentRemote.github_sources[n] || {};
      $("set-gh-name").value = n;
      $("set-gh-repo").value = g.repository_root || "";
      $("set-gh-worktree").value = g.worktree_root || "";
      $("set-gh-branch").value = g.branch || "";
      $("set-gh-base-branch").value = g.base_branch || "main";
      $("set-gh-remote").value = g.remote || "origin";
      $("set-gh-repo-slug").value = g.github_repo || "";
      $("set-gh-write").checked = !!g.allow_github_write;
      $("set-gh-profiles").value = JSON.stringify(g.test_profiles || {});
      $("set-gh-add").textContent = `ソース「${n}」を更新（一覧へ反映）`;
      $("gh-step1").scrollIntoView({ behavior: "smooth" });
      show("settings-result",
        `「${n}」を編集中です。書き換えて更新ボタン→手順2で保存してください。`);
    };
  });
  $("settings-body").textContent =
    "現在の設定を読み込み済み。変更は「設定を保存」で反映されます。";
  updateStepBadges();
}

function renderSettingsAgents(agents) {
  $("settings-agents").innerHTML = agents.length
    ? "<table><tr><th>ID</th><th>名前</th><th>状態</th><th></th></tr>" +
      agents.map((a) => `<tr><td>${esc(a.agent_id)}</td><td>${esc(a.name)}</td>` +
        `<td>${a.revoked_at ? "失効済み" : "有効"}</td>` +
        `<td><button data-agent-edit="${esc(a.agent_id)}" data-agent-name="${esc(a.name)}">名前を変更</button>` +
        `${a.revoked_at ? "" : `<button data-revoke="${esc(a.agent_id)}">失効</button>`}</td></tr>`
      ).join("") + "</table>"
    : "<p>登録エージェントなし</p>";
  // 名前は表示用の呼び名。変更しても対象PC側の設定・トークンはそのまま使える。
  document.querySelectorAll("[data-agent-edit]").forEach((b) => {
    b.onclick = async () => {
      const name = prompt("新しい登録名", b.dataset.agentName || "");
      if (name === null || !name.trim() || name.trim() === b.dataset.agentName) return;
      try {
        show("settings-result", await post(
          "/api/v1/remote/agents/" + b.dataset.agentEdit + "/rename",
          { name: name.trim(), confirm: true }));
        loadSettings();
        loadStatus().catch(() => {});
      } catch (e) { showError("settings-result", e); }
    };
  });
  document.querySelectorAll("[data-revoke]").forEach((b) => {
    b.onclick = async () => {
      if (!confirm(`エージェント ${b.dataset.revoke} を失効しますか？`)) return;
      try {
        show("settings-result", await post(
          "/api/v1/remote/agents/" + b.dataset.revoke + "/revoke", { confirm: true }));
        loadSettings();
      } catch (e) { showError("settings-result", e); }
    };
  });
}

async function loadSettings() {
  try {
    const data = await api("/api/v1/remote/settings");
    currentRemote = data.remote;
    renderSettings();
    renderSettingsAgents(data.agents || []);
    setDirty(false);
  } catch (e) {
    // 権限が無い場合は設定APIが403になる。次にやることを明示する。
    $("settings-body").textContent =
      "設定を表示できません（" + String(e) + "）。次にやること: " +
      nextAction(String(e));
  }
}

$("set-ssh-add").onclick = () => {
  try {
    if (!currentRemote) throw new Error("設定が読み込めていません。再読み込みしてください");
    requireFields([["set-ssh-name", "名前"], ["set-ssh-host", "ホスト"],
      ["set-ssh-user", "ユーザー"], ["set-ssh-key", "鍵ファイルパス"],
      ["set-ssh-root", "プロジェクトルート"]]);
    const name = $("set-ssh-name").value.trim();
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
    setDirty(true);
    renderSettings();
    $("set-ssh-add").textContent = "ターゲットを一覧へ追加";
    show("settings-result",
      `ターゲット ${name} を一覧へ反映しました。次にやること: 手順2で「SSH方式を有効化」にチェックを入れて「設定を保存」を押してください。`);
  } catch (e) { showError("settings-result", e); }
};

$("set-gh-add").onclick = () => {
  try {
    if (!currentRemote) throw new Error("設定が読み込めていません。再読み込みしてください");
    requireFields([["set-gh-name", "名前"], ["set-gh-repo", "リポジトリルート"],
      ["set-gh-worktree", "worktreeルート"], ["set-gh-branch", "固定作業ブランチ"]]);
    const name = $("set-gh-name").value.trim();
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
    setDirty(true);
    renderSettings();
    $("set-gh-add").textContent = "ソースを一覧へ追加";
    show("settings-result",
      `ソース ${name} を一覧へ反映しました。次にやること: 手順2で「GitHub方式を有効化」にチェックを入れて「設定を保存」を押してください。`);
  } catch (e) { showError("settings-result", e); }
};

// サーバーURLの初期値はこの画面のオリジン（対象PCから届くURLへ編集可能）。
if (!$("set-agent-server-url").value) {
  $("set-agent-server-url").value = location.origin;
}

$("set-agent-register").onclick = async () => {
  const name = $("set-agent-name").value.trim();
  if (!name) { showError("settings-result", new Error("登録名が未入力です")); return; }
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
      showError("settings-result", new Error("作業ルート/テストプロファイルのJSONが不正です: " + String(e)));
      return;
    }
    if (!bundle.server_url) {
      showError("settings-result", new Error("サーバーURLが未入力です")); return;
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
    loadStatus().catch(() => {});
  } catch (e) { showError("settings-result", e); }
};

async function saveSettings() {
  if (!currentRemote) { showError("settings-result", new Error("設定が読み込めていません")); return; }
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
      `保存しました（${r.saved_to}、バックアップ: ${r.backup || "なし"}）。` +
      "次にやること: 各方式の手順3で接続確認を実行してください。");
    currentRemote = r.remote;
    renderSettings();
    setDirty(false);
    loadStatus().catch(() => {});
  } catch (e) { showError("settings-result", e); }
}
document.querySelectorAll(".settings-save-btn").forEach((b) => {
  b.onclick = saveSettings;
});

loadSettings();
