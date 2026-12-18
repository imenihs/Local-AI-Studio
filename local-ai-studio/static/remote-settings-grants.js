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
