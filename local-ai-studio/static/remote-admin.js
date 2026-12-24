// 外部開発画面: バックアップ・監査・モデル更新（設計ID Rで分割）。
// バックアップ（担当Y）。状態表示・手動作成・設定の変更を行う。
// 保存先に共有フォルダを指定できないのは backup_api.py の判定による。
let backupConfigured = false;
let backupRunning = false;
let backupCreating = false;
// 直近の状態取得で分かった保存先。作成失敗時に「どこへ作ろうとして
// 失敗したか」を結果欄へ出すために保持する（タスクAW）。
let backupDestination = "";
// 一度でも状態を表示できたか。再読込失敗時に「表示中は前回分」と
// 「まだ何も表示できていない」を区別するため（タスクBF）。
let backupLoaded = false;
// 作成ボタンが押せない理由（未指定・作成中）を title で示す（タスクAR）。
function syncBackupCreate() {
  const button = $("backup-create");
  button.disabled = !backupConfigured || backupRunning || backupCreating;
  button.title = backupCreating ? "バックアップを作成中です"
    : backupRunning ? "バックアップを作成中です（定期実行を含む）"
    : !backupConfigured
      ? "保存先が未指定です。下の「バックアップの設定」で指定してください"
      : "今すぐバックアップを作成";
}
function backupWhen(value) {
  return value ? new Date(value).toLocaleString("ja-JP") : "—";
}
function backupSize(bytes) {
  if (bytes == null) return "—";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  // 上限はGB（10億バイト）で指定するので、合計も同じ単位で見せる。
  if (bytes >= 1e9) return (bytes / 1e9).toFixed(1) + " GB";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
}

// --- バックアップの設定。上部の「設定を保存」とは別に、ここで保存する。 ---
const BACKUP_FIELDS = [
  ["destination", "backup-destination", "保存先", ""],
  ["max_total_gb", "backup-max-gb", "容量の上限", " GB", 30],
  ["retention_days", "backup-retention", "保持日数", "日", 14],
  ["keep_min", "backup-keep-min", "日数を過ぎても残す数", "件", 3],
  ["schedule_interval_hours", "backup-interval", "自動で作る間隔", "時間", 24],
];
let backupSaved = null;
let backupDirty = false;
let backupSaving = false;
function backupValue([key, id, , , fallback]) {
  return key === "destination" ? $(id).value.trim() : numberField(id, fallback);
}
function backupChanges() {
  if (!backupSaved) return [];
  return BACKUP_FIELDS.flatMap((field) => {
    const [key, , label, unit] = field;
    const before = backupSaved[key], after = backupValue(field);
    if (before === after) return [];
    // 減らすと、次の作成時に今あるバックアップが消えることがある。
    const fewer = key !== "destination" && key !== "schedule_interval_hours" &&
      after < before;
    const stops = key === "schedule_interval_hours" && after === 0;
    return [{ label, text: `${before === "" ? "未指定" : before + unit} → ${after === "" ? "未指定" : after + unit}`,
      level: fewer || stops ? "danger" : "",
      note: fewer ? "収まらない古いものは、次の作成時に消えます"
        : stops ? "自動では作られなくなります" : "" }];
  });
}
function refreshBackupForm() {
  const rows = backupChanges();
  backupDirty = rows.length > 0;
  $("backup-dirty").hidden = !backupDirty;
  renderChanges("backup-changes", rows);
  for (const id of ["backup-save", "backup-discard"]) $(id).disabled = backupSaving;
  BACKUP_FIELDS.forEach(([, id]) => { $(id).disabled = backupSaving || !backupSaved; });
}
function fillBackupForm(s, force = false) {
  const keep = backupDirty && !force;  // 入力中の値を再読み込みで消さない
  backupSaved = Object.fromEntries(BACKUP_FIELDS.map(
    ([key, , , , fallback]) => [key, s[key] ?? fallback ?? ""]));
  if (!keep) BACKUP_FIELDS.forEach(([key, id]) => { $(id).value = backupSaved[key]; });
  refreshBackupForm();
}
$("backup-form").addEventListener("input", refreshBackupForm);
$("backup-discard").onclick = () => fillBackupForm(backupSaved, true);
$("backup-save").onclick = async () => {
  if (backupSaving || !backupDirty) return;
  const rows = backupChanges();
  backupSaving = true; refreshBackupForm();
  $("backup-result").setAttribute("aria-busy", "true");
  show("backup-result", "バックアップ設定を保存中です…");
  try {
    const r = await api("/api/v1/admin/backup/settings", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: true, settings: Object.fromEntries(
        BACKUP_FIELDS.map((field) => [field[0], backupValue(field)])) }),
    });
    fillBackupForm(r, true);
    show("backup-result", "保存しました。\n" +
      rows.map((row) => "・" + changeText(row)).join("\n"));
    await loadBackup().catch(showBackupLoadError);
  } catch (e) {
    showError("backup-result", new Error("バックアップ設定を保存できませんでした: " +
      e.message + "。"));
  } finally {
    backupSaving = false; refreshBackupForm();
    $("backup-result").removeAttribute("aria-busy");
  }
};
async function loadBackup() {
  const ticket = ++backupLoadTicket;
  let s;
  try { s = await api("/api/v1/admin/backup/status"); }
  catch (e) { if (ticket !== backupLoadTicket) return; throw e; }
  if (ticket !== backupLoadTicket) return;
  // 応答が壊れていると「undefined日」等の表示や生の英語エラーに
  // なり、backupLoaded だけ立って前回分と誤案内する。状態を
  // 書き換える前に検証し、表示中の状態をそのまま残す（タスクBS）。
  // 直近実行・定期・各バックアップの日時やサイズが壊れていると
  // Invalid Date や [object Object] 表示になり、成否も誤るため、
  // 状態を書き換える前にまとめて検証する（タスクCA）。
  const optText = (v) => v == null || typeof v === "string";
  if (!s || typeof s !== "object" || typeof s.configured !== "boolean" ||
      !optText(s.error) || !optText(s.destination) ||
      (s.running != null && typeof s.running !== "boolean") ||
      (s.last_run != null &&
       (typeof s.last_run !== "object" || Array.isArray(s.last_run) ||
        typeof s.last_run.at !== "string" ||
        typeof s.last_run.trigger !== "string" ||
        typeof s.last_run.ok !== "boolean" ||
        !optText(s.last_run.error))) ||
      (s.configured &&
       (typeof s.destination !== "string" ||
        !Number.isFinite(s.retention_days) ||
        !Number.isFinite(s.keep_min) ||
        !Number.isFinite(s.max_total_gb) ||
        !Number.isFinite(s.incomplete) ||
        typeof s.schedule_enabled !== "boolean" ||
        !Number.isFinite(s.schedule_interval_hours) ||
        !optText(s.next_run_at) ||
        !Array.isArray(s.backups) ||
        s.backups.some((b) => !b || typeof b !== "object" ||
                              typeof b.name !== "string" ||
                              typeof b.created_at !== "string" ||
                              typeof b.expires_at !== "string" ||
                              typeof b.protected_by_keep_min !== "boolean" ||
                              !(b.size_bytes == null ||
                                Number.isFinite(b.size_bytes)) ||
                              !optText(b.error)))))
    throw new Error("バックアップ状態の応答を読み取れませんでした");
  backupLoaded = true;
  backupConfigured = !!s.configured;
  backupRunning = !!s.running;
  backupDestination = s.destination || "";
  fillBackupForm(s);
  // 作成中に状態を再読み込みしても、サーバー側 running がまだ
  // 立っていない瞬間の応答で作成ボタンを再有効化しない（タスクAB）。
  syncBackupCreate();
  if (!s.configured) {
    // 未指定・設定不正は理由と直し方をそのまま出す。作成はできない。
    $("backup-status").innerHTML =
      "<p class='fail'>" + htmlText(s.error || "保存先が未指定です") + "</p>" +
      (s.destination
        ? "<p class='note'>保存先は指定済みです。接続と読み取り権限を直してから、状態を再読み込みしてください。</p>"
        : "<p class='note'>下の「バックアップの設定」で保存先を指定してください。</p>");
    return;
  }
  const last = s.last_run
    ? backupWhen(s.last_run.at) + "（" +
      (s.last_run.trigger === "schedule" ? "定期" : "手動") + "・" +
      (s.last_run.ok ? "成功" : "失敗: " + (s.last_run.error || "")) + "）"
    : "この起動中はまだ実行していません";
  // 直近が失敗なら、保存先と確認手順を添える。エラー文だけでは
  // どこを見ればよいか分からなかった（タスクAW）。
  const lastFailureNote = s.last_run && !s.last_run.ok
    ? "<p class='note'>直近のバックアップは失敗しています。保存先「" +
      htmlText(s.destination) + "」の空き容量・書き込み権限・接続を" +
      "確認し、直してから「今すぐバックアップを作成」で再試行して" +
      "ください。</p>"
    : "";
  const total = s.backups.reduce((sum, b) => sum + (b.size_bytes || 0), 0);
  const rows = (s.backups || []).map((b) =>
    "<tr><td>" + htmlText(b.name) + "</td><td>" + backupWhen(b.created_at) +
    "</td><td>" + backupWhen(b.expires_at) +
    (b.protected_by_keep_min ? "（最新" + s.keep_min + "件のため期限後も保持）" : "") +
    "</td><td>" + backupSize(b.size_bytes) + "</td><td>" +
    (b.error ? htmlText(b.error) : "—") + "</td></tr>").join("");
  $("backup-status").innerHTML =
    "<dl>" +
    "<dt>保存先</dt><dd>" + htmlText(s.destination) + "</dd>" +
    "<dt>使用量</dt><dd>" + backupSize(total) + "（" + s.backups.length +
      "件）/ 上限 " + s.max_total_gb + " GB</dd>" +
    (s.incomplete ? "<dt>作りかけの残り</dt><dd class='fail'>" + s.incomplete +
      "件。途中で止まったもので、復元には使えません。使用量に含まず、" +
      "次にバックアップを作るときに消します</dd>" : "") +
    "<dt>保持</dt><dd>" + s.retention_days + "日（最新" + s.keep_min +
      "件は日数を過ぎても残す。容量の上限が優先）</dd>" +
    "<dt>定期実行</dt><dd>" + (s.schedule_enabled
      ? s.schedule_interval_hours + "時間ごと。次回: " + backupWhen(s.next_run_at)
      : "無効") + "</dd>" +
    "<dt>直近の実行</dt><dd>" + htmlText(last) + "</dd>" +
    (s.running ? "<dt>状態</dt><dd>作成中…</dd>" : "") +
    "</dl>" + lastFailureNote +
    (rows
      ? "<div class='table-scroll'><table><caption>バックアップ一覧</caption><tr><th scope='col'>バックアップ</th><th scope='col'>作成</th>" +
        "<th scope='col'>保持期限</th><th scope='col'>サイズ</th><th scope='col'>備考</th></tr>" + rows + "</table></div>"
      : "<p class='note'>バックアップはまだありません。「今すぐバックアップを作成」か、次回の定期実行で作られます。</p>");
}

// バックアップ状態の取得失敗は生エラーだけにせず、表示中が前回取得分
// か初回未表示かと、権限確認・再読込の次アクションを示す（タスクBF）。
function showBackupLoadError(e) {
  showError("backup-result", new Error(
    "バックアップ状態を取得できませんでした: " + e.message + "。" +
    (backupLoaded
      ? "表示中の状態は前回取得したままで、最新とは限りません。"
      : "") +
    "admin権限と接続を確認して、「状態を再読み込み」を" +
    "もう一度押してください。"));
}
// バックアップ状態の手動再読込は連打で重ねず、再読込中は状態欄へ
// aria-busy を付ける。作成中でも再読込はでき、作成ボタンの再有効化は
// loadBackup 側の backupCreating ガードが防ぐ（タスクAG）。
let backupReloading = false;
$("backup-reload").onclick = async () => {
  if (backupReloading) return;
  backupReloading = true;
  $("backup-reload").disabled = true;
  $("backup-reload").title = "バックアップ状態を再読み込み中です";
  $("backup-status").setAttribute("aria-busy", "true");
  try { await loadBackup(); }
  catch (e) { showBackupLoadError(e); }
  finally {
    backupReloading = false;
    $("backup-reload").disabled = false;
    $("backup-reload").title = "バックアップ状態を再読み込み";
    $("backup-status").removeAttribute("aria-busy");
  }
};
$("backup-create").onclick = async () => {
  if (!backupConfigured || backupCreating) return;
  backupCreating = true;
  syncBackupCreate();
  $("backup-result").setAttribute("aria-busy", "true");
  show("backup-result", "作成中…");
  let created = false;
  try {
    const r = await post("/api/v1/admin/backup/create", { confirm: true });
    created = true;
    // 作成応答が壊れていると「作成しました: undefined」や生の英語
    // エラーで再作成を招く。作成済みの可能性を示して一覧で確認
    // させる（タスクBS）。
    if (!r || typeof r.backup !== "string" ||
        (r.pruned != null && !Array.isArray(r.pruned)))
      show("backup-result",
        "バックアップ作成の応答を読み取れませんでした。" +
        "作成済みの可能性があるため、再作成せず下の一覧で" +
        "今の時刻のバックアップがあるか確認してください。");
    else
      show("backup-result", "作成しました: " + r.backup +
        ((r.pruned || []).length ? "\n期限切れを削除: " + r.pruned.join("、") : "") +
        ((r.pruned_by_quota || []).length ? "\n容量の上限を超えたため削除: " + r.pruned_by_quota.join("、") : "") +
        ((r.removed_incomplete || []).length ? "\n作りかけの残りを削除: " + r.removed_incomplete.length + "件" : ""));
    await loadBackup();
  } catch (e) {
    // 作成成功後の一覧再読込失敗は、作成の成否不明として扱わない。
    if (created) {
      $("backup-result").textContent +=
        "\n\nバックアップは作成しましたが、一覧を再読み込み" +
        "できませんでした: " + e.message +
        "。「状態を再読み込み」を押してください。再作成は不要です。";
      return;
    }
    // 502・接続不可では作成が届いたか分からない。状態を読み直せれば
    // 一覧で作成済みか確認でき、読めなければ再起動中として案内する。
    let reloaded = true;
    try { await loadBackup(); } catch (_) { reloaded = false; }
    showError("backup-result", e);
    // 作成先と確認手順を名指しする（タスクAW）。状態を読み直せた
    // 場合は一覧確認の案内が続くため、ここでは確認先だけを示す。
    if (backupDestination)
      $("backup-result").textContent +=
        "\n\n保存先: " + backupDestination +
        "\n保存先の空き容量・書き込み権限・接続を確認してください。";
    $("backup-result").textContent += reloaded
      ? "\n\n現在の状態を再読み込みしました。一覧に今の時刻の" +
        "バックアップがあれば作成済みです。無ければ、もう一度" +
        "「今すぐバックアップを作成」を押してください。"
      : "\n\n状態もまだ読み込めません。アプリの再起動が終わるまで" +
        "数十秒待って、「状態を再読み込み」を押してください。" +
        "一覧を確認するまでは作成を押し直さないでください。";
  } finally {
    backupCreating = false;
    $("backup-result").removeAttribute("aria-busy");
    syncBackupCreate();
  }
};
window.addEventListener("hashchange", () => {
  if (location.hash === "#backup")
    loadBackup().catch(showBackupLoadError);
});

if (location.hash === "#backup") loadBackup().catch(showBackupLoadError);

// 監査ログ検索（担当AN）。admin向けAPIの結果を新しい順に表示する。
// 記録本文は必ず htmlText でエスケープしてから innerHTML へ入れる。
// イベント・状態は生値だけでなく日本語ラベルも併記し、検索中は
// ボタンを止めて二重検索とページ位置のずれ（失敗時に進んだまま）を防ぐ。
let auditOffset = 0;
let auditLoading = false;
const AUDIT_LIMIT = 50;
const AUDIT_EVENT_LABELS = { started: "開始", finished: "終了",
  refused: "拒否", approval_requested: "承認を求めた",
  approval_decided: "承認か拒否を決めた", approval_finished: "承認した操作の終了",
  approval_range_granted: "まとめて許可した", approval_range_used: "まとめての許可で実行",
  approval_range_changed: "まとめての許可の期限を変えた",
  approval_range_stopped: "まとめての許可をやめた" };
const AUDIT_SOURCE_LABELS = { access: "ログイン・利用者",
  settings: "設定の変更", grants: "資源の割当", remote: "他PCの操作" };
const AUDIT_STATUS_LABELS = { succeeded: "成功", failed: "失敗",
  refused: "拒否", cancelled: "中止", timeout: "時間上限超過" };
function auditLabel(labels, value) {
  if (value == null || value === "") return "—";
  return labels[value] ? labels[value] + "（" + value + "）" : value;
}
// 空欄のままでは「記録なし」か「表示漏れ」か区別できないため — に
// そろえる。長い詳細は表を押し広げないよう折りたたみ、先頭だけを
// 見出しに出す。本文は必ずエスケープする（タスクBM）。
function auditCell(value) {
  return value == null || value === "" ? "—" : htmlText(value);
}
function auditDetailCell(e) {
  const detail = e.detail == null ? ""
    : typeof e.detail === "string" ? e.detail
    : JSON.stringify(e.detail);
  if (!detail) return "—";
  // 文字列化した detail ではなく元の e.detail を出すと、詳細が
  // オブジェクトの場合に [object Object] になった（タスクBZ）。
  if (detail.length <= 120) return htmlText(detail);
  return "<details><summary>" + htmlText(detail.slice(0, 60)) +
    "…（全" + detail.length + "文字）</summary>" +
    htmlText(detail) + "</details>";
}
// ページ送りが押せない理由（検索中・端）を title で示す（タスクAR）。
function syncAuditPaging() {
  $("audit-prev").title = auditLoading ? "検索中です"
    : $("audit-prev").disabled ? "これより新しい記録はありません" : "新しい50件へ";
  $("audit-next").title = auditLoading ? "検索中です"
    : $("audit-next").disabled ? "これより古い記録はありません" : "古い50件へ";
}
async function loadAudit() {
  if (auditLoading) return;
  auditLoading = true;
  const prevDisabled = $("audit-prev").disabled;
  const nextDisabled = $("audit-next").disabled;
  const prevTitle = $("audit-prev").title;
  const nextTitle = $("audit-next").title;
  $("audit-search").disabled = true;
  $("audit-search").title = "監査ログを検索中です";
  $("audit-prev").disabled = true;
  $("audit-next").disabled = true;
  syncAuditPaging();
  // 検索中に条件を変えると、表示結果と画面上の条件・次ページの
  // 条件が食い違うため、完了まで条件欄も固定する。
  for (const id of ["audit-q", "audit-event", "audit-status",
      "audit-operation", "audit-source"]) $(id).disabled = true;
  $("audit-entries").setAttribute("aria-busy", "true");
  $("audit-result").textContent = "検索中…";
  try {
    const params = new URLSearchParams({ limit: String(AUDIT_LIMIT),
      offset: String(auditOffset) });
    for (const [id, name] of [["audit-q", "q"], ["audit-event", "event"],
        ["audit-status", "status"], ["audit-operation", "operation"],
        ["audit-source", "source"]]) {
      const value = $(id).value.trim();
      if (value) params.set(name, value);
    }
    const r = await api("/api/v1/admin/audit/search?" + params.toString());
    // entries/total/offset が壊れた応答では「全undefined件」や生の
    // 英語エラーになるため、検索失敗として理由を示す（タスクBR）。
    if (!r || !Array.isArray(r.entries) ||
        r.entries.some((e) => !e || typeof e !== "object") ||
        !Number.isFinite(r.total) || r.total < 0 ||
        !Number.isFinite(r.offset) || r.offset < 0)
      throw new Error("監査ログの応答を読み取れませんでした");
    const rows = (r.entries || []).map((e) =>
      "<tr><td>" + auditCell(String(e.ts || "").replace("T", " ")) +
      "</td><td>" + auditCell(AUDIT_SOURCE_LABELS[e.source] || e.source) +
      "</td><td>" + htmlText(auditLabel(AUDIT_EVENT_LABELS, e.event)) +
      "</td><td>" + (e.label
        ? htmlText(e.label + "（" + e.operation + "）")
        : auditCell(e.operation)) +
      "</td><td>" + auditCell(e.target) + "</td><td>" +
      auditCell([e.actor, e.client].filter(Boolean).join(" / ")) +
      "</td><td>" + auditCell(e.job_id) +
      "</td><td>" + htmlText(auditLabel(AUDIT_STATUS_LABELS, e.status)) +
      "</td><td>" +
      (e.duration_ms == null ? "—" : htmlText(e.duration_ms) + " ms") +
      "</td><td>" + auditDetailCell(e) + "</td></tr>").join("");
    $("audit-entries").innerHTML = rows
      ? "<table><caption>監査ログの検索結果</caption><tr><th scope='col'>時刻</th><th scope='col'>種類</th><th scope='col'>イベント</th><th scope='col'>操作</th><th scope='col'>対象</th><th scope='col'>だれが・どこから</th>" +
        "<th scope='col'>ジョブID</th><th scope='col'>状態</th><th scope='col'>所要</th><th scope='col'>詳細</th></tr>" +
        rows + "</table>"
      : "<p class='note'>条件に合う記録はありません。キーワードや状態・操作の" +
        "条件を減らすか、種類を「すべて」にしてください。保持期間を過ぎた記録は消えています。</p>";
    const from = r.total ? r.offset + 1 : 0;
    const to = r.offset + (r.entries || []).length;
    $("audit-result").textContent = "全" + r.total + "件中 " + from + "〜" +
      to + "件を表示（新しい順）" +
      (r.skipped_corrupt ? "。壊れた行" + r.skipped_corrupt + "件は読み飛ばしました" : "") +
      (r.truncated ? "。走査上限に達したため古い記録は検索対象外です" : "") + "。";
    $("audit-prev").disabled = r.offset <= 0;
    $("audit-next").disabled = to >= r.total;
    syncAuditPaging();
  } catch (e) {
    // 失敗時はページ送りボタンの有効状態を検索前に戻す（位置の復旧は
    // runAudit 側）。古い一覧は残るため、失敗したことが分かる文言にする。
    $("audit-prev").disabled = prevDisabled;
    $("audit-next").disabled = nextDisabled;
    $("audit-prev").title = prevTitle;
    $("audit-next").title = nextTitle;
    throw e;
  } finally {
    auditLoading = false;
    // 成功時は検索中の title のままなので、確定した有効状態で付け直す。
    // 失敗時は復旧した title を上書きしないよう、disabled が復旧値と
    // 一致する場合だけ付け直す判定はせず、成功・失敗を分ける。
    if ($("audit-prev").title === "検索中です" ||
        $("audit-next").title === "検索中です") syncAuditPaging();
    $("audit-search").disabled = false;
    $("audit-search").title = "監査ログを検索";
    for (const id of ["audit-q", "audit-event", "audit-status",
        "audit-operation", "audit-source"]) $(id).disabled = false;
    $("audit-entries").removeAttribute("aria-busy");
  }
}
function runAudit(nextOffset) {
  if (auditLoading) return;
  const previousOffset = auditOffset;
  auditOffset = nextOffset;
  loadAudit().catch((e) => {
    auditOffset = previousOffset;
    // 失敗時は古い一覧が残る（初回は空のまま）。生エラーだけでは
    // 表示中が前回分なのか、権限不足で読めないのか分からないため、
    // 状態と次アクションを添える（タスクBE）。
    const hasRows = $("audit-entries").textContent.trim() !== "";
    showError("audit-result", new Error(
      "監査ログを検索できませんでした: " + e.message + "。" +
      (hasRows
        ? "表示中の一覧は前回検索したままです。"
        : "") +
      "admin権限と接続を確認して、「検索」をもう一度押してください。"));
  });
}
$("audit-search").onclick = () => runAudit(0);
for (const id of ["audit-q", "audit-status", "audit-operation"]) {
  $(id).addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); $("audit-search").click(); }
  });
}
$("audit-prev").onclick = () =>
  runAudit(Math.max(0, auditOffset - AUDIT_LIMIT));
$("audit-next").onclick = () => runAudit(auditOffset + AUDIT_LIMIT);
window.addEventListener("hashchange", () => {
  if (location.hash === "#audit") runAudit(auditOffset);
});
if (location.hash === "#audit") runAudit(auditOffset);
// モデル更新（担当F）。config定義済みモデルの一覧・digest・更新有無を
// 表示し、更新はNDJSONストリームで進捗と動作確認結果を受け取る。
// 対象は別名だけを送り、モデル名はサーバー側でconfigから解決する。
let modelsUpdating = false;
let modelsLoading = false;
let modelsLoadTicket = 0;
// 一覧取得・更新確認の二重実行と、遅れて返った古い応答による上書きを防ぐ。
// 更新中は一覧を差し替えず、進捗表示とボタンの無効状態を保つ。
// 一覧再読込・更新確認が押せない理由を title で示す（タスクAS）。
function syncModelsButtons() {
  const reason = modelsUpdating ? "モデルを更新中です"
    : modelsLoading ? "モデル一覧を取得中です" : null;
  $("models-check").disabled = !!reason;
  $("models-check").title = reason || "レジストリへ更新を確認";
  $("models-reload").disabled = !!reason;
  $("models-reload").title = reason || "モデル一覧を再読み込み";
}
// モデル更新ボタンが実行中に押せない理由を title で示す。理由付きで
// 元々止まっていたボタン（最新・エラー等）は上書きせず、実行中で
// 止めたものだけ data-models-busy を付けて完了時に戻す。従来は
// 無効化だけで理由が無く、完了復旧も title の有無に依存していた
// （タスクAV）。
function markModelUpdateButtonsBusy(reasonFor) {
  document.querySelectorAll("[data-model-update]").forEach((b) => {
    if (b.title && !b.dataset.modelsBusy) return;
    b.dataset.modelsBusy = "1";
    b.disabled = true;
    b.title = reasonFor(b);
  });
}
function clearModelUpdateButtonsBusy() {
  document.querySelectorAll("[data-model-update][data-models-busy]")
    .forEach((b) => {
      delete b.dataset.modelsBusy;
      b.removeAttribute("title");
      b.disabled = false;
    });
}
function setModelsLoading(loading) {
  modelsLoading = loading;
  syncModelsButtons();
  // 取得中の旧一覧から更新を始めると、取得完了の再描画や確認結果が
  // 更新表示を上書きするため、既存の更新ボタンも理由付きで止める。
  // 完了後は取得中で止めたものだけ戻し、最新・エラー等で止めた
  // ボタンを再有効化しない（タスクAV）。
  if (loading) {
    markModelUpdateButtonsBusy(() => "モデル一覧を取得中です");
    $("models-list").setAttribute("aria-busy", "true");
  } else {
    if (!modelsUpdating) {
      clearModelUpdateButtonsBusy();
      document.querySelectorAll("[data-model-update]:not([title])")
        .forEach((b) => { b.disabled = false; });
    }
    $("models-list").removeAttribute("aria-busy");
  }
}
function modelsSummary(models) {
  const list = models || [];
  const count = (fn) => list.filter(fn).length;
  return "モデル" + list.length + "件／更新あり" +
    count((m) => !m.error && !m.check_error &&
      m.update_available === true) + "件／最新" +
    count((m) => !m.error && !m.check_error &&
      m.update_available === false) + "件／確認失敗" +
    count((m) => m.error || m.check_error) + "件／未確認" +
    count((m) => !m.error && !m.check_error &&
      m.update_available == null) + "件";
}
function modelDigestShort(digest) {
  return digest ? digest.slice(0, 12) : "—";
}
function modelSize(bytes) {
  if (bytes == null) return "—";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  if (bytes < 1024 * 1024 * 1024)
    return (bytes / 1024 / 1024).toFixed(1) + " MB";
  return (bytes / 1024 / 1024 / 1024).toFixed(2) + " GB";
}
async function loadModels(check) {
  // ハッシュ遷移・再読み込み・更新確認が重なっても取得は1つだけ。
  // 後発で先発を捨てると「確認中…」表示が残ったままになる。
  if (modelsUpdating || modelsLoading) return null;
  const ticket = ++modelsLoadTicket;
  setModelsLoading(true);
  try {
  const r = await api("/api/v1/admin/models/status" + (check ? "?check=1" : ""));
  if (ticket !== modelsLoadTicket) return null;
  // 一覧応答が壊れていると生の英語エラーや undefined 表示になり、
  // 表示中の一覧まで壊れた内容で置き換わりかねなかった。描画前に
  // 検証し、失敗として前回分を残す（タスクBT）。
  if (!r || typeof r !== "object" || !Array.isArray(r.models) ||
      r.models.some((m) => !m || typeof m !== "object" ||
        typeof m.alias !== "string" || typeof m.model !== "string" ||
        (m.local_digest != null && typeof m.local_digest !== "string") ||
        (m.registry_digest != null &&
          typeof m.registry_digest !== "string") ||
        (m.size_bytes != null && !Number.isFinite(m.size_bytes)) ||
        (m.error != null && typeof m.error !== "string") ||
        (m.check_error != null && typeof m.check_error !== "string")) ||
      (r.busy_reason != null && typeof r.busy_reason !== "string"))
    throw new Error("モデル一覧の応答を読み取れませんでした");
  const rows = (r.models || []).map((m) => {
    let state;
    if (m.error) state = "<span class='fail'>" + htmlText(m.error) + "</span>";
    else if (m.installed === false) state = "未取得";
    else if (m.installed) state = "取得済み" + (m.loaded ? "（読込中）" : "");
    else state = "不明";
    let update;
    if (m.check_error)
      update = "<span class='fail'>確認失敗: " + htmlText(m.check_error) + "</span>";
    else if (m.error) update = "確認できません";
    else if (m.update_available === true)
      update = m.installed ? "<strong>更新あり</strong>" : "<strong>取得可能</strong>";
    else if (m.update_available === false) update = "最新です";
    else update = "未確認（「更新を確認」を押してください）";
    const canUpdate = !modelsUpdating && !r.busy_reason && !m.error &&
      !m.check_error && m.update_available !== false;
    const label = m.installed ? "更新する" : "取得する";
    const reason = r.busy_reason || m.check_error || m.error ||
      (m.update_available === false ? "既に最新です" : "");
    return "<tr><td>" + htmlText(m.alias) + "</td><td>" + htmlText(m.model) +
      "</td><td>" + state + "</td><td title='" + htmlText(m.local_digest || "") +
      "'>" + modelDigestShort(m.local_digest) + "</td><td title='" +
      htmlText(m.registry_digest || "") + "'>" +
      modelDigestShort(m.registry_digest) + "</td><td>" + update +
      "</td><td>" + modelSize(m.size_bytes) + "</td><td>" +
      "<button type='button' data-model-update='" + htmlText(m.alias) +
      "' data-model-name='" + htmlText(m.model) +
      "' aria-label='モデル「" + htmlText(m.alias) + "（" +
      htmlText(m.model) + "）」を" + label + "'" +
      (canUpdate ? "" : " disabled") +
      (reason ? " title='" + htmlText(reason) + "'" : "") + ">" + label +
      "</button></td></tr>";
  }).join("");
  $("models-list").innerHTML =
    "<p class='note'>" + htmlText(modelsSummary(r.models)) + "</p>" +
    (r.busy_reason
      ? "<p class='note'>現在は更新を開始できません: " +
        htmlText(r.busy_reason) + "</p>"
      : "") +
    (rows
      ? "<table><caption>config定義済みモデルの更新状態</caption><tr>" +
        "<th scope='col'>別名</th><th scope='col'>モデル</th>" +
        "<th scope='col'>状態</th><th scope='col'>現在digest</th>" +
        "<th scope='col'>レジストリdigest</th><th scope='col'>更新</th>" +
        "<th scope='col'>サイズ</th><th scope='col'>操作</th></tr>" +
        rows + "</table>"
      : "<p class='note'>configにモデルが定義されていません。config.json の models（別名→モデル名）に定義してから「一覧を再読み込み」を押してください。</p>");
  document.querySelectorAll("[data-model-update]").forEach((b) => {
    b.onclick = () => updateModel(b.dataset.modelUpdate, b.dataset.modelName)
      .catch((e) => showError("models-result", e));
  });
  return r;
  } catch (e) {
    // 初回取得の失敗で「読み込み中…」が残り続けると、待てば出ると
    // 誤認する。表がまだ無い場合だけ一覧欄自体を失敗表示へ替える
    // （既存一覧がある再読込失敗は呼び出し側が古い一覧と明示する）。
    if (ticket === modelsLoadTicket &&
        !$("models-list").querySelector("table"))
      $("models-list").innerHTML =
        "<p class='note'>モデル一覧を取得できませんでした。" +
        "「一覧を再読み込み」を押して再試行してください。</p>";
    throw e;
  } finally {
    if (ticket === modelsLoadTicket) setModelsLoading(false);
  }
}
async function updateModel(alias, model) {
  if (modelsUpdating || modelsLoading) return;
  if (!confirm("モデル " + model + "（別名 " + alias + "）を更新しますか？\n" +
      "・数GBのダウンロードになる場合があります\n" +
      "・更新中は新しい生成・ジョブのモデル呼び出しが待たされます\n" +
      "・完了後に短い生成で動作確認まで行います\n" +
      "・digestが変わると旧版はこのタグでは使えなくなります")) return;
  modelsUpdating = true;
  syncModelsButtons();
  // 他モデルのボタンも理由付きで止め、押しても無言で戻る状態にしない。
  markModelUpdateButtonsBusy((b) =>
    b.dataset.modelUpdate === alias
      ? "このモデルを更新中です"
      : "別のモデルを更新中です。完了を待ってください");
  $("models-progress").hidden = false;
  $("models-progress-bar").value = 0;
  $("models-progress-text").textContent = "更新を開始しています…";
  show("models-result", "");
  try {
    let res = null;
    for (let attempt = 0; attempt < 2; attempt++) {
      const headers = { "Content-Type": "application/json",
        ...(apiKey ? { Authorization: "Bearer " + apiKey } : {}) };
      try {
        res = await fetch(appPath("/api/v1/admin/models/update"), {
          method: "POST", headers,
          body: JSON.stringify({ alias, confirm: true }),
        });
      } catch (e) {
        throw new Error("サーバーに接続できませんでした（" +
          (e && e.message ? e.message : e) +
          "）。更新が始まったかは「一覧を再読み込み」でdigestを確認してください");
      }
      if (res.status === 401 && attempt === 0 && await askKey()) continue;
      break;
    }
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(detailText(body.detail) || body.error ||
        httpErrorText(res.status));
    }
    // NDJSONストリームを1行ずつ読み、進捗をその場で画面へ反映する。
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalEvent = null;
    const handleLine = (line) => {
      if (!line.trim()) return;
      let event;
      try { event = JSON.parse(line); } catch (_) {
        // 壊れた進捗行を生の構文エラーで出すと、更新が進んだのか
        // 分からない。成否不明として digest 確認へ誘導する（タスクBM）。
        throw new Error("更新応答を読み取れませんでした。" +
          "更新が完了したかは「一覧を再読み込み」でdigestを" +
          "確認してください。変わっていなければ再試行できます。");
      }
      // イベントの形が壊れていると null 参照の生英語エラーや
      // [object Object] 表示、digest の slice 例外になった。構文
      // エラーと同じく成否不明として digest 確認へ誘導する
      // （タスクBZ）。
      const optText = (v) => v == null || typeof v === "string";
      const optNum = (v) => v == null || Number.isFinite(v);
      if (!event || typeof event !== "object" || Array.isArray(event) ||
          typeof event.type !== "string" ||
          !optNum(event.percent) || !optText(event.status) ||
          !optNum(event.total_bytes) || !optNum(event.completed_bytes) ||
          !optText(event.message) || !optText(event.error) ||
          !optText(event.old_digest) || !optText(event.new_digest) ||
          (event.verify != null &&
            (typeof event.verify !== "object" ||
             !optText(event.verify.response))))
        throw new Error("更新応答を読み取れませんでした。" +
          "更新が完了したかは「一覧を再読み込み」でdigestを" +
          "確認してください。変わっていなければ再試行できます。");
      if (event.type === "progress" || event.type === "started" ||
          event.type === "verifying") {
        if (event.percent != null)
          $("models-progress-bar").value = event.percent;
        $("models-progress-text").textContent =
          (event.status || "更新中…") +
          (event.percent != null ? "（" + event.percent + "%）" : "") +
          (event.total_bytes
            ? " " + modelSize(event.completed_bytes) + " / " +
              modelSize(event.total_bytes)
            : "");
      } else if (event.type === "done" || event.type === "error") {
        finalEvent = event;
      }
    };
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop();
      lines.forEach(handleLine);
    }
    handleLine(buffer);
    if (!finalEvent)
      throw new Error("更新結果を受け取れませんでした。" +
        "「更新を確認」で現在のdigestを確認してください");
    if (finalEvent.type === "done" && finalEvent.ok) {
      $("models-progress-bar").value = 100;
      $("models-progress-text").textContent = "完了";
      // 動作確認の応答が欠けても更新自体は完了している。参照例外で
      // 成功を失敗表示にしない（タスクBM）。
      show("models-result",
        (finalEvent.message || "モデルを更新しました") + "\n" +
        "digest: " + modelDigestShort(finalEvent.old_digest) + " → " +
        modelDigestShort(finalEvent.new_digest) + "\n" +
        "動作確認の応答: " +
        (finalEvent.verify?.response ||
          "（応答なし。digestが変わっていれば更新は完了しています）"));
    } else {
      $("models-progress-text").textContent = "失敗";
      show("models-result", "更新に失敗しました: " +
        (finalEvent.error || "不明なエラー") + "\n" +
        (finalEvent.message || "") +
        "\n次にやること: 下の一覧で現在のdigestを確認し、" +
        "変わっていなければ原因（接続・空き容量）を直してから" +
        "もう一度「更新する」を押してください。");
    }
    // 先に更新中を解いてから再取得しないと、描画された更新ボタンが
    // 無効のまま残り、再読み込みするまで次の更新を始められない。
    // 再取得失敗を黙って捨てると古いdigestの一覧が最新に見えるため、
    // 更新結果へ追記して区別する（成功時は再更新不要を明示）。
    modelsUpdating = false;
    try {
      await loadModels(true);
    } catch (e) {
      $("models-result").textContent +=
        "\n\nモデル一覧を再読み込みできませんでした: " + e.message +
        "。表示中の一覧は更新前のままです。「一覧を再読み込み」を" +
        "押してdigestを確認してください。" +
        (finalEvent.type === "done" && finalEvent.ok
          ? "更新自体は完了しているため、再更新は不要です。"
          : "再更新する前に、一覧で現在のdigestを確認してください。");
    }
  } catch (e) {
    // 接続失敗・応答不正などの例外でも進捗表示を「更新中」のまま
    // 残さず、失敗として閉じる。結果欄は呼び出し側が表示する。
    $("models-progress-text").textContent = "失敗";
    throw e;
  } finally {
    modelsUpdating = false;
    syncModelsButtons();
    // 取得失敗で一覧を差し替えられなかった場合も、更新中で止めた
    // ボタンは理由 title ごと戻し、元々理由付きで止まっていた
    // ボタンは再有効化しない。
    clearModelUpdateButtonsBusy();
    document.querySelectorAll("[data-model-update]:not([title])")
      .forEach((b) => { b.disabled = false; });
  }
}
// 一覧取得の失敗表示。既存の表が残っている場合は前回取得分で
// あることを明示し、最新の状態と誤認させない（タスクBC）。
function showModelsLoadError(e) {
  // 生エラーだけでは権限不足か接続失敗か、表示中が前回取得分かが
  // 分からない（タスクBN）。
  showError("models-result", new Error(
    "モデル一覧を取得できませんでした: " + e.message + "。" +
    ($("models-list").querySelector("table")
      ? "表示中の一覧は前回取得したままです。最新とは限りません。"
      : "") +
    "admin権限と接続を確認して、「一覧を再読み込み」または" +
    "「更新を確認」をもう一度押してください。"));
}
$("models-reload").onclick = () => {
  if (modelsLoading || modelsUpdating) return;
  loadModels(false).catch(showModelsLoadError);
};
$("models-check").onclick = () => {
  if (modelsLoading || modelsUpdating) return;
  show("models-result", "レジストリへ更新を確認中…");
  loadModels(true)
    .then((r) => {
      if (r) show("models-result",
        "更新確認が終わりました。" + modelsSummary(r.models) + "。");
    })
    .catch(showModelsLoadError);
};
window.addEventListener("hashchange", () => {
  if (location.hash === "#models")
    loadModels(false).catch(showModelsLoadError);
});
if (location.hash === "#models")
  loadModels(false).catch(showModelsLoadError);

loadAccountBadge();
loadStatus().then(() => { if (location.hash === "#flow-agent") return loadAgentJobs().catch(showAgentJobsLoadError); }).catch((e) => {
  // 初回状態取得の失敗を、開いていない設定節の結果欄へ生エラーで
  // 出しても気づけない。状態カード欄自体へ理由と次アクションを
  // 出す（タスクBN）。
  $("status-cards").textContent =
    "状態を取得できませんでした: " + e.message +
    "。接続とログイン・権限を確認して、「状態を更新」を押してください。";
});
