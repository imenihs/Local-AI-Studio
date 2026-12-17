// remote設定（SSH/エージェント/GitHub）の管理画面。
// 設定変更APIはサーバー側で許可ネットワーク直接アクセス、または admin ログイン時のみ許可される。
// 保存前には内容確認ダイアログを出し、confirm=true の場合だけ送る。
"use strict";

let currentRemote = null;

// 未保存変更の表示。「一覧へ追加」しただけでは保存されないため、
// 保存が済むまで上部バナーで明示する。
let settingsDirty = false;
let savingSettings = false;
let discardingSettings = false;
// エージェント登録の実行中。登録・名前変更・失効と設定保存・破棄を
// 重ねると、完了後の再読込や結果表示が互いを上書きするため相互に止める（タスクAK）。
let registeringAgent = false;
let configEditable = false;
const pendingEditors = new Set();
// 編集欄への移動は、動きを減らす設定では滑らかなスクロールにしない。
function editorScrollBehavior() {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ? "auto" : "smooth";
}
// 名前変更・失効の実行中エージェント。一覧を再描画しても同じ
// エージェントのボタンが再有効化されて二重に送られないようにする（タスクAI）。
const busyAgents = new Set();
function refreshDirty() {
  $("dirty-banner").hidden = !settingsDirty && !pendingEditors.size;
  $("dirty-message").textContent = pendingEditors.size
    ? "登録・編集フォームに未反映の入力があります。先に一覧へ反映するか、入力を取り消してください。"
    : "未保存の設定変更があります。「設定を保存」でSSH・エージェント・GitHub・共通設定をまとめて保存します（資源割当・バックアップ設定は対象外）。";
  $("settings-save").disabled = !configEditable || savingSettings || discardingSettings || registeringAgent || busyAgents.size > 0 || !settingsDirty || pendingEditors.size > 0;
  $("settings-discard").disabled = savingSettings || discardingSettings || registeringAgent || busyAgents.size > 0 || (!settingsDirty && !pendingEditors.size);
  // 押せない理由を title で示す。従来は未反映の編集入力や操作中で
  // 保存が止まっても、保存範囲の説明文だけが残っていた（タスクAS）。
  const busyReason = savingSettings ? "設定を保存中です"
    : discardingSettings ? "未保存の変更を破棄中です"
    : registeringAgent ? "エージェントを登録中です"
    : busyAgents.size > 0 ? "エージェントを操作中です" : null;
  $("settings-save").title = busyReason
    || (!configEditable ? "現在の権限では設定を変更できません"
      : pendingEditors.size > 0
        ? "登録・編集フォームの入力を先に一覧へ反映するか、入力を取り消してください"
        : !settingsDirty ? "未保存の設定変更はありません"
        : "SSH・エージェント・GitHub・共通設定をまとめて保存します。資源割当・バックアップ設定は対象外です");
  $("settings-discard").title = busyReason
    || ((!settingsDirty && !pendingEditors.size)
      ? "破棄する未保存の変更はありません"
      : "保存していない設定変更と編集入力を破棄します");
  // 登録・編集フォームの保存・登録・行追加・入力取消も、保存・破棄・
  // 登録・名前変更／失効の実行中と権限なしでは理由付きで止める。
  // 従来は名前変更・失効中でも押せる見た目で、登録ボタンは無反応、
  // 保存ボタンは押してからエラーになっていた（タスクAU）。
  const editorReason = busyReason
    || (!configEditable ? "現在の権限では設定を変更できません" : null);
  document.querySelectorAll(
    "#set-ssh-add,#set-gh-add,#set-agent-register,"
    + "[data-profile-add],[data-discard-editor],#agent-workspace-add,"
    + ".profile-row button,.workspace-row button"
  ).forEach((b) => {
    b.disabled = !!editorReason;
    b.title = editorReason || b.dataset.enabledTitle || "";
  });
  // 一覧行の編集・削除・名前変更・失効も同じ理由でそろえる。従来は
  // 再描画時に無効化されるだけで理由が無く、操作開始時は押せる
  // 見た目のままハンドラ側で無反応になっていた（タスクAY）。
  document.querySelectorAll(
    "[data-ssh-edit],[data-ssh-del],[data-gh-edit],[data-gh-del],"
    + "[data-agent-edit],[data-revoke]"
  ).forEach((b) => {
    b.disabled = !!busyReason;
    b.title = busyReason || b.getAttribute("aria-label") || "";
  });
}
function setDirty(dirty) {
  settingsDirty = dirty; refreshDirty();
}
function setConfigEditable(value) {
  configEditable = value;
  document.querySelectorAll("[data-config-only]").forEach(el => { el.hidden = !value; });
  $("settings-agents").hidden = !value;
  $("agents").hidden = value;
  $("common-readonly").hidden = value;
  if (!value) {
    $("ssh-target-list").textContent = lastStatus ? (lastStatus.ssh_targets.join("、") || "登録なし。現在の権限では登録できません。設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセスか、adminロールでのログインが必要です。") : "取得中…";
    $("github-source-list").textContent = lastStatus ? (lastStatus.github_sources.join("、") || "登録なし。現在の権限では登録できません。設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセスか、adminロールでのログインが必要です。") : "取得中…";
  } else if (currentRemote) renderSettings(false);
  refreshDirty();
}
setConfigEditable(false);
function editorChanged(e) {
  const el = e.target;
  // 検証で止めた欄は、入力し直したら赤枠と aria-invalid を解く。
  // 残すと直した後もエラー表示のままに見える（タスクAZ）。
  if (el.classList && el.classList.contains("invalid") &&
      el.value && el.value.trim()) {
    el.classList.remove("invalid");
    el.removeAttribute("aria-invalid");
  }
  // テストプロファイル行の入力欄にはidが無いため、編集フォーム内かどうかで判定する。
  const editor = el.closest("#ssh-editor, #gh-editor");
  if (editor) { pendingEditors.add(editor.id); refreshDirty(); }
  else if (el.id && el.id.startsWith("set-") && !el.closest("#agent-editor")) setDirty(true);
}
document.addEventListener("input", editorChanged);
document.addEventListener("change", editorChanged);
window.addEventListener("beforeunload", e => {
  if (settingsDirty || pendingEditors.size || grantDirty) { e.preventDefault(); e.returnValue = ""; }
});
function resetEditor(kind) {
  const editor = $(kind + "-editor");
  editor.querySelectorAll("input,textarea").forEach(el => {
    if (el.type === "checkbox") el.checked = el.defaultChecked;
    else el.value = el.defaultValue;
    el.readOnly = false;
    el.classList.remove("invalid");
    el.removeAttribute("aria-invalid");
  });
  // テストプロファイル行は動的生成のため、空の1行へ戻す。
  renderProfileRows("set-" + kind + "-profile-rows", {});
  pendingEditors.delete(editor.id);
  // 編集終了時は見出しと保存ボタンの文言を新規登録時の表示へ戻す。
  const labels = {
    ssh: ["ssh-editor-summary", "＋ SSH接続先を登録・編集", "set-ssh-add", "この接続先を保存（設定全体）"],
    gh: ["gh-editor-summary", "＋ GitHubソースを登録・編集", "set-gh-add", "このソースを保存（設定全体）"],
  };
  const [summaryId, summaryText, addId, addText] = labels[kind];
  $(summaryId).textContent = summaryText;
  $(addId).textContent = addText;
  editor.open = false;
  refreshDirty();
}
document.querySelectorAll("[data-discard-editor]").forEach(b => {
  b.onclick = () => {
    const kind = b.dataset.discardEditor;
    resetEditor(kind);
    // 閉じたフォーム内にフォーカスを残さず、一覧側の見出しへ戻す。
    $(kind + "-editor-summary").focus();
  };
});

// 検証で止めた欄は赤枠と aria-invalid で示し、フォーカスを移す。
// 入力し直すと editorChanged が解除する（タスクAZ）。
function markFieldInvalid(el) {
  el.classList.add("invalid");
  el.setAttribute("aria-invalid", "true");
  el.focus();
}
// 必須項目の不足をまとめて示し、最初の不足欄へフォーカスする。
function requireFields(fields) {
  const missing = [];
  for (const [id, label] of fields) {
    const el = $(id);
    const empty = !el.value.trim();
    el.classList.toggle("invalid", empty);
    if (empty) {
      el.setAttribute("aria-invalid", "true");
      missing.push(label);
    } else el.removeAttribute("aria-invalid");
  }
  if (missing.length) {
    const first = fields.find(([id]) => !$(id).value.trim());
    if (first) $(first[0]).focus();
    throw new Error("未入力: " + missing.join("、"));
  }
}
// 数値欄は範囲外・非整数を送信前に止める。Number() の NaN は
// JSON では null になり、サーバーの汎用エラーで原因が分からなく
// なっていた（タスクAZ）。空欄で既定値を使う欄だけ fallback を渡す。
function requireIntField(id, label, min, max, fallback) {
  const raw = $(id).value.trim();
  if (!raw && fallback != null) return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < min || value > max) {
    markFieldInvalid($(id));
    throw new Error(label + "は" + min + "〜" + max +
      "の整数で入力してください（現在: " + (raw || "空欄") + "）");
  }
  $(id).classList.remove("invalid");
  $(id).removeAttribute("aria-invalid");
  return value;
}

// 設定応答が壊れていると currentRemote を壊れた値で置き換え、
// renderSettings の生の英語エラーや「登録なし」誤表示になった。
// 代入・描画前に形を検証する（タスクBV）。
function isPlainObject(v) {
  return !!v && typeof v === "object" && !Array.isArray(v);
}
function validRemoteConfig(r) {
  const groupOk = (g) => isPlainObject(g) &&
    Object.values(g).every((v) => isPlainObject(v));
  return isPlainObject(r) && groupOk(r.ssh_targets) &&
    groupOk(r.github_sources) &&
    (r.agent == null || isPlainObject(r.agent));
}
function validSettingsResponse(data) {
  return isPlainObject(data) && validRemoteConfig(data.remote) &&
    Array.isArray(data.agents) && data.agents.every((a) =>
      isPlainObject(a) && typeof a.name === "string" &&
      typeof a.agent_id === "string");
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// テストプロファイルはJSONを書かせず、プロファイル名＋コマンド行の入力欄で編集し、
// 送信直前だけ既存形式 {名前: {commands: [[argv...]]}} へ変換する。
function formatCommandLine(argv) {
  return (argv || []).map((arg) => {
    const text = String(arg);
    return /[\s"]/.test(text)
      ? '"' + text.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"'
      : text;
  }).join(" ");
}
function parseCommandLine(line) {
  const argv = [];
  let current = "", quote = null, started = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (quote) {
      if (ch === quote) quote = null;
      else if (ch === "\\" && quote === '"' && i + 1 < line.length) current += line[++i];
      else current += ch;
    } else if (ch === '"' || ch === "'") { quote = ch; started = true; }
    else if (/\s/.test(ch)) {
      if (started || current) { argv.push(current); current = ""; started = false; }
    } else current += ch;
  }
  if (quote) throw new Error("コマンドの引用符が閉じていません: " + line);
  if (started || current) argv.push(current);
  return argv;
}
function markProfilePending(el) {
  const editor = el.closest("#ssh-editor, #gh-editor");
  if (editor) { pendingEditors.add(editor.id); refreshDirty(); }
}
function addProfileRow(containerId, name = "", commands = [],
                       focusName = false) {
  const row = document.createElement("div");
  row.className = "profile-row workspace-row";
  const nameLabel = document.createElement("label"), cmdLabel = document.createElement("label");
  nameLabel.textContent = "プロファイル名"; cmdLabel.textContent = "コマンド（1行に1つ）";
  const n = document.createElement("input"), c = document.createElement("textarea");
  n.value = name; n.placeholder = "default"; n.dataset.profileName = "";
  // 名前・コマンドは識別子のため、自動大文字化・自動修正・綴り検査を止める。
  for (const el of [n, c]) {
    el.setAttribute("autocapitalize", "off");
    el.setAttribute("autocorrect", "off"); el.spellcheck = false;
  }
  c.rows = 3; c.placeholder = "php -l index.php"; c.dataset.profileCommands = "";
  c.value = (commands || []).map(formatCommandLine).join("\n");
  nameLabel.append(n); cmdLabel.append(c);
  const remove = document.createElement("button");
  remove.type = "button"; remove.textContent = "削除";
  // 同じ削除ボタンが並ぶため対象名を読み上げ名と title に入れ、
  // 入力済みの行は確認なしに消さない。削除後は隣の行か追加ボタンへ
  // フォーカスを移す（タスクAQ）。
  const syncRemoveLabel = () => {
    const label = n.value.trim()
      ? `テストプロファイル「${n.value.trim()}」行を削除`
      : "テストプロファイル行を削除";
    remove.setAttribute("aria-label", label); remove.title = label;
    remove.dataset.enabledTitle = label;
  };
  n.addEventListener("input", syncRemoveLabel); syncRemoveLabel();
  remove.onclick = () => {
    if ((n.value.trim() || c.value.trim()) && !confirm(
        `テストプロファイル${n.value.trim() ? `「${n.value.trim()}」` : "行"}` +
        "を削除しますか？入力したプロファイル名とコマンドは消えます。")) return;
    const focusTarget =
      row.nextElementSibling?.querySelector("[data-profile-name]") ||
      row.previousElementSibling?.querySelector("[data-profile-name]") ||
      document.querySelector(`[data-profile-add="${containerId}"]`);
    markProfilePending(row); row.remove();
    if (focusTarget) focusTarget.focus();
  };
  row.append(nameLabel, cmdLabel, remove);
  $(containerId).append(row);
  if (focusName) n.focus();
}
function renderProfileRows(containerId, profiles) {
  const container = $(containerId);
  if (!container) return;
  container.replaceChildren();
  const entries = Object.entries(profiles || {});
  if (!entries.length) addProfileRow(containerId);
  for (const [name, profile] of entries) {
    addProfileRow(containerId, name, (profile && profile.commands) || []);
  }
}
function collectProfiles(containerId) {
  const result = Object.create(null);
  for (const row of $(containerId).querySelectorAll(".profile-row")) {
    const nameEl = row.querySelector("[data-profile-name]");
    const cmdEl = row.querySelector("[data-profile-commands]");
    const name = nameEl.value.trim();
    const lines = cmdEl.value
      .split("\n").map((line) => line.trim()).filter(Boolean);
    if (!name && !lines.length) continue;
    if (!name) {
      markFieldInvalid(nameEl);
      throw new Error("テストプロファイル名を入力してください");
    }
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)) {
      markFieldInvalid(nameEl);
      throw new Error("テストプロファイル名は英数字で開始し、英数字・.・_・-で64文字以内にしてください: " + name);
    }
    if (Object.hasOwn(result, name)) {
      markFieldInvalid(nameEl);
      throw new Error("テストプロファイル名が重複しています: " + name);
    }
    if (!lines.length) {
      markFieldInvalid(cmdEl);
      throw new Error("テストプロファイル「" + name + "」のコマンドを1行以上入力してください");
    }
    try {
      result[name] = { commands: lines.map(parseCommandLine) };
    } catch (e) { markFieldInvalid(cmdEl); throw e; }
  }
  return result;
}
document.querySelectorAll("[data-profile-add]").forEach((b) => {
  b.onclick = () => {
    markProfilePending(b); addProfileRow(b.dataset.profileAdd, "", [], true);
  };
});
renderProfileRows("set-agent-profile-rows", {});

function renderSettings(syncFields = true) {
  const r = currentRemote;
  if (syncFields) {
  $("set-allow-ssh").checked = !!r.allow_ssh;
  $("set-agent-enabled").checked = !!(r.agent && r.agent.enabled);
  $("set-agent-lease").value = (r.agent && r.agent.lease_seconds) || 120;
  $("set-allow-github").checked = !!r.allow_github_source;
  $("set-audit-retention").value = r.audit_retention_days || 14;
  $("set-worktree-retention").value = r.worktree_retention_days || 7;
  }
  const sshNames = Object.keys(r.ssh_targets || {});
  $("ssh-target-list").innerHTML = sshNames.length
    ? "<table><caption>登録済みSSH接続先</caption><tr><th scope=\"col\">名前</th><th scope=\"col\">接続先</th><th scope=\"col\">許可</th><th scope=\"col\">worktree保持</th><th scope=\"col\">操作</th></tr>" +
      sshNames.map((n) => {
        const t = r.ssh_targets[n];
        // 個別指定が無ければ全体設定（既定7日）が効くことを明示する。
        const retention = t.worktree_retention_days != null
          ? `${esc(t.worktree_retention_days)}日（個別）`
          : `${esc(r.worktree_retention_days || 7)}日（全体）`;
        return `<tr><td>${esc(n)}</td><td>${esc(t.user)}@${esc(t.host)}:${esc(t.port || 22)}</td>` +
          `<td>${t.allowed ? "許可" : "未許可"}</td><td>${retention}</td>` +
          `<td><button data-ssh-edit="${esc(n)}"${savingSettings || discardingSettings || registeringAgent || busyAgents.size ? " disabled" : ""} aria-label="SSH接続先「${esc(n)}」を編集">編集</button>` +
          `<button data-ssh-del="${esc(n)}"${savingSettings || discardingSettings || registeringAgent || busyAgents.size ? " disabled" : ""} aria-label="SSH接続先「${esc(n)}」を削除">削除</button></td></tr>`;
      }).join("") + "</table>"
    : "<p class=\"note\">SSH接続先はまだ登録されていません。下の「＋ SSH接続先を登録・編集」から登録し、「設定を保存」で確定してください。</p>";
  const ghNames = Object.keys(r.github_sources || {});
  $("github-source-list").innerHTML = ghNames.length
    ? "<table><caption>登録済みGitHubソース</caption><tr><th scope=\"col\">名前</th><th scope=\"col\">固定作業ブランチ</th><th scope=\"col\">基底</th><th scope=\"col\">書き込み</th><th scope=\"col\">操作</th></tr>" +
      ghNames.map((n) => {
        const g = r.github_sources[n];
        return `<tr><td>${esc(n)}</td><td>${esc(g.branch)}</td>` +
          `<td>${esc(g.base_branch || "main")}</td>` +
          `<td>${g.allow_github_write ? "許可" : "未許可"}</td>` +
          `<td><button data-gh-edit="${esc(n)}"${savingSettings || discardingSettings || registeringAgent || busyAgents.size ? " disabled" : ""} aria-label="GitHubソース「${esc(n)}」を編集">編集</button>` +
          `<button data-gh-del="${esc(n)}"${savingSettings || discardingSettings || registeringAgent || busyAgents.size ? " disabled" : ""} aria-label="GitHubソース「${esc(n)}」を削除">削除</button></td></tr>`;
      }).join("") + "</table>"
    : "<p class=\"note\">GitHubソースはまだ登録されていません。下の「＋ GitHubソースを登録・編集」から登録し、「設定を保存」で確定してください。</p>";
  // 削除対象化は再描画で押したボタン自体が消えるため、結果を
  // 読み上げ可能な結果欄へ出し、フォーカスも一覧近くの見出しへ
  // 移す（bodyへ落ちて現在位置を見失わない。タスクBP）。
  document.querySelectorAll("[data-ssh-del]").forEach((b) => {
    b.onclick = () => {
      if (b.disabled || savingSettings || discardingSettings || registeringAgent || busyAgents.size) return;
      if (!confirm(`SSH接続先「${b.dataset.sshDel}」を削除対象にしますか？まだ保存されていません。「設定を保存」で反映され、保存前なら「変更を破棄」で戻せます。`)) return;
      delete currentRemote.ssh_targets[b.dataset.sshDel];
      setDirty(true);
      renderSettings(false);
      show("settings-result",
        `SSH接続先「${b.dataset.sshDel}」を削除対象にしました。` +
        "まだ保存されていません。「設定を保存」で反映され、" +
        "保存前なら「変更を破棄」で戻せます。");
      $("ssh-editor-summary").focus();
    };
  });
  document.querySelectorAll("[data-gh-del]").forEach((b) => {
    b.onclick = () => {
      if (b.disabled || savingSettings || discardingSettings || registeringAgent || busyAgents.size) return;
      if (!confirm(`GitHubソース「${b.dataset.ghDel}」を削除対象にしますか？まだ保存されていません。「設定を保存」で反映され、保存前なら「変更を破棄」で戻せます。`)) return;
      delete currentRemote.github_sources[b.dataset.ghDel];
      setDirty(true);
      renderSettings(false);
      show("settings-result",
        `GitHubソース「${b.dataset.ghDel}」を削除対象にしました。` +
        "まだ保存されていません。「設定を保存」で反映され、" +
        "保存前なら「変更を破棄」で戻せます。");
      $("gh-editor-summary").focus();
    };
  });
  // 編集: 登録済みの値をフォームへ戻し、書き換えて「一覧へ追加」で上書きする。
  // 名前を変えた場合は別名として追加されるため、旧名は削除で消す。
  document.querySelectorAll("[data-ssh-edit]").forEach((b) => {
    b.onclick = () => {
      if (b.disabled || savingSettings || discardingSettings || registeringAgent || busyAgents.size) return;
      if (pendingEditors.has("ssh-editor") && !confirm("編集中の入力を取り消して別の接続先を編集しますか？")) return;
      resetEditor("ssh");
      $("ssh-editor").open = true;
      const n = b.dataset.sshEdit, t = currentRemote.ssh_targets[n] || {};
      $("set-ssh-name").value = n;
      $("set-ssh-name").readOnly = true;
      $("set-ssh-host").value = t.host || "";
      $("set-ssh-port").value = t.port || 22;
      $("set-ssh-user").value = t.user || "";
      $("set-ssh-key").value = t.key_file || "";
      $("set-ssh-root").value = t.project_root || "";
      $("set-ssh-retention").value = t.worktree_retention_days ?? "";
      $("set-ssh-allowed").checked = !!t.allowed;
      renderProfileRows("set-ssh-profile-rows", t.test_profiles || {});
      $("set-ssh-add").textContent = `ターゲット「${n}」を更新して保存（設定全体）`;
      $("ssh-editor-summary").textContent =
        `「${n}」を編集中（名前は変更できません。別名にする場合は新規登録して旧名を削除）`;
      $("ssh-step1").scrollIntoView({ behavior: editorScrollBehavior() });
      $("set-ssh-host").focus();
      show("settings-result",
        `「${n}」を編集中です。名前は変更できません。内容を変更して保存してください。`);
    };
  });
  document.querySelectorAll("[data-gh-edit]").forEach((b) => {
    b.onclick = () => {
      if (b.disabled || savingSettings || discardingSettings || registeringAgent || busyAgents.size) return;
      if (pendingEditors.has("gh-editor") && !confirm("編集中の入力を取り消して別のリポジトリを編集しますか？")) return;
      resetEditor("gh");
      $("gh-editor").open = true;
      const n = b.dataset.ghEdit, g = currentRemote.github_sources[n] || {};
      $("set-gh-name").value = n;
      $("set-gh-name").readOnly = true;
      $("set-gh-repo").value = g.repository_root || "";
      $("set-gh-worktree").value = g.worktree_root || "";
      $("set-gh-branch").value = g.branch || "";
      $("set-gh-base-branch").value = g.base_branch || "main";
      $("set-gh-remote").value = g.remote || "origin";
      $("set-gh-repo-slug").value = g.github_repo || "";
      $("set-gh-enabled").checked = g.enabled !== false;
      $("set-gh-check").checked = !!g.allow_check_execution;
      $("set-gh-write").checked = !!g.allow_github_write;
      renderProfileRows("set-gh-profile-rows", g.test_profiles || {});
      $("set-gh-add").textContent = `ソース「${n}」を更新して保存（設定全体）`;
      $("gh-editor-summary").textContent =
        `「${n}」を編集中（名前は変更できません。別名にする場合は新規登録して旧名を削除）`;
      $("gh-step1").scrollIntoView({ behavior: editorScrollBehavior() });
      $("set-gh-repo").focus();
      show("settings-result",
        `「${n}」を編集中です。名前は変更できません。内容を変更して保存してください。`);
    };
  });
  $("settings-body").textContent =
    "現在の設定を読み込み済み。変更は「設定を保存」で反映されます。";
  updateStepBadges();
  refreshDirty();
}

// 名前変更・失効の後は一覧を作り直す（失効では失効ボタン自体が消える）
// ため、押したボタンへフォーカスが戻らず body へ落ちていた。同じ
// エージェントの「名前を変更」ボタンへ移す（タスクBQ）。
function focusSettingsAgentButton(agentId) {
  const target = [...document.querySelectorAll("[data-agent-edit]")]
    .find((b) => b.dataset.agentEdit === agentId && !b.disabled);
  if (target) target.focus({ preventScroll: true });
}

function renderSettingsAgents(agents) {
  $("settings-agents").innerHTML = agents.length
    ? "<table><caption>登録済みエージェント</caption><tr><th scope=\"col\">名前 / ID</th><th scope=\"col\">接続状態</th><th scope=\"col\">最終通信</th><th scope=\"col\">管理</th></tr>" +
      agents.map((a) => `<tr><td>${esc(a.name)}<br><small class="note">${esc(a.agent_id)}</small></td>` +
        `<td>${esc(agentLabel(a))}</td><td>${esc(agentLastSeen(a))}</td>` +
        `<td><button data-agent-edit="${esc(a.agent_id)}" data-agent-name="${esc(a.name)}"${busyAgents.has(a.agent_id) || savingSettings || discardingSettings || registeringAgent ? " disabled" : ""} aria-label="エージェント「${esc(a.name)}」の名前を変更">名前を変更</button>` +
        `${a.revoked_at ? "" : `<button data-revoke="${esc(a.agent_id)}" data-agent-name="${esc(a.name)}"${busyAgents.has(a.agent_id) || savingSettings || discardingSettings || registeringAgent ? " disabled" : ""} aria-label="エージェント「${esc(a.name)}」を失効">失効</button>`}</td></tr>`
      ).join("") + "</table>"
    : "<p class=\"note\">登録エージェントはまだありません。下の「＋ 端末を登録・配置バンドルを発行」から登録してください。</p>";
  // 名前は表示用の呼び名。変更しても対象PC側の設定・トークンはそのまま使える。
  document.querySelectorAll("[data-agent-edit]").forEach((b) => {
    b.onclick = async () => {
      if (b.disabled || busyAgents.has(b.dataset.agentEdit) || savingSettings || discardingSettings || registeringAgent) return;
      const name = prompt("新しい登録名", b.dataset.agentName || "");
      if (name === null) return;
      // 空白・同名は取消と区別して理由を示す（無言で戻ると
      // 変更できたか分からない。タスクBA）。
      if (!name.trim()) { showError("settings-result", new Error(
        "エージェント名を入力してください（空白のみは使えません）。名前は変更されていません。")); return; }
      if (name.trim() === b.dataset.agentName) { show("settings-result",
        "同じ名前のため変更していません。"); return; }
      const hadFocus = document.activeElement === b;
      busyAgents.add(b.dataset.agentEdit);
      refreshDirty();
      b.disabled = true;
      try {
        show("settings-result", await post(
          "/api/v1/remote/agents/" + b.dataset.agentEdit + "/rename",
          { name: name.trim(), confirm: true }));
        // 変更成功後の一覧・状態再読込失敗を変更失敗と混同させない。
        try { await loadSettings(); await loadStatus(); }
        catch (_) { $("settings-result").textContent +=
          "\n\n名前は変更しましたが、状態表示を再読み込みできませんでした。「状態を更新」を押してください。"; }
      } catch (e) {
        // 接続切断時は変更だけ完了している可能性があるため、押し直す
        // 前に現在の名前を確認させる（タスクBO）。
        showError("settings-result", new Error(
          "エージェント「" + (b.dataset.agentName || "") +
          "」の名前を変更できませんでした: " + e.message +
          "。接続が切れた場合は変更済みの可能性があるため、押し直す前に" +
          "「状態を更新」で現在の名前を確認してください。変わっていなければ、" +
          "接続とadmin権限を確認してからもう一度変更してください。"));
      }
      finally {
        busyAgents.delete(b.dataset.agentEdit);
        refreshDirty();
        // 再読込で作り直した行は実行中として無効化されているため、
        // 現在の行を対象に戻す（タスクAJ）。
        document.querySelectorAll("[data-agent-edit],[data-revoke]").forEach((x) => {
          if ((x.dataset.agentEdit || x.dataset.revoke) === b.dataset.agentEdit &&
              !savingSettings && !discardingSettings && !registeringAgent &&
              !busyAgents.size) {
            x.disabled = false;
            x.title = x.getAttribute("aria-label") || "";
          }
        });
        if (!savingSettings && !discardingSettings && !registeringAgent &&
            !busyAgents.size) {
          b.disabled = false;
          b.title = b.getAttribute("aria-label") || "";
        }
        if (hadFocus) focusSettingsAgentButton(b.dataset.agentEdit);
      }
    };
  });
  document.querySelectorAll("[data-revoke]").forEach((b) => {
    b.onclick = async () => {
      if (b.disabled || busyAgents.has(b.dataset.revoke) || savingSettings || discardingSettings || registeringAgent) return;
      if (!confirm(`エージェント「${b.dataset.agentName || ""}」（${b.dataset.revoke}）を失効しますか？その端末は接続できなくなり、再び使うには再登録が必要です。`)) return;
      const hadFocus = document.activeElement === b;
      busyAgents.add(b.dataset.revoke);
      refreshDirty();
      b.disabled = true;
      try {
        show("settings-result", await post(
          "/api/v1/remote/agents/" + b.dataset.revoke + "/revoke", { confirm: true }));
        // 失効成功後の一覧・状態再読込失敗を失効失敗と混同させない
        // （押し直すと失効済みへの再実行になる）。
        try { await loadSettings(); await loadStatus(); }
        catch (_) { $("settings-result").textContent +=
          "\n\n失効は完了しましたが、状態表示を再読み込みできませんでした。「状態を更新」を押してください。"; }
      } catch (e) {
        // 接続切断時は失効だけ完了している可能性があるため、押し直す
        // 前に失効状態を確認させる（タスクBO）。
        showError("settings-result", new Error(
          "エージェント「" + (b.dataset.agentName || "") +
          "」を失効できませんでした: " + e.message +
          "。接続が切れた場合は失効済みの可能性があるため、押し直す前に" +
          "「状態を更新」で失効状態を確認してください。失効していなければ、" +
          "接続とadmin権限を確認してからもう一度失効してください。"));
      }
      finally {
        busyAgents.delete(b.dataset.revoke);
        refreshDirty();
        document.querySelectorAll("[data-agent-edit],[data-revoke]").forEach((x) => {
          if ((x.dataset.agentEdit || x.dataset.revoke) === b.dataset.revoke &&
              !savingSettings && !discardingSettings && !registeringAgent &&
              !busyAgents.size) {
            x.disabled = false;
            x.title = x.getAttribute("aria-label") || "";
          }
        });
        if (!savingSettings && !discardingSettings && !registeringAgent &&
            !busyAgents.size) {
          b.disabled = false;
          b.title = b.getAttribute("aria-label") || "";
        }
        if (hadFocus) focusSettingsAgentButton(b.dataset.revoke);
      }
    };
  });
  refreshDirty();
}

let settingsLoadTicket = 0;
async function loadSettings() {
  // 保存・破棄の実行中に再取得すると、古い設定で表示を上書きしたり、
  // 無効化した編集ボタンを作り直して再有効化したりするため、実行中は
  // 取得しない（保存・破棄側が完了後に表示をそろえる）。
  if (savingSettings || discardingSettings) return;
  const ticket = ++settingsLoadTicket;
  // 読込中は状態表示へ aria-busy を付け、古い表示を最新と誤認させない
  // （タスクBB）。後発の取得が始まっていたら、その表示は消さない。
  $("settings-body").setAttribute("aria-busy", "true");
  try {
    const data = await api("/api/v1/remote/settings");
    if (ticket !== settingsLoadTicket) return;
    if (!validSettingsResponse(data))
      throw new Error("設定の応答を読み取れませんでした");
    // 即時操作（端末名変更・失効・登録）後の再取得で、他方式の未保存入力を消さない。
    if (!settingsDirty && !pendingEditors.size) {
      currentRemote = data.remote;
      renderSettings();
      setDirty(false);
    }
    renderSettingsAgents(data.agents);
    setConfigEditable(true);
  } catch (e) {
    if (ticket !== settingsLoadTicket) return;
    setConfigEditable(false);
    // 権限が無い場合は設定APIが403になる。次にやることを明示する。
    $("settings-body").textContent =
      "設定を表示できません（" + String(e) + "）。次にやること: " +
      nextAction(String(e));
  } finally {
    if (ticket === settingsLoadTicket)
      $("settings-body").removeAttribute("aria-busy");
  }
}

$("set-ssh-add").onclick = async () => {
  try {
    if (!configEditable || savingSettings || discardingSettings || !currentRemote) throw new Error("設定が編集できません。状態を更新してください");
    if (registeringAgent || busyAgents.size) throw new Error("エージェント操作の実行中は設定を保存できません。完了してからもう一度押してください");
    requireFields([["set-ssh-name", "名前"], ["set-ssh-host", "ホスト"],
      ["set-ssh-user", "ユーザー"], ["set-ssh-key", "鍵ファイルパス"],
      ["set-ssh-root", "プロジェクトルート"]]);
    const name = $("set-ssh-name").value.trim();
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)) {
      markFieldInvalid($("set-ssh-name"));
      throw new Error("名前は英数字で開始し、英数字・.・_・-で64文字以内にしてください");
    }
    const port = requireIntField("set-ssh-port", "SSHポート", 1, 65535, 22);
    const retentionRaw = $("set-ssh-retention").value.trim();
    const retentionDays = retentionRaw === "" ? null :
      requireIntField("set-ssh-retention", "worktree保持日数", 1, 3650, null);
    if (!$("set-ssh-name").readOnly && Object.hasOwn(currentRemote.ssh_targets, name) && !confirm("同名の接続先を更新しますか？")) return;
    const target = {
      ...(Object.hasOwn(currentRemote.ssh_targets, name) ? currentRemote.ssh_targets[name] : {}),
      host: $("set-ssh-host").value.trim(),
      port,
      user: $("set-ssh-user").value.trim(),
      // バックスラッシュ区切りのまま保存すると \.ssh の \ が消える経路があったため、
      // Windowsでも有効な / 区切りへ正規化してから保存する（サーバー側でも同じ変換をする）。
      key_file: $("set-ssh-key").value.trim().replace(/\\/g, "/"),
      project_root: $("set-ssh-root").value.trim(),
      allowed: $("set-ssh-allowed").checked,
      test_profiles: collectProfiles("set-ssh-profile-rows"),
    };
    // 保持日数は空欄なら個別指定なし（全体設定が効く）。不正値は
    // サーバー側検証で明示エラーになり、部分保存はされない。
    if (retentionDays !== null) target.worktree_retention_days = retentionDays;
    else delete target.worktree_retention_days;
    currentRemote.ssh_targets[name] = target;
    setDirty(true);
    renderSettings(false);
    resetEditor("ssh");
    show("settings-result",
      `ターゲット ${name} を一覧へ反映しました。次にやること: 必要ならSSH方式を有効化し、上部の「設定を保存」で確定してください。`);
    await saveSettings();
  } catch (e) { showError("settings-result", e); }
};

$("set-gh-add").onclick = async () => {
  try {
    if (!configEditable || savingSettings || discardingSettings || !currentRemote) throw new Error("設定が編集できません。状態を更新してください");
    if (registeringAgent || busyAgents.size) throw new Error("エージェント操作の実行中は設定を保存できません。完了してからもう一度押してください");
    requireFields([["set-gh-name", "名前"], ["set-gh-repo", "リポジトリルート"],
      ["set-gh-worktree", "worktreeルート"], ["set-gh-branch", "固定作業ブランチ"]]);
    const name = $("set-gh-name").value.trim();
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)) {
      markFieldInvalid($("set-gh-name"));
      throw new Error("名前は英数字で開始し、英数字・.・_・-で64文字以内にしてください");
    }
    if (!$("set-gh-name").readOnly && Object.hasOwn(currentRemote.github_sources, name) && !confirm("同名のリポジトリを更新しますか？")) return;
    currentRemote.github_sources[name] = {
      ...(Object.hasOwn(currentRemote.github_sources, name) ? currentRemote.github_sources[name] : {}),
      repository_root: $("set-gh-repo").value.trim(),
      worktree_root: $("set-gh-worktree").value.trim(),
      // 作業ブランチはプロジェクト固定の1本（例 feat/work）。
      branch: $("set-gh-branch").value.trim(),
      base_branch: $("set-gh-base-branch").value.trim() || "main",
      remote: $("set-gh-remote").value.trim() || "origin",
      github_repo: $("set-gh-repo-slug").value.trim() || null,
      allow_github_write: $("set-gh-write").checked,
      enabled: $("set-gh-enabled").checked,
      allow_check_execution: $("set-gh-check").checked,
      test_profiles: collectProfiles("set-gh-profile-rows"),
    };
    setDirty(true);
    renderSettings(false);
    resetEditor("gh");
    show("settings-result",
      `ソース ${name} を一覧へ反映しました。次にやること: 必要ならGitHub方式を有効化し、上部の「設定を保存」で確定してください。`);
    await saveSettings();
  } catch (e) { showError("settings-result", e); }
};

// サーバーURLの初期値はこの画面のオリジン（対象PCから届くURLへ編集可能）。
if (!$("set-agent-server-url").value) {
  $("set-agent-server-url").value = location.origin + appBase.replace(/\/$/, "");
}

// 作業フォルダーは通常の入力欄で編集し、送信直前だけJSONに変換する。
function addAgentWorkspace(name = "", path = "", focusName = false) {
  const row = document.createElement("div");
  row.className = "workspace-row";
  const nameLabel = document.createElement("label"), pathLabel = document.createElement("label");
  nameLabel.textContent = "作業名"; pathLabel.textContent = "対象PC上の絶対パス";
  const n = document.createElement("input"), p = document.createElement("input");
  n.value = name; n.placeholder = "project"; n.dataset.workspaceName = "";
  p.value = path; p.placeholder = "C:/repos/project または /srv/project"; p.dataset.workspacePath = "";
  // 作業名・パスは識別子のため、自動大文字化・自動修正・綴り検査を止める。
  for (const el of [n, p]) {
    el.setAttribute("autocapitalize", "off");
    el.setAttribute("autocorrect", "off"); el.spellcheck = false;
  }
  nameLabel.append(n); pathLabel.append(p);
  const remove = document.createElement("button");
  remove.type = "button"; remove.textContent = "削除";
  // プロファイル行と同じく対象名入りの読み上げ名にし、入力済みの
  // 行は確認なしに消さず、削除後のフォーカス先を決める（タスクAQ）。
  // 初期表示の作業名 project だけの行は未入力として扱う。
  const syncRemoveLabel = () => {
    const label = n.value.trim()
      ? `作業フォルダー「${n.value.trim()}」行を削除`
      : "作業フォルダー行を削除";
    remove.setAttribute("aria-label", label); remove.title = label;
    remove.dataset.enabledTitle = label;
  };
  n.addEventListener("input", syncRemoveLabel); syncRemoveLabel();
  remove.onclick = () => {
    const entered = p.value.trim() ||
      (n.value.trim() && n.value.trim() !== "project");
    if (entered && !confirm(
        `作業フォルダー${n.value.trim() ? `「${n.value.trim()}」` : "行"}` +
        "を削除しますか？入力した作業名とパスは消えます。")) return;
    const focusTarget =
      row.nextElementSibling?.querySelector("[data-workspace-name]") ||
      row.previousElementSibling?.querySelector("[data-workspace-name]") ||
      $("agent-workspace-add");
    row.remove(); focusTarget.focus();
  };
  row.append(nameLabel, pathLabel, remove);
  $("agent-workspace-rows").append(row);
  if (focusName) n.focus();
}
function collectAgentWorkspaces() {
  const result = Object.create(null);
  const rows = $("agent-workspace-rows").querySelectorAll(".workspace-row");
  for (const row of rows) {
    const nameEl = row.querySelector("[data-workspace-name]");
    const pathEl = row.querySelector("[data-workspace-path]");
    const name = nameEl.value.trim();
    const path = pathEl.value.trim();
    if (!name || !path) {
      markFieldInvalid(!name ? nameEl : pathEl);
      throw new Error("作業名と対象PC上の絶対パスを入力してください");
    }
    // サーバー側バンドル検証と同じ規則（英数字開始・64文字以内）。
    // 従来は先頭の -・_ や65文字以上が通り、英語の汎用エラーで
    // 返されていた（タスクBG）。
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)) {
      markFieldInvalid(nameEl);
      throw new Error("作業名は英数字で始まる64文字以内" +
        "（英数字・.・-・_）で指定してください: " + name);
    }
    if (!/^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(path) ||
        path.split(/[\\/]/).includes("..")) {
      markFieldInvalid(pathEl);
      throw new Error("対象PC上の絶対パスを入力してください" +
        "（.. は使えません）: " + path);
    }
    if (Object.hasOwn(result, name)) {
      markFieldInvalid(nameEl);
      throw new Error("作業名が重複しています: " + name);
    }
    result[name] = path;
  }
  if (!Object.keys(result).length) throw new Error("作業フォルダーを1件以上登録してください");
  return result;
}
$("agent-workspace-add").onclick = () => addAgentWorkspace("", "", true);
addAgentWorkspace("project");
function updateAgentBundleFields() {
  $("agent-workspace-fields").hidden = !$("set-agent-bundle").checked;
}
$("set-agent-bundle").addEventListener("change", updateAgentBundleFields);
updateAgentBundleFields();

$("set-agent-register").onclick = async () => {
  if (!configEditable || savingSettings || discardingSettings || registeringAgent || busyAgents.size || $("set-agent-register").disabled) return;
  const name = $("set-agent-name").value.trim();
  if (!name) {
    markFieldInvalid($("set-agent-name"));
    showError("settings-result", new Error("エージェント登録名を入力してください"));
    return;
  }
  const wantBundle = $("set-agent-bundle").checked;
  let bundle = null;
  if (wantBundle) {
    try {
      bundle = {
        server_url: $("set-agent-server-url").value.trim(),
        workspaces: collectAgentWorkspaces(),
        test_profiles: collectProfiles("set-agent-profile-rows"),
      };
    } catch (e) {
      showError("settings-result", new Error("作業フォルダーまたはテスト設定を確認してください: " + e.message));
      return;
    }
    if (!bundle.server_url) {
      markFieldInvalid($("set-agent-server-url"));
      showError("settings-result",
        new Error("サーバーURLを入力してください（対象PCから届くURL）"));
      return;
    }
    // サーバー側と同じ規則（https必須、httpはループバックのみ）を
    // 登録確認の前に示し、英語の汎用エラーで返されないようにする。
    if (!/^https:\/\//.test(bundle.server_url) &&
        !/^http:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(\/|$)/
          .test(bundle.server_url)) {
      markFieldInvalid($("set-agent-server-url"));
      showError("settings-result", new Error(
        "サーバーURLは https:// で始まるURLにしてください" +
        "（http は localhost 等のループバックのみ）: " +
        bundle.server_url));
      return;
    }
  }
  if (!confirm(`エージェント「${name}」を登録し、トークンを発行しますか？` +
      (wantBundle ? "\n配置バンドルも同時に生成してダウンロードします。" : ""))) return;
  registeringAgent = true;
  refreshDirty();
  // 登録中は設定入力・編集・名前変更・失効も固定し、登録完了後の
  // 再読込で入力や結果表示が上書きされないようにする（タスクAK）。
  const restoreControls = freezeSettingsControls();
  let registered = null;
  try {
    const r = await post("/api/v1/remote/agents",
      bundle ? { name, confirm: true, bundle } : { name, confirm: true });
    registered = r;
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
    // 登録成功後の一覧・状態再読込失敗を登録失敗と混同させない
    // （押し直すと別のエージェントとトークンが発行される）。
    try { await loadSettings(); await loadStatus(); }
    catch (e) { show("settings-result",
      "エージェント「" + name + "」の登録は完了しましたが、一覧・状態表示を" +
      "再読み込みできませんでした: " + e.message +
      "。「状態を更新」を押してください。再登録は不要です。"); }
  } catch (e) {
    if (registered) showError("settings-result", new Error(
      "エージェント「" + name + "」の登録は完了しました（agent_id: " +
      registered.agent_id + "）が、トークン表示に失敗しました: " + e.message +
      "。再登録すると別のエージェントとトークンが発行されます。" +
      "まず「状態を更新」で登録済みか確認し、トークンを控えられていない" +
      "場合は失効してから再登録してください。"));
    else showError("settings-result", new Error(
      "エージェント「" + name + "」を登録できませんでした: " +
      e.message + "。接続が切れた場合は登録だけ完了している" +
      "可能性があるため、押し直す前に「状態を更新」で同名の" +
      "登録が無いか確認してください。登録済みでトークンを" +
      "控えられていない場合は、失効してから再登録してください。"));
  }
  finally {
    registeringAgent = false;
    restoreControls();
    restoreSettingsRowButtons();
    refreshDirty();
  }
};

// 設定保存・破棄の実行中は編集・削除・登録操作をまとめて止める。
// 実行中に操作できると、保存対象と表示が食い違ったり、破棄で入力が
// 黙って消えたりするため。戻り値は無効化前の状態への復元関数。
function freezeSettingsControls() {
  const controls = [...document.querySelectorAll("[data-config-only] input,[data-config-only] textarea,[data-config-only] button,[data-ssh-edit],[data-ssh-del],[data-gh-edit],[data-gh-del],[data-agent-edit],[data-revoke]")];
  const wasDisabled = controls.map(el => el.disabled);
  controls.forEach(el => { el.disabled = true; });
  return () => controls.forEach((el, i) => { el.disabled = wasDisabled[i]; });
}

// 保存・破棄中に再描画された行は実行中として無効化されているため、
// 完了時に現在の行を対象に戻す。実行中の名前変更・失効は除く（タスクAJ）。
// 登録・名前変更・失効中の再描画でもSSH／GitHubの編集・削除を
// 再有効化しない（タスクAL）。
function restoreSettingsRowButtons() {
  document.querySelectorAll(
    "[data-ssh-edit],[data-ssh-del],[data-gh-edit],[data-gh-del]"
  ).forEach((b) => {
    if (!registeringAgent && !busyAgents.size) b.disabled = false;
  });
  document.querySelectorAll("[data-agent-edit],[data-revoke]").forEach((b) => {
    if (!busyAgents.has(b.dataset.agentEdit || b.dataset.revoke) &&
        !registeringAgent)
      b.disabled = false;
  });
}

async function saveSettings() {
  if (savingSettings || discardingSettings || !configEditable) return;
  if (registeringAgent || busyAgents.size) { showError("settings-result", new Error("エージェント操作の実行中は設定を保存できません。完了してからもう一度押してください")); return; }
  if (pendingEditors.size) { showError("settings-result", new Error("登録・編集フォームの入力を先に一覧へ反映してください")); return; }
  if (!currentRemote) { showError("settings-result", new Error("設定が読み込めていません")); return; }
  // 数値欄の検証は currentRemote を書き換える前に済ませる。
  // 検証失敗でメモリ上の設定だけが壊れた値になるのを防ぐ。
  let leaseSeconds, auditDays, worktreeDays;
  try {
    leaseSeconds = requireIntField(
      "set-agent-lease", "エージェントのリース秒数", 10, 3600, 120);
    auditDays = requireIntField(
      "set-audit-retention", "監査ログ保持日数", 1, 3650, 14);
    worktreeDays = requireIntField(
      "set-worktree-retention", "worktree保持日数", 1, 3650, 7);
  } catch (e) { showError("settings-result", e); return; }
  currentRemote.allow_ssh = $("set-allow-ssh").checked;
  currentRemote.agent = {
    ...(currentRemote.agent || {}),
    enabled: $("set-agent-enabled").checked,
    lease_seconds: leaseSeconds,
  };
  currentRemote.allow_github_source = $("set-allow-github").checked;
  currentRemote.audit_retention_days = auditDays;
  currentRemote.worktree_retention_days = worktreeDays;
  // 変更前確認: 保存内容の要約を見せてから送る。
  const summary =
    `SSH: ${currentRemote.allow_ssh ? "有効" : "無効"} / ターゲット ${Object.keys(currentRemote.ssh_targets).join(", ") || "なし"}\n` +
    `エージェント: ${currentRemote.agent.enabled ? "有効" : "無効"}\n` +
    `GitHub: ${currentRemote.allow_github_source ? "有効" : "無効"} / ソース ${Object.keys(currentRemote.github_sources).join(", ") || "なし"}\n` +
    `保持期間: 監査ログ ${currentRemote.audit_retention_days}日 / worktree ${currentRemote.worktree_retention_days}日`;
  if (!confirm("以下の設定で保存しますか？\n\n" + summary)) return;
  savingSettings = true;
  // 保存開始前に始まった設定再取得の古い応答が、保存結果を上書き
  // しないよう無効化する。
  settingsLoadTicket++;
  refreshDirty();
  const restoreControls = freezeSettingsControls();
  // 保存中は結果欄へ進行中表示と aria-busy を出す。従来は前回の
  // 結果が残ったまま無効化だけされ、保存中か分からなかった（タスクBB）。
  $("settings-result").setAttribute("aria-busy", "true");
  show("settings-result", "設定を保存中です…");
  let savedMaybe = false;
  try {
    const r = await api("/api/v1/remote/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ remote: currentRemote, confirm: true }),
    });
    savedMaybe = true;
    if (!isPlainObject(r) || !validRemoteConfig(r.remote) ||
        typeof r.saved_to !== "string")
      throw new Error("設定保存の応答を読み取れませんでした");
    const savedText =
      `保存しました（${r.saved_to}、バックアップ: ${r.backup || "なし"}）。` +
      "次にやること: 各方式の手順3で接続確認を実行してください。";
    show("settings-result", savedText);
    currentRemote = r.remote;
    renderSettings();
    sshProbeTarget = agentProbeTarget = githubVerification = null;
    setDirty(false);
    // 保存成功後の状態再読込失敗で保存成功表示を上書きしない。
    // 追記は保存結果の表示が残っている場合だけにする。別の操作の
    // 結果表示へ古い保存の注意書きを混ぜないため。
    loadStatus().catch(() => { if ($("settings-result").textContent === savedText) $("settings-result").textContent +=
      "\n\n設定は保存しましたが、状態表示を再読み込みできませんでした。" +
      "「状態を更新」を押してください。再保存は不要です。"; });
  } catch (e) {
    // 生エラーだけでは未保存変更が残るか、保存済みか不明な場合に
    // 押し直してよいか分からない（タスクBL）。
    showError("settings-result", new Error(savedMaybe ?
      "設定の保存だけ完了している可能性があります: " + e.message +
      "。押し直す前に「状態を更新」で現在の設定を確認してください。" +
      "未保存の変更は画面に残っています。" :
      "設定を保存できませんでした: " + e.message +
      "。未保存の変更は画面に残っています。接続と保存権限を" +
      "確認して、「設定を保存」をもう一度押してください。" +
      "保存済みかどうか不明な場合は、先に「状態を更新」で" +
      "現在の設定を確認してください。"));
  }
  finally {
    $("settings-result").removeAttribute("aria-busy");
    savingSettings = false;
    restoreControls();
    restoreSettingsRowButtons();
    refreshDirty();
  }
}
$("settings-discard").onclick = async () => {
  if (savingSettings || discardingSettings || registeringAgent || busyAgents.size || $("settings-discard").disabled ||
      !confirm("保存していない設定変更と編集入力を破棄しますか？")) return;
  discardingSettings = true;
  // 破棄開始前に始まった設定再取得の古い応答が、破棄結果を上書き
  // しないよう無効化する。
  settingsLoadTicket++;
  refreshDirty();
  // 再取得中に編集・保存・登録を重ねると、入力が破棄で黙って消えたり
  // 保存と競合したりするため、設定操作をまとめて止める。
  const restoreControls = freezeSettingsControls();
  // 破棄・再読込中も結果欄へ進行中表示と aria-busy を出す（タスクBB）。
  $("settings-result").setAttribute("aria-busy", "true");
  show("settings-result", "未保存の変更を破棄し、保存済み設定を読み込み中です…");
  // 再取得が成功するまでは編集中の状態を捨てない。
  try {
    const data = await api("/api/v1/remote/settings");
    if (!validSettingsResponse(data))
      throw new Error("設定の応答を読み取れませんでした");
    currentRemote = data.remote;
    resetEditor("ssh"); resetEditor("gh");
    renderSettings(); renderSettingsAgents(data.agents);
    setDirty(false); setConfigEditable(true);
    show("settings-result", "未保存の変更を破棄し、保存済み設定を読み込みました。");
    // 破棄成功後の状態再読込失敗を破棄失敗と混同させない。
    try { await loadStatus(); }
    catch (_) { $("settings-result").textContent +=
      "\n\n破棄は完了しましたが、状態表示を再読み込みできませんでした。「状態を更新」を押してください。"; }
  } catch (e) { showError("settings-result", new Error(
      "未保存の変更を破棄できませんでした: " + e.message +
      "。編集内容はそのまま残っています。")); }
  finally {
    $("settings-result").removeAttribute("aria-busy");
    discardingSettings = false;
    restoreControls();
    restoreSettingsRowButtons();
    // 破棄完了後は未保存変更が無いため、無条件に再有効化せず、
    // 未保存状態からボタンの有効・無効を決め直す。
    refreshDirty();
  }
};
document.querySelectorAll(".settings-save-btn").forEach((b) => {
  b.onclick = saveSettings;
});

// 資源割当（管理UI）。新規付与は初回帰属確認を明示してからPUTする。
let grantState = null;
// 資源割当は上部の「設定を保存」の対象外で別保存のため、未保存表示と
// 二重送信防止を割当側でも持つ（チェック変更だけでは保存されない）。
let grantDirty = false;
let savingGrants = false;
let loadingGrants = false;
function refreshGrantDirty() {
  $("grant-dirty").hidden = !grantDirty;
  // 保存・再読込中は対象ユーザーと選択も固定する。途中で切り替えると
  // 別ユーザーへ割当を保存しかねないため、ボタンだけ止めない。
  const busy = savingGrants || loadingGrants;
  // 対象ユーザーがいない・未読込のときは、押しても無反応にせず無効化し、
  // 理由を title で示す（タスクAR）。
  $("grant-save").disabled = busy || !currentGrantUser();
  $("grant-save").title = savingGrants ? "資源割当を保存中です"
    : loadingGrants ? "資源割当を読み込み中です"
    : !currentGrantUser()
      ? "対象ユーザーを読み込むと使えます（上部の「設定を保存」とは別に、資源割当だけを保存します）"
      : "上部の「設定を保存」とは別に、資源割当だけを保存します";
  $("grant-reload").disabled = busy;
  $("grant-reload").title = busy ? "資源割当を処理中です" : "資源割当を再読み込み";
  $("grant-user").disabled = busy;
  document.querySelectorAll("[data-grant-resource]").forEach(
    (el) => { el.disabled = busy; });
}
function setGrantDirty(dirty) { grantDirty = dirty; refreshGrantDirty(); }
// 成功時は null、失敗時はエラーを返す。呼び出し側が「操作成功後の
// 再読込失敗」と「操作自体の失敗」を区別できるようにするため、
// ここでは表示しない。
async function loadGrants() {
  if (loadingGrants) return null;
  loadingGrants = true; refreshGrantDirty();
  $("grant-resources").setAttribute("aria-busy", "true");
  try {
    const data = await api("/api/v1/admin/resource-grants");
    // 応答が壊れていると grantState だけ壊れた値で置き換わり、
    // 生の英語エラーと「前回分」誤案内になった。代入前に
    // 検証して表示中の割当を残す（タスクBW）。
    if (!data || typeof data !== "object"
        || !Array.isArray(data.users)
        || data.users.some(u => !u || typeof u.username !== "string"
            || typeof u.user_id !== "string"
            || typeof u.role !== "string"
            || typeof u.disabled !== "boolean"
            || !Array.isArray(u.workspaces)
            || u.workspaces.some(w => typeof w !== "string")
            || !Number.isFinite(u.revision))
        || !Array.isArray(data.available)
        || data.available.some(w => typeof w !== "string")
        || !Array.isArray(data.diagnostics)
        || data.diagnostics.some(d => !d
            || typeof d.workspace !== "string"
            || typeof d.state !== "string"))
      throw new Error("資源割当の応答を読み取れませんでした");
    grantState = data;
    fillSelect("grant-user", grantState.users.map(u =>
      [u.user_id, `${u.username} (${u.role}${u.disabled ? "/無効" : ""})`]));
    renderGrants();
    return null;
  } catch (e) { return e; }
  finally {
    loadingGrants = false; refreshGrantDirty();
    $("grant-resources").removeAttribute("aria-busy");
  }
}
// 再読込でサーバー状態へ戻した後、保存しようとした選択を復元する。
function restoreGrantSelection(wanted) {
  document.querySelectorAll("[data-grant-resource]").forEach((el) => {
    el.checked = wanted.includes(el.value);
  });
  setGrantDirty(true);
}
function currentGrantUser() {
  return grantState?.users.find(u => u.user_id === $("grant-user").value);
}
function renderGrants() {
  setGrantDirty(false);
  const user = currentGrantUser();
  if (user) $("grant-user").dataset.currentName = user.username;
  const box = $("grant-resources");
  if (!user) {
    box.textContent = "対象ユーザーがいません。ユーザーを登録してから" +
      "「再読み込み」を押してください。";
    $("grant-diagnostics").textContent = "";
    refreshGrantDirty();
    return;
  }
  box.replaceChildren(...grantState.available.map(name => {
    const label = document.createElement("label");
    label.className = "check";
    const input = document.createElement("input");
    input.type = "checkbox"; input.value = name;
    input.checked = user.workspaces.includes(name);
    input.dataset.grantResource = name;
    label.append(input, document.createTextNode(" " + name));
    return label;
  }));
  $("grant-diagnostics").textContent =
    "revision " + user.revision + " / 診断: " +
    (grantState.diagnostics.map(d => `${d.workspace}:${d.state}`).join("、") || "なし") +
    " / 実行可否: " + (user.workspaces.length ? "割当済み資源のみ可（実行前確認・資源上限あり）" : "不可（割当なし）");
}
$("grant-resources").addEventListener("change", () => setGrantDirty(true));
$("grant-user").onchange = () => {
  // 未保存の割当変更を黙って捨てて別ユーザーの表示へ切り替えない。
  if (grantDirty && !confirm("未保存の割当変更があります。保存せずにユーザーを切り替えますか？変更は破棄されます。")) {
    $("grant-user").value = grantState.users.find(u =>
      [...document.querySelectorAll("[data-grant-resource]")].length &&
      u.username === $("grant-user").dataset.currentName)?.user_id
      || $("grant-user").value;
    return;
  }
  $("grant-user").dataset.currentName = currentGrantUser()?.username || "";
  renderGrants();
};
$("grant-reload").onclick = async () => {
  if (savingGrants || loadingGrants) return;
  // 未保存の割当変更を黙って捨てて再読込しない。
  if (grantDirty && !confirm("未保存の割当変更があります。再読み込みすると変更は破棄されます。続けますか？")) return;
  const e = await loadGrants();
  if (e) showError("grant-result", new Error(
    "資源割当を再読み込みできませんでした: " + e.message + "。" +
    (grantState
      ? "表示中の割当は前回読み込んだままで、最新とは限りません。"
      : "割当はまだ表示できていません。") +
    (grantDirty ? "未保存の選択は残っています。" : "") +
    "個別管理者（admin）のログインと接続を確認して、" +
    "「再読み込み」をもう一度押してください。"));
};
$("grant-save").onclick = async () => {
  if (savingGrants || loadingGrants) return;
  const user = currentGrantUser();
  if (!user) {
    show("grant-result", "対象ユーザーがいないため、割当は保存していません。" +
      "ユーザーを登録してから「再読み込み」を押してください。");
    return;
  }
  const wanted = [...document.querySelectorAll("[data-grant-resource]:checked")]
    .map(el => el.value);
  if (!confirm(`${user.username} の割当を [${wanted.join(", ") || "なし"}] にしますか？\n付けた資源は本人が実行前確認のうえ資源上限の範囲で実行できるようになり、外した資源は実行できなくなります。`)) return;
  savingGrants = true; refreshGrantDirty();
  try {
    // 新規付与分だけ初回帰属確認（発行→明示確定）を先に行う。
    for (const name of wanted.filter(n => !user.workspaces.includes(n))) {
      if (!confirm(`資源 ${name} の内容帰属を ${user.username} として確認しますか？`)) {
        // 途中まで帰属確認済みでも割当自体は未保存であることを示し、
        // 再読込で消えた選択を戻してから止める。
        restoreGrantSelection(wanted);
        show("grant-result",
          "帰属確認を中止したため、割当は保存していません。" +
          "確認済みの資源があっても割当には反映されていません。" +
          "選択は復元しました。内容を確認して保存し直してください。");
        return;
      }
      const issued = await post("/api/v1/admin/resource-grants/confirmations",
        { user_id: user.user_id, workspace: name });
      if (!issued || typeof issued.confirmation_id !== "string"
          || !issued.confirmation_id)
        throw new Error("帰属確認の応答を読み取れませんでした。" +
          "確認だけ完了している場合でも割当はまだ保存して" +
          "いません。「再読み込み」で状態を確認してください");
      await post("/api/v1/admin/resource-grants/confirmations/" +
        encodeURIComponent(issued.confirmation_id) + "/confirm",
        { confirm: true });
      const reloadError = await loadGrants();
      if (reloadError) throw new Error(
        "資源「" + name + "」の帰属確認は完了しましたが、割当状態を" +
        "再読み込みできませんでした: " + reloadError.message +
        "。割当自体はまだ保存していません。");
    }
    const fresh = currentGrantUser();
    const r = await api("/api/v1/admin/resource-grants/" +
      encodeURIComponent(fresh.user_id), {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ local_workspace_ids: wanted,
        expected_revision: fresh.revision, confirm: true }),
    });
    const savedBroken = !r || !Number.isFinite(r.revision);
    if (savedBroken)
      show("grant-result", "資源割当保存の応答を読み取れませんでした。" +
        "保存だけ完了している可能性があるため、再保存する前に" +
        "表示を再読み込みして確認します。");
    else
      show("grant-result", `保存しました。revision ${r.revision}。割当済み資源は本人が実行前確認のうえ実行できます。`);
    // 保存成功後の再読込失敗を保存失敗と混同させない（再保存不要）。
    const reloadError = await loadGrants();
    if (reloadError) {
      setGrantDirty(false);
      $("grant-result").textContent +=
        (savedBroken
          ? "\n\n割当表示も再読み込みできませんでした: "
          : "\n\n保存は完了しましたが、割当表示を再読み込みできませんでした: ") +
        reloadError.message +
        "。「再読み込み」を押して確認してください。再保存は不要です。";
    }
  } catch (e) {
    showError("grant-result", new Error(
      "ユーザー「" + user.username + "」の資源割当 [" +
      (wanted.join(", ") || "なし") + "] の保存完了を確認" +
      "できませんでした: " + e.message +
      "。帰属確認だけ完了している場合でも、割当の保存完了とは" +
      "限りません。個別管理者（admin）のログインと接続を確認" +
      "してください。"));
    const reloadError = await loadGrants();
    if (reloadError) $("grant-result").textContent +=
      "\n\n割当表示の再読み込みもできませんでした: " +
      reloadError.message + "。表示中の選択はそのままです。";
    else {
      restoreGrantSelection(wanted);
      $("grant-result").textContent +=
        "\n\n表示を最新状態へ戻し、保存しようとした選択を復元しました。" +
        "内容を確認して保存し直してください。";
    }
  }
  finally { savingGrants = false; refreshGrantDirty(); }
};
loadGrants().then((e) => {
  if (!e) return;
  // 初回失敗で「読み込み中…」を残さず、権限不足の可能性と
  // 次アクションを一覧欄自体にも示す（タスクBI）。
  if (!grantState) $("grant-resources").textContent =
    "資源割当を表示できていません。個別管理者（admin）の" +
    "ログインと接続を確認して、「再読み込み」を押してください。";
  showError("grant-result", new Error(
    "資源割当を読み込めませんでした: " + e.message +
    "。割当はまだ表示できていません。個別管理者（admin）の" +
    "ログインと接続を確認して、「再読み込み」を押して" +
    "再試行してください。"));
});
loadSettings();
