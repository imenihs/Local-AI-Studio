// 外部開発設定: 資源割当（設計ID Rで分割）。設定全体保存とは別保存。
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
    loadTransfer();  // 割当が変わると、持ち主の一覧も変わる。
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
      : "") +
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
  // 他の人の権限を変えるので1回だけ確認する。資源ごとの帰属確認も
  // ここにまとめ、同じ保存の中で何度も聞かない。
  const added = wanted.filter((n) => !user.workspaces.includes(n));
  const removed = user.workspaces.filter((n) => !wanted.includes(n));
  if (!confirm(`${user.username} の割当を変更しますか？\n` +
      (added.length ? `\n付ける: ${added.join("、")}\n資源の内容帰属を ${user.username} とし、本人が実行前確認のうえ資源上限の範囲で実行できるようになります。\n` : "") +
      (removed.length ? `\n外す: ${removed.join("、")}\n本人は実行できなくなります。\n` : "") +
      (!added.length && !removed.length ? "\n変更はありません。今の割当を保存し直します。\n" : ""))) return;
  savingGrants = true; refreshGrantDirty();
  try {
    // 新規付与分だけ初回帰属確認（発行→明示確定）を先に行う。
    for (const name of added) {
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
      reloadError.message + "。";
    else {
      restoreGrantSelection(wanted);
      $("grant-result").textContent +=
        "\n\n表示を最新状態へ戻し、保存しようとした選択を復元しました。" +
        "内容を確認して保存し直してください。";
    }
  }
  finally { savingGrants = false; refreshGrantDirty(); }
};
// --- 持ち主を変える（M-04、マルチユーザー設計 §94）---
// 割当の保存とは別の操作。「確認する」で、止まる理由と渡るものを先に見せる。
let transferPlan = null;
let transferBusy = false;
function refreshTransfer() {
  const known = $("transfer-workspace").options.length
    && $("transfer-user").options.length;
  for (const id of ["transfer-workspace", "transfer-user",
    "transfer-check", "transfer-accept"]) $(id).disabled = transferBusy;
  $("transfer-check").disabled = transferBusy || !known;
  $("transfer-plan").hidden = !transferPlan;
  const waiting = transferPlan?.unversioned && !$("transfer-accept").checked;
  $("transfer-run").disabled = transferBusy || !transferPlan
    || transferPlan.blockers.length > 0 || waiting;
}
function clearTransferPlan() { transferPlan = null; refreshTransfer(); }
async function loadTransfer() {
  let data;
  try { data = await api("/api/v1/admin/resource-grants/owners"); }
  catch { return; }  // 個別の admin でないときと、更新前の本体では出さない。
  if (!data || !Array.isArray(data.owners) || !grantState) return;
  // 持ち主の記録が無い資源は、上の割当だけで付けられる。
  $("transfer-step").hidden = !data.owners.length;
  fillSelect("transfer-workspace", data.owners.map((o) => [o.workspace,
    `${o.workspace}（今の持ち主: ${o.owners.map((u) => u.username).join("、")}`
    + `${o.granted ? "" : "、割当は解除済み"}）`]));
  fillSelect("transfer-user", grantState.users.filter((u) =>
    !u.disabled && ["operator", "admin"].includes(u.role))
    .map((u) => [u.user_id, u.username]));
  clearTransferPlan();
}
function transferLines(id, lines) {
  $(id).replaceChildren(...lines.map((line) => {
    const li = document.createElement("li"); li.textContent = line; return li;
  }));
  $(id).hidden = !lines.length;
}
function renderTransferPlan(plan) {
  const stopped = plan.blockers.length > 0;
  $("transfer-title").textContent = stopped
    ? "今は変えられません" : `${plan.workspace}: ${plan.from.join("、")} → ${plan.to}`;
  transferLines("transfer-blockers", plan.blockers.map((b) => b.message));
  transferLines("transfer-notes", stopped ? [] : [
    `フォルダの中身と Git の履歴は、${plan.to} が見られるようになります。設定や鍵など、Git に入れていないファイルも含みます。見せたくないものは、先に移してください。`,
    `${plan.from.join("、")} は、この資源を使えなくなります。`,
    ...(plan.covers.length ? [`同じフォルダの別の登録名（${plan.covers.join("、")}）の割当も外れます。`] : []),
    `これまでのジョブ ${plan.counts.jobs}件は、${plan.to} には見えません。`,
    ...(plan.counts.candidates ? [`承認待ちの候補 ${plan.counts.candidates}件は、反映できなくなります。必要なら先に反映してください。`] : []),
  ]);
  $("transfer-accept").checked = false;
  $("transfer-accept-row").hidden = stopped || !plan.unversioned;
}
$("transfer-workspace").onchange = clearTransferPlan;
$("transfer-user").onchange = clearTransferPlan;
$("transfer-accept").onchange = refreshTransfer;
$("transfer-check").onclick = async () => {
  if (transferBusy) return;
  transferBusy = true; clearTransferPlan(); show("transfer-result", "");
  try {
    const plan = await post("/api/v1/admin/resource-grants/transfers/check", {
      workspace: $("transfer-workspace").value,
      user_id: $("transfer-user").value });
    if (!plan || !Array.isArray(plan.blockers) || !Array.isArray(plan.from)
        || !Array.isArray(plan.covers) || !plan.counts || !plan.digest)
      throw new Error("応答を読み取れませんでした");
    transferPlan = { ...plan, user_id: $("transfer-user").value };
    renderTransferPlan(transferPlan);
  } catch (e) {
    show("transfer-result", "確認できませんでした: " + e.message);
  } finally { transferBusy = false; refreshTransfer(); }
};
$("transfer-run").onclick = async () => {
  if (transferBusy || !transferPlan) return;
  transferBusy = true; refreshTransfer();
  const plan = transferPlan;
  try {
    const done = await post("/api/v1/admin/resource-grants/transfers", {
      workspace: plan.workspace, user_id: plan.user_id, digest: plan.digest,
      accept_unversioned: $("transfer-accept").checked, confirm: true });
    transferPlan = null;
    if (!done || typeof done.to !== "string")
      throw new Error("応答を読み取れませんでした。上の「今の持ち主」で結果を確かめてください");
    show("transfer-result", `${plan.workspace} の持ち主を ${done.to} に変えました。`);
  } catch (e) {
    transferPlan = null;
    show("transfer-result", "持ち主を変えられませんでした: " + e.message);
  } finally {
    transferBusy = false; refreshTransfer();
    // 割当の一覧も変わる。編集中の選択は、保存し直してもらうために残す。
    if (grantDirty) await loadTransfer(); else await loadGrants();
  }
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
    "。個別管理者（admin）の" +
    "ログインと接続を確認して、「再読み込み」を押して" +
    "再試行してください。"));
});
loadSettings();
