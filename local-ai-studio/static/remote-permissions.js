// 操作の許可（機能別認可設計 §79、設計ID N-02）。設定全体の保存とは別保存。
// 変更点の文と、効かない組み合わせの判定はサーバーが作る。画面は選んだ変更を
// ためて、書き込まない確認（dry_run）の結果を保存ボタンの横に出すだけにする。
"use strict";

const PERMISSION_API = "/api/v1/admin/capabilities";
const PERMISSION_STATES = {
  open: ["止めていません", ""], partial: ["一部で制限", "todo"],
  stopped: ["止めています", "todo"], confirm: ["毎回確認", "todo"], none: ["入口なし", ""] };
const PERMISSION_RULE_STATES = {
  expired: "期限切れ。今は効いていません", noop: "動作を変えない値です",
  unknown: "知らない名前なので効いていません",
  invalid: "値が正しくないので止めています" };
let permissionView = null;
// 未保存の変更を重ねた見え方。無ければ保存済みのものを出す。
let permissionShown = null;
// 未保存の変更。キーは決まり1つ分で、同じ行への変更は後のもので置き換える。
let permissionPending = new Map();
// 最後に確認を通った変更。断られたら、画面の見え方ごとここへ戻す。
let permissionAgreed = new Map();
let permissionChanges = [];
let permissionBusy = false;

function clearPermissionPending() {
  permissionPending.clear(); permissionAgreed.clear();
  permissionChanges = []; permissionShown = null;
}
function permissionKey(change) {
  return JSON.stringify([change.scope, change.target, change.operation_id]);
}
function validPermissionView(v) {
  return isPlainObject(v) && typeof v.revision === "string"
    && ["rules", "switches", "operations", "features", "resources", "principals", "git"]
      .every((key) => Array.isArray(v[key])) && isPlainObject(v.git_operations);
}
async function sendPermissions(changes, extra) {
  const r = await api(PERMISSION_API, {
    method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ changes,
      expected_revision: permissionView.revision, ...extra }) });
  if (!validPermissionView(r) || !Array.isArray(r.changes))
    throw new Error("許可の設定の応答を読み取れませんでした");
  return r;
}

// --- 表示 ---------------------------------------------------------------
function cell(text, tag = "td") {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}
function permissionTable(heads, rows) {
  const table = document.createElement("table"), head = document.createElement("thead");
  const line = document.createElement("tr");
  line.append(...heads.map((text) => {
    const th = cell(text, "th"); th.scope = "col"; return th; }));
  head.append(line);
  const body = document.createElement("tbody");
  body.append(...rows);
  table.append(head, body);
  return table;
}
function renderPermissionRules() {
  const box = $("permission-rules"), rules = permissionView.rules;
  if (!rules.length) {
    box.replaceChildren(cell("今はありません。", "p"));
    return;
  }
  box.replaceChildren(permissionTable(["範囲と操作", "効き方", "状態", "変更"],
    rules.map((rule) => {
      const row = document.createElement("tr"), action = document.createElement("td");
      const pending = permissionPending.get(rule.key);
      const removing = pending?.action === "remove";
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = removing ? "外すのをやめる" : "外す";
      button.dataset.permissionRule = rule.key;
      button.setAttribute("aria-label", rule.label + " を" + button.textContent);
      button.onclick = () => {
        if (removing) permissionPending.delete(rule.key);
        else permissionPending.set(rule.key, { action: "remove",
          scope: rule.scope, target: rule.target, operation_id: rule.operation_id });
        previewPermissions();
      };
      action.append(button);
      row.append(cell(rule.label), cell(rule.text),
        cell(removing ? "保存すると外れます" : pending ? "保存すると変わります"
          : PERMISSION_RULE_STATES[rule.state] || "効いています"), action);
      return row;
    })));
}
function renderPermissionOperations() {
  const wanted = $("permission-filter").value;
  const rows = permissionView.operations.filter((op) =>
    wanted === "" || (wanted === "limited"
      ? ["stopped", "confirm", "partial"].includes(op.state) : op.feature_id === wanted));
  const box = $("permission-operations");
  if (!rows.length) { box.replaceChildren(cell("止めている操作はありません。", "p")); return; }
  box.replaceChildren(permissionTable(["機能", "操作", "今の効き方", "理由"],
    rows.map((op) => {
      const row = document.createElement("tr"), state = document.createElement("td");
      const [text, level] = PERMISSION_STATES[op.state] || [op.state, ""];
      const badge = cell(text, "span");
      badge.className = "badge " + level;
      state.append(badge);
      const reason = document.createElement("td");
      reason.append(...op.reasons.map((r) => cell(r, "div")));
      const name = cell(op.label); name.title = op.id;
      row.append(cell(op.feature_label), name, state, reason);
      return row;
    })));
}
// Gitのブランチとリモートは、リポジトリを選んで名前を書く（§80）。
const isGitScope = (scope) => scope === "branch" || scope === "remote";
function permissionGitNote(scope, target, operation) {
  if (!isGitScope(scope)) {
    const git = scope === "resource" && operation.startsWith("git.")
      && permissionView.git.find((g) => g.names.some((n) => "workspace:" + n === target));
    return git && git.names.length > 1
      ? `${git.label}は同じリポジトリなので、どの名前から実行しても効きます。` : "";
  }
  const git = permissionView.git.find((g) => g.id === target);
  if (!git) return "Gitのリポジトリになっている作業フォルダーがありません。";
  const text = scope === "branch"
    ? "main のように書きます。origin/ は付けません。pushは送り先のブランチ、ほかの操作は今のブランチで判定します。"
    : "origin のような、Gitに登録した名前を書きます。URLではありません。";
  return git.error ? `${text}${git.error}。` : text;
}
function renderPermissionForm() {
  const scope = $("permission-scope").value;
  const targets = isGitScope(scope) ? permissionView.git
    : scope === "feature" ? permissionView.features
    : scope === "resource" ? permissionView.resources
      : scope === "principal" ? permissionView.principals : [];
  $("permission-target-field").hidden = scope === "operation";
  $("permission-operation-field").hidden = scope === "feature";
  fillSelect("permission-target", targets.map((t) => [t.id, t.label]));
  const target = targets.find((t) => t.id === $("permission-target").value);
  $("permission-name-field").hidden = !isGitScope(scope);
  if (isGitScope(scope)) {
    $("permission-name-label").textContent = scope === "branch" ? "ブランチ名" : "リモート名";
    $("permission-names").replaceChildren(...((scope === "branch"
      ? target?.branches : target?.remotes) || []).map((name) => new Option(name)));
  }
  const operations = isGitScope(scope) ? permissionView.git_operations[scope]
    : scope === "resource" ? target?.operations || [] : null;
  const effect = $("permission-effect");
  // 機能には承認を待てない操作も含まれるので、「毎回確認」を選べない。
  effect.querySelector('[value="confirm"]').disabled = scope === "feature";
  if (scope === "feature") effect.value = "deny";
  fillSelect("permission-operation", permissionView.operations
    .filter((op) => op.settable
      && (!operations || operations.includes(op.id))
      && (effect.value !== "confirm" || op.confirmable))
    .map((op) => [op.id, `${op.feature_label}: ${op.label}`]));
  $("permission-confirm-note").hidden = effect.value !== "confirm";
  const note = permissionGitNote(scope, $("permission-target").value, $("permission-operation").value);
  $("permission-git-note").textContent = note;
  $("permission-git-note").hidden = !note;
  refreshPermissionButtons();
}
function refreshPermissionButtons() {
  const dirty = permissionPending.size > 0;
  $("permission-dirty").hidden = !dirty;
  renderChanges("permission-changes", permissionChanges);
  const ready = !!permissionView && !permissionBusy;
  $("permission-add").disabled = !ready
    || (!$("permission-operation-field").hidden && !$("permission-operation").value)
    || (!$("permission-target-field").hidden && !$("permission-target").value)
    || (!$("permission-name-field").hidden && !$("permission-name").value.trim());
  $("permission-save").disabled = !ready || !permissionChanges.length;
  $("permission-discard").disabled = !ready;
  $("permission-reload").disabled = permissionBusy;
  // 確認の通信中に次を押すと、後の変更が落ちる。終わるまで押せなくする。
  document.querySelectorAll("[data-permission-rule], .switch input, .switch-limit button")
    .forEach((b) => { b.disabled = !ready; });
}
function renderPermissions() {
  const view = permissionView;
  $("permission-body").hidden = false;
  const filter = $("permission-filter"), before = filter.value;
  filter.replaceChildren(new Option("制限しているものだけ", "limited"),
    new Option("すべて", ""),
    ...view.features.map((f) => new Option(f.label, f.id)));
  filter.value = before && [...filter.options].some((o) => o.value === before)
    ? before : filter.dataset.touched ? before : "limited";
  const notes = [];
  if (view.file_differs) notes.push("設定ファイルが、この画面の外で変わっています。" +
    "ここに出ているのはファイルの内容で、まだ効いていません。保存するか、Studioを再起動すると効きます。");
  if (view.target_error) notes.push(view.target_error + "。名前の代わりにIDを出しています。");
  $("permission-notice").textContent = notes.join("\n");
  $("permission-notice").hidden = !notes.length;
  renderSwitches();
  renderPermissionRules(); renderPermissionOperations(); renderPermissionForm();
}

// --- 読み込み・変更・保存 -------------------------------------------------
async function loadPermissions() {
  if (permissionBusy) return;
  permissionBusy = true; refreshPermissionButtons();
  try {
    const view = await api(PERMISSION_API);
    if (!validPermissionView(view))
      throw new Error("許可の設定の応答を読み取れませんでした");
    permissionView = view; clearPermissionPending();
  } finally {
    permissionBusy = false;
    if (permissionView) renderPermissions(); else refreshPermissionButtons();
  }
}
// ためた変更を、書き込まずにサーバーで確かめる。効かない組み合わせは
// ここで断られるので、直前の1件だけを取り消す。
async function previewPermissions() {
  permissionBusy = true; refreshPermissionButtons();
  try {
    if (permissionPending.size) {
      const r = await sendPermissions([...permissionPending.values()], { dry_run: true });
      permissionChanges = r.changes; permissionShown = r;
      // 保存済みと同じになった変更は、未保存として残さない。
      const changed = new Set(r.changes.map((row) => row.key));
      for (const key of [...permissionPending.keys()])
        if (!changed.has(key)) permissionPending.delete(key);
    } else { permissionChanges = []; permissionShown = null; }
    permissionAgreed = new Map(permissionPending);
    show("permission-result", "");
    return true;
  } catch (e) {
    permissionPending = new Map(permissionAgreed);
    showPermissionError("この変更は加えていません: ", e);
    return false;
  } finally {
    permissionBusy = false;
    renderSwitches(); renderPermissionRules(); refreshPermissionButtons();
  }
}
function showPermissionError(prefix, e) {
  show("permission-result", prefix + (e?.message || e));
}
$("permission-add").onclick = async () => {
  const scope = $("permission-scope").value, raw = $("permission-until").value;
  const change = { action: "set", scope: isGitScope(scope) ? "resource" : scope,
    target: scope === "operation" ? null : isGitScope(scope)
      ? `${scope}:${$("permission-target").value}:${$("permission-name").value.trim()}`
      : $("permission-target").value,
    operation_id: scope === "feature" ? null : $("permission-operation").value,
    effect: $("permission-effect").value,
    // 入力はこの端末の時刻なので、時差の付いた時刻に直して送る。
    until: raw ? new Date(raw).toISOString() : null };
  const key = permissionKey(change);
  permissionPending.set(key, change);
  if (await previewPermissions()) {
    if (!permissionPending.has(key)) show("permission-result", "すでに同じ設定があります。");
    else $("permission-dirty").scrollIntoView({ block: "nearest" });
  }
};
$("permission-discard").onclick = () => {
  clearPermissionPending(); switchLimitOpen.clear();
  show("permission-result", ""); renderPermissions();
};
$("permission-save").onclick = async () => {
  if (permissionBusy || !permissionPending.size) return;
  permissionBusy = true; refreshPermissionButtons();
  $("permission-result").setAttribute("aria-busy", "true");
  show("permission-result", "保存中です…");
  let answered = false;
  try {
    const r = await sendPermissions([...permissionPending.values()], { confirm: true });
    answered = true;
    permissionView = r; clearPermissionPending(); switchLimitOpen.clear();
    show("permission-result", (r.saved ? "保存しました。もう効いています。\n" : "変更はありませんでした。\n")
      + r.changes.map((row) => "・" + changeText(row)).join("\n")
      + (r.backup ? `\n変更前の設定は ${r.backup} に残しました。` : ""));
  } catch (e) {
    showPermissionError("", new Error("保存できたか確認できませんでした: " + e.message
      + "\n「再読み込み」で今の設定を確かめてください。"));
  } finally {
    permissionBusy = false;
    $("permission-result").removeAttribute("aria-busy");
    if (answered) {
      renderPermissions();
      // 概要の知らせと、隔離の状態にも反映する。
      loadStatus().catch((e) => showPermissionError("保存しましたが、状態を更新できませんでした: ", e));
    } else refreshPermissionButtons();
  }
};
$("permission-reload").onclick = () => {
  if (permissionPending.size && !confirm("未保存の変更は消えます。読み込み直しますか？")) return;
  show("permission-result", "");
  loadPermissions().catch(showPermissionLoadError);
};
for (const id of ["permission-scope", "permission-target", "permission-operation", "permission-effect"])
  $(id).addEventListener("change", renderPermissionForm);
$("permission-name").addEventListener("input", refreshPermissionButtons);
$("permission-filter").addEventListener("change", () => {
  $("permission-filter").dataset.touched = "1"; renderPermissionOperations(); });
window.addEventListener("beforeunload", (e) => {
  if (permissionPending.size) { e.preventDefault(); e.returnValue = ""; }
});
function showPermissionLoadError(e) {
  if (!permissionView) $("permission-body").hidden = true;
  showPermissionError("許可の設定を読み込めませんでした: ", e);
}
function openPermissions() {
  if (location.hash === "#permissions" && !permissionPending.size)
    loadPermissions().catch(showPermissionLoadError);
}
window.addEventListener("hashchange", openPermissions);
openPermissions();
