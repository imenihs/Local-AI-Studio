// 許可のスイッチ（機能別認可設計 §79、設計ID N-02）。名前・効いていない理由・
// 変更点の文はサーバーが作る。ここは並べて、切り替えを remote-permissions.js の
// 未保存の変更へ渡すだけ。保存も、止める・毎回確認の設定とまとめて1回で行う。
"use strict";

// 期限の欄を開いているスイッチ。
const switchLimitOpen = new Set();
// 最後に押した欄。確認の間は押せなくなり、フォーカスが外れるので覚えておく。
let switchFocused = "";
// 隔離の確認は、そのスイッチの行に置く。並べ直しても同じ部品を使い続ける。
const isolatedTools = $("isolated-tools");

function setSwitch(row, on, until) {
  const key = "switch:" + row.key;
  permissionPending.set(key, { action: "set", scope: "switch",
    target: row.key, operation_id: null, on, until });
  switchFocused = document.activeElement?.id || "";
  previewPermissions();
}
// datetime-local は時差を持たない。この端末の時刻にして入れる。
function localMinutes(until) {
  const at = new Date(until);
  return Number.isNaN(at.getTime()) ? ""
    : new Date(at - at.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
function switchLimit(row) {
  const box = document.createElement("div");
  box.className = "switch-limit";
  if (!row.until && !switchLimitOpen.has(row.key)) {
    const open = cell("期限を付ける", "button");
    open.type = "button"; open.disabled = permissionBusy;
    open.setAttribute("aria-label", row.label + "に期限を付ける");
    open.onclick = () => {
      switchLimitOpen.add(row.key); renderSwitches();
      $("switch-until-" + row.key).focus();
    };
    box.append(open);
    return box;
  }
  const label = cell("期限（空なら、外すまで続く） ", "label");
  const input = document.createElement("input");
  input.type = "datetime-local"; input.id = "switch-until-" + row.key;
  input.value = row.until ? localMinutes(row.until) : "";
  input.disabled = permissionBusy;
  // 日時が途中まで入った間は、値が空になる。それを「期限なし」と読まない。
  input.onchange = () => {
    if (input.validity.badInput) return;
    setSwitch(row, true, input.value ? new Date(input.value).toISOString() : null);
  };
  label.append(input);
  box.append(label);
  return box;
}
function switchRow(row) {
  const box = document.createElement("div");
  box.className = "switch";
  const label = document.createElement("label"), input = document.createElement("input");
  label.className = "check";
  input.type = "checkbox"; input.id = "switch-" + row.key;
  input.checked = row.on; input.disabled = permissionBusy;
  input.onchange = () => {
    switchLimitOpen.delete(row.key); setSwitch(row, input.checked, null); };
  label.append(input, " " + row.label);
  box.append(label);
  if (row.reason) {
    const reason = cell("まだ使えません: " + row.reason, "p");
    reason.className = "switch-reason";
    box.append(reason);
  }
  if (row.note) {
    const note = cell(row.note, "p");
    note.className = "note";
    box.append(note);
  }
  if (row.on) box.append(switchLimit(row));
  if (row.key === "allow_isolated_exec" && isolatedTools) {
    isolatedTools.hidden = false;
    box.append(isolatedTools);
  }
  return box;
}
function renderSwitches() {
  const groups = new Map();
  for (const row of (permissionShown || permissionView).switches) {
    if (!groups.has(row.group)) {
      const group = document.createElement("fieldset");
      group.append(cell(row.group, "legend"));
      groups.set(row.group, group);
    }
    groups.get(row.group).append(switchRow(row));
  }
  // 並べ直すと、押したばかりの欄からフォーカスが外れる。同じ欄へ戻す。
  const active = document.activeElement;
  const focused = active && active !== document.body ? active.id : switchFocused;
  $("permission-switches").replaceChildren(...groups.values());
  if (focused.startsWith("switch-")) $(focused)?.focus();
  if (!permissionBusy) switchFocused = "";
}
