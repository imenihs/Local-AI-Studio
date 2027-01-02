// 外部開発設定: 保存済みの設定と画面の違いを、人が読める変更点にする
//（画面の配置「確認と保存の決め方」）。確認ダイアログの代わりに、保存ボタンの横へ
// いつも出しておくことで、押す前に何が変わるかを見られるようにする。
"use strict";

// サーバーから読み込んだ、保存済みの設定。未保存かどうかは操作の有無では
// なく、これとの違いで決める（元に戻せば未保存ではなくなる）。
let savedRemote = null;

const SSH_FIELD_LABELS = { host: "ホスト", port: "ポート", user: "ユーザー",
  key_file: "鍵ファイル", project_root: "プロジェクトルート",
  allowed: "接続の許可", test_profiles: "テストプロファイル",
  worktree_retention_days: "worktree保持日数" };
const GITHUB_FIELD_LABELS = { repository_root: "リポジトリルート",
  worktree_root: "worktreeルート", branch: "作業ブランチ",
  base_branch: "基底ブランチ", remote: "リモート名",
  github_repo: "GitHubリポジトリ", enabled: "有効",
  allow_github_write: "GitHubへの書き込み",
  allow_check_execution: "テストの実行", test_profiles: "テストプロファイル" };
// 有効にすると、AIや外部からできることが増える項目。
const GRANT_FIELDS = new Set(["allowed", "allow_github_write",
  "allow_check_execution"]);
const NOTE_GRANT = "できることが増えます";
const NOTE_DELETE = "保存すると登録が消えます";
const NOTE_SHORTER = "短くした日数より古いものは、次の掃除で消えます";

// キーの並び順と、未指定（null・undefined）の違いを変更とみなさない。
function settingsKey(value) {
  if (Array.isArray(value)) return "[" + value.map(settingsKey).join() + "]";
  if (value && typeof value === "object")
    return "{" + Object.keys(value).filter((k) => value[k] != null).sort()
      .map((k) => JSON.stringify(k) + ":" + settingsKey(value[k])).join() + "}";
  return JSON.stringify(value ?? null);
}
function numberField(id, fallback) {
  const raw = $(id).value.trim();
  return raw === "" ? fallback : /^\d+$/.test(raw) ? Number(raw) : raw;
}
function entryChanges(kind, labels, before, after) {
  const rows = [];
  for (const name of new Set([...Object.keys(before), ...Object.keys(after)])) {
    const label = `${kind}「${name}」`;
    if (!Object.hasOwn(after, name)) {
      rows.push({ label, text: "削除", note: NOTE_DELETE, level: "danger" });
      continue;
    }
    const old = Object.hasOwn(before, name) ? before[name] : null;
    const next = after[name];
    const changed = Object.keys({ ...old, ...next })
      .filter((k) => settingsKey(old?.[k]) !== settingsKey(next[k]));
    if (old && !changed.length) continue;
    const grants = changed.some((k) => GRANT_FIELDS.has(k) && next[k] === true);
    rows.push({ label, text: old
      ? changed.map((k) => labels[k] || k).join("・") + "を変更" : "追加",
      note: grants ? NOTE_GRANT : "", level: grants ? "grant" : "",
      typed: true });
  }
  return rows.map((row) => ({ ...row, connection: true }));
}
// 保存ボタンを押したときに変わることの一覧。無ければ空配列。
function settingsChanges() {
  if (!savedRemote || !currentRemote) return [];
  const saved = savedRemote, rows = [];
  const toggle = (label, before, id, connection) => {
    const after = $(id).checked;
    if (!!before === after) return;
    rows.push({ label, connection,
      text: after ? "禁止 → 許可" : "許可 → 禁止",
      note: after ? NOTE_GRANT : "", level: after ? "grant" : "" });
  };
  const number = (label, before, id, fallback, unit, deletes, connection) => {
    const old = before || fallback, after = numberField(id, fallback);
    if (old === after) return;
    const shorter = deletes && Number.isFinite(after) && after < old;
    rows.push({ label, connection, text: `${old}${unit} → ${after}${unit}`,
      note: shorter ? NOTE_SHORTER : "", level: shorter ? "danger" : "" });
  };
  toggle("隔離した調査コマンド", saved.allow_isolated_exec, "set-allow-isolated");
  toggle("チャットからのWeb検索", saved.allow_web_search, "set-allow-web-search");
  toggle("SSH接続", saved.allow_ssh, "set-allow-ssh", true);
  rows.push(...entryChanges("SSH接続先", SSH_FIELD_LABELS,
    saved.ssh_targets || {}, currentRemote.ssh_targets || {}));
  toggle("エージェント", saved.agent?.enabled, "set-agent-enabled", true);
  number("エージェントのリース", saved.agent?.lease_seconds,
    "set-agent-lease", 120, "秒", false, true);
  toggle("GitHub", saved.allow_github_source, "set-allow-github", true);
  rows.push(...entryChanges("GitHubソース", GITHUB_FIELD_LABELS,
    saved.github_sources || {}, currentRemote.github_sources || {}));
  number("監査ログの保持", saved.audit_retention_days,
    "set-audit-retention", 14, "日", true);
  number("worktreeの保持", saved.worktree_retention_days,
    "set-worktree-retention", 7, "日", true);
  number("判断の済んだ候補の写しの保持", saved.candidate_copy_retention_days,
    "set-copy-retention", 14, "日", true);
  return rows;
}
function changeText(row) {
  return `${row.label}: ${row.text}`;
}
function renderChanges(listId, rows) {
  $(listId).replaceChildren(...rows.map((row) => {
    const item = document.createElement("li");
    item.textContent = changeText(row);
    if (row.note) {
      const note = document.createElement("span");
      note.className = "change-note " + (row.level || "");
      note.textContent = row.note;
      item.append(" ", note);
    }
    return item;
  }));
}
