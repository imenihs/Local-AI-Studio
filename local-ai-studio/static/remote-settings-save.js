// 外部開発設定: 設定全体の保存・破棄（設計ID Rで分割）。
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
  let leaseSeconds, auditDays, worktreeDays, copyDays;
  try {
    leaseSeconds = requireIntField(
      "set-agent-lease", "エージェントのリース秒数", 10, 3600, 120);
    auditDays = requireIntField(
      "set-audit-retention", "監査ログ保持日数", 1, 3650, 14);
    worktreeDays = requireIntField(
      "set-worktree-retention", "worktree保持日数", 1, 3650, 7);
    copyDays = requireIntField("set-copy-retention",
      "判断の済んだ候補の写しの保持日数", 1, 3650, 14);
  } catch (e) { showError("settings-result", e); return; }
  const changes = settingsChanges();
  currentRemote.allow_isolated_exec = $("set-allow-isolated").checked;
  currentRemote.allow_web_search = $("set-allow-web-search").checked;
  currentRemote.allow_ssh = $("set-allow-ssh").checked;
  currentRemote.agent = {
    ...(currentRemote.agent || {}),
    enabled: $("set-agent-enabled").checked,
    lease_seconds: leaseSeconds,
  };
  currentRemote.allow_github_source = $("set-allow-github").checked;
  currentRemote.audit_retention_days = auditDays;
  currentRemote.worktree_retention_days = worktreeDays;
  currentRemote.candidate_copy_retention_days = copyDays;
  // 変更点は保存ボタンの横に出している。押したことを確認とみなし、
  // 同じことをダイアログで聞き直さない（画面の配置「確認と保存の決め方」）。
  const connectionChanged = changes.some((row) => row.connection);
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
      "保存しました。\n" + changes.map((row) => "・" + changeText(row)).join("\n") +
      (connectionChanged
        ? "\n次にやること: 接続に関わる変更をしたので、変更した方式の「接続を確認」で確かめてください。" : "") +
      (r.backup ? `\n変更前の設定は ${r.backup} に残しました。` : "");
    show("settings-result", savedText);
    currentRemote = r.remote;
    renderSettings();
    if (connectionChanged)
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
      "。押し直す前に「状態を更新」で現在の設定を確認してください。" :
      "設定を保存できませんでした: " + e.message +
      "。接続と保存権限を" +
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
  if (savingSettings || discardingSettings || registeringAgent || busyAgents.size || $("settings-discard").disabled) return;
  // 聞くのは、打ち直しに手間がかかる登録内容が消えるときだけ。
  if ((pendingEditors.size || settingsChanges().some((row) => row.typed)) &&
      !confirm("登録・編集フォームに入力した内容も消えます。破棄しますか？")) return;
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
      "。")); }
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

