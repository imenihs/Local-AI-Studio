// 外部開発画面: 高度操作・GitHub出口（設計ID Rで分割）。
// 高度操作の意味欄。操作ごとに必要な欄だけを表示し、送信直前に
// サーバーの固定操作形式（SSH=params/files、エージェント=args）へ変換する。
// JSONを直接書かせず、不正・不足は送信前に明示エラーで止める。
const SSH_OP_FIELDS = {
  probe: [], repo_state: [], read_instructions: ["paths"],
  list_files: ["directory"], read_files: ["paths"],
  create_worktree: [], apply_files: ["files"], run_checks: ["profile"],
  collect_diff: [], remove_worktree: [], cancel_checks: [],
  cleanup_expired_worktrees: [],
};
const AGENT_OP_FIELDS = {
  probe: [], repo_state: ["workspace"],
  read_instructions: ["workspace", "paths"],
  list_files: ["workspace", "directory"],
  read_files: ["workspace", "worktree_id", "paths"],
  create_worktree: ["workspace", "worktree_id", "base_sha"],
  apply_files: ["worktree_id", "files"],
  run_checks: ["worktree_id", "profile"],
  collect_diff: ["worktree_id"], remove_worktree: ["worktree_id", "force"],
  cancel_checks: ["worktree_id"],
};
const SSH_OP_NOTES = {
  probe: "追加の引数はありません。",
  repo_state: "追加の引数はありません。",
  read_instructions: "対象パスは任意です。空欄ならルートの指示書だけを読みます。",
  list_files: "対象ディレクトリは任意です。",
  read_files: "対象ファイルパスが必須です。",
  create_worktree: "ジョブIDと基準SHAが必須です。",
  apply_files: "ジョブIDと基準SHA、適用ファイルが必須です。",
  run_checks: "ジョブIDとテストプロファイル名が必須です。",
  collect_diff: "ジョブIDが必須です。",
  remove_worktree: "ジョブIDが必須です。worktreeを破棄します。",
  cancel_checks: "ジョブIDが必須です。",
  cleanup_expired_worktrees: "追加の引数はありません。ジョブIDを入れるとそのジョブは破棄対象から除外されます。",
};
const AGENT_OP_NOTES = {
  probe: "追加の引数はありません。",
  repo_state: "ワークスペース名は任意です（登録が複数ある場合は必須）。",
  read_instructions: "ワークスペース名と対象パスは任意です。",
  list_files: "ワークスペース名と対象ディレクトリは任意です。",
  read_files: "対象ファイルパスが必須です。worktree IDを入れるとそのworktree内を読みます。",
  create_worktree: "worktree IDと基準SHAが必須です。",
  apply_files: "worktree IDと適用ファイルが必須です。",
  run_checks: "worktree IDとテストプロファイル名が必須です。",
  collect_diff: "worktree IDが必須です。",
  remove_worktree: "worktree IDが必須です。worktreeを破棄します。",
  cancel_checks: "worktree IDが必須です。",
};
function updateOpFields(prefix, spec, notes) {
  const operation = $(prefix + "-operation").value;
  const visible = new Set(spec[operation] || []);
  document.querySelectorAll("[data-" + prefix + "-field]").forEach((el) => {
    el.hidden = !visible.has(el.dataset[prefix + "Field"]);
  });
  $(prefix + "-op-note").textContent = notes[operation] || "";
}
// 入力検証で止めた欄をエラーへ持たせ、実行中の凍結を解いた後に
// aria-invalid とフォーカスで示せるようにする（タスクCC）。
// 結果欄の文言だけでは、どの欄を直すか探す必要があった。
const inputError = (message, field = null) => {
  const err = new Error("入力エラー: " + message);
  err.field = typeof field === "string" ? $(field) : field;
  return err;
};
function requireText(id, label) {
  const value = $(id).value.trim();
  if (!value) throw inputError(label + "を入力してください", id);
  return value;
}
function checkRelativePath(path, label, field = null) {
  if (path.includes("\\") || path.startsWith("/") || path.startsWith("-") ||
      /^[A-Za-z]:/.test(path) ||
      path.split("/").some((part) => ["", ".", ".."].includes(part))) {
    throw inputError(label + "は相対パス（/区切り、..なし）で入力してください: " + path, field);
  }
  return path;
}
function parsePaths(id, label, required) {
  const paths = $(id).value.split(/\r?\n/).map((line) => line.trim())
    .filter(Boolean);
  if (required && !paths.length) {
    throw inputError(label + "を1行に1つ入力してください", id);
  }
  if (paths.length > 8) throw inputError(label + "は最大8件です", id);
  paths.forEach((path) => checkRelativePath(path, label, id));
  if (new Set(paths).size !== paths.length) {
    throw inputError(label + "に重複があります", id);
  }
  return paths;
}
function optionalDirectory(id) {
  const value = $(id).value.trim();
  return value ? checkRelativePath(value, "対象ディレクトリ", id) : "";
}
function checkProfile(id) {
  const value = requireText(id, "テストプロファイル名");
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value)) {
    throw inputError("テストプロファイル名は英数字と - _（最大64文字）で入力してください", id);
  }
  return value;
}
function checkJobId(value, label, required, field = null) {
  if (!value && required) throw inputError(label + "を入力してください", field);
  if (value && !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value)) {
    throw inputError(label + "は英数字と - _（最大64文字）で入力してください", field);
  }
  return value;
}
function checkBaseSha(value, required, field = null) {
  const sha = value.trim().toLowerCase();
  if (!sha && required) throw inputError("基準SHAを入力してください", field);
  if (sha && !/^([0-9a-f]{40}|[0-9a-f]{64})$/.test(sha)) {
    throw inputError("基準SHAは40桁（または64桁）のフルSHAで入力してください", field);
  }
  return sha;
}
// 適用ファイル行。パス・内容・上書き前提を意味ごとに分ける。
function addApplyFileRow(containerId, focusPath = false) {
  const row = document.createElement("div");
  row.className = "apply-file-row";
  const make = (tag, className, labelText, attrs = {}) => {
    const label = document.createElement("label");
    label.textContent = labelText;
    const input = document.createElement(tag);
    input.className = className;
    Object.assign(input, attrs);
    label.append(input);
    row.append(label);
    return input;
  };
  const pathInput = make("input", "apply-path", "ファイルパス（相対パス）",
       { placeholder: "例: src/app.py" });
  const contentInput = make(
    "textarea", "apply-content", "ファイル内容（全文）", { rows: 6 });
  const expectedInput = make(
    "input", "apply-expected", "既存ファイルのSHA-256（上書き前提）",
    { placeholder: "64桁の16進数" });
  const absentLabel = document.createElement("label");
  absentLabel.className = "check";
  const absent = document.createElement("input");
  absent.type = "checkbox";
  absent.className = "apply-absent";
  absentLabel.append(absent, "新規ファイル（まだ存在しない）");
  row.append(absentLabel);
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "このファイルを削除";
  // 同じ削除ボタンが並ぶため、読み上げ名と title に対象パスを入れる。
  // 入力済みの行は確認なしに消さず、削除後は隣の行か追加ボタンへ
  // フォーカスを移して body へ落とさない（タスクAQ）。
  const syncRemoveLabel = () => {
    const path = pathInput.value.trim();
    remove.setAttribute("aria-label", path
      ? `適用ファイル「${path}」を削除` : "適用ファイル行を削除");
    remove.title = remove.getAttribute("aria-label");
  };
  pathInput.addEventListener("input", syncRemoveLabel);
  syncRemoveLabel();
  remove.onclick = () => {
    const path = pathInput.value.trim();
    const entered = path || contentInput.value.trim() ||
      expectedInput.value.trim() || absent.checked;
    if (entered && !confirm(
        `適用ファイル${path ? `「${path}」` : "行"}を削除しますか？` +
        "入力した内容は消えます。")) return;
    const focusTarget =
      row.nextElementSibling?.querySelector(".apply-path") ||
      row.previousElementSibling?.querySelector(".apply-path") ||
      $(containerId === "ssh-file-rows" ? "ssh-file-add" : "agent-file-add");
    row.remove();
    focusTarget.focus();
  };
  row.append(remove);
  $(containerId).append(row);
  if (focusPath) pathInput.focus();
}
function collectApplyFiles(containerId, absentKey) {
  const rows = [...$(containerId).querySelectorAll(".apply-file-row")];
  const files = [];
  for (const row of rows) {
    const path = row.querySelector(".apply-path").value.trim();
    const content = row.querySelector(".apply-content").value;
    const expected = row.querySelector(".apply-expected").value.trim()
      .toLowerCase();
    const absent = row.querySelector(".apply-absent").checked;
    if (!path && !content && !expected && !absent) continue;
    if (!path) throw inputError("適用ファイルのパスを入力してください", row.querySelector(".apply-path"));
    checkRelativePath(path, "適用ファイルのパス", row.querySelector(".apply-path"));
    if (expected && absent) {
      throw inputError(path + ": SHA-256と「新規ファイル」は同時に指定できません", row.querySelector(".apply-expected"));
    }
    if (!expected && !absent) {
      throw inputError(path + ": 既存ファイルのSHA-256か「新規ファイル」のどちらかを指定してください", row.querySelector(".apply-expected"));
    }
    if (expected && !/^[0-9a-f]{64}$/.test(expected)) {
      throw inputError(path + ": SHA-256は64桁の16進数で入力してください", row.querySelector(".apply-expected"));
    }
    const file = { path, content };
    if (expected) file.expected_sha256 = expected;
    file[absentKey] = absent;
    files.push(file);
  }
  const firstPath = rows[0]?.querySelector(".apply-path") || null;
  if (!files.length) throw inputError("適用ファイルを1件以上入力してください", firstPath);
  if (files.length > 8) throw inputError("適用ファイルは最大8件です", firstPath);
  const paths = files.map((file) => file.path);
  if (new Set(paths).size !== paths.length) {
    const dup = paths.find((path, i) => paths.indexOf(path) !== i);
    const dupRow = rows.filter((row) =>
      row.querySelector(".apply-path").value.trim() === dup)[1];
    throw inputError("適用ファイルのパスに重複があります",
                     dupRow?.querySelector(".apply-path") || firstPath);
  }
  return files;
}
function buildSshOperation() {
  const operation = $("ssh-operation").value;
  const jobRequired = ["create_worktree", "apply_files", "run_checks",
    "collect_diff", "remove_worktree", "cancel_checks"].includes(operation);
  const jobId = checkJobId($("ssh-job").value.trim(), "ジョブID", jobRequired, "ssh-job");
  const shaRequired = ["create_worktree", "apply_files"].includes(operation);
  const baseSha = checkBaseSha($("ssh-sha").value, shaRequired, "ssh-sha");
  const params = {};
  let files;
  if (operation === "read_instructions") {
    params.paths = parsePaths("ssh-paths", "対象ファイルパス", false);
  } else if (operation === "read_files") {
    params.paths = parsePaths("ssh-paths", "対象ファイルパス", true);
  } else if (operation === "list_files") {
    const directory = optionalDirectory("ssh-directory");
    if (directory) params.directory = directory;
  } else if (operation === "run_checks") {
    params.profile = checkProfile("ssh-profile");
  } else if (operation === "apply_files") {
    files = collectApplyFiles("ssh-file-rows", "expect_absent");
  }
  const payload = {
    target: requireText("ssh-target", "ターゲット"), operation,
    job_id: jobId || null, base_sha: baseSha || null, params,
  };
  if (files) payload.files = files;
  return payload;
}
function buildAgentJob() {
  const operation = $("agent-operation").value;
  const args = {};
  const workspace = $("agent-workspace").value.trim();
  const worktreeId = () => checkJobId(
    $("agent-worktree").value.trim(), "worktree ID", true, "agent-worktree");
  if (operation === "repo_state") {
    if (workspace) args.workspace = workspace;
  } else if (operation === "read_instructions") {
    if (workspace) args.workspace = workspace;
    args.files = parsePaths("agent-paths", "対象ファイルパス", false);
  } else if (operation === "list_files") {
    if (workspace) args.workspace = workspace;
    const directory = optionalDirectory("agent-directory");
    if (directory) args.directory = directory;
  } else if (operation === "read_files") {
    if (workspace) args.workspace = workspace;
    const worktree = $("agent-worktree").value.trim();
    if (worktree) args.worktree_id = checkJobId(worktree, "worktree ID", false, "agent-worktree");
    args.files = parsePaths("agent-paths", "対象ファイルパス", true);
  } else if (operation === "create_worktree") {
    if (workspace) args.workspace = workspace;
    args.worktree_id = worktreeId();
    args.base_sha = checkBaseSha($("agent-sha").value, true, "agent-sha");
  } else if (operation === "apply_files") {
    args.worktree_id = worktreeId();
    args.files = collectApplyFiles("agent-file-rows", "must_not_exist");
  } else if (operation === "run_checks") {
    args.worktree_id = worktreeId();
    args.profile = checkProfile("agent-profile");
  } else if (operation === "remove_worktree") {
    args.worktree_id = worktreeId();
    if ($("agent-force").checked) args.force = true;
  } else if (["collect_diff", "cancel_checks"].includes(operation)) {
    args.worktree_id = worktreeId();
  }
  return {
    agent_id: requireText("agent-id", "エージェントID"),
    operation, args,
  };
}
addApplyFileRow("ssh-file-rows");
addApplyFileRow("agent-file-rows");
$("ssh-file-add").onclick = () => addApplyFileRow("ssh-file-rows", true);
$("agent-file-add").onclick = () => addApplyFileRow("agent-file-rows", true);
$("ssh-operation").onchange = () =>
  updateOpFields("ssh", SSH_OP_FIELDS, SSH_OP_NOTES);
$("agent-operation").onchange = () =>
  updateOpFields("agent", AGENT_OP_FIELDS, AGENT_OP_NOTES);
updateOpFields("ssh", SSH_OP_FIELDS, SSH_OP_NOTES);
updateOpFields("agent", AGENT_OP_FIELDS, AGENT_OP_NOTES);
// 高度操作（SSH計画・SSH実行・エージェント投入）は実行系を含むため、
// 実行中は3ボタンとも止めて二重投入を防ぐ（タスクS）。投入成功後の
// 一覧再読込失敗は投入失敗と混同せず、成功表示へ追記する。
let advancedRunning = false;
const ADVANCED_BUTTONS = ["ssh-plan", "ssh-run", "agent-submit"];
// 対象が未登録・未選択・未入力の初期状態では高度操作を押しても
// エラーになるだけなので、接続確認・GitHub操作と同じく無効化して
// 理由を title で示す。状態取得・選択変更・入力・操作完了で再判定
// し、実行中は戻さない（タスクAP）。
function syncAdvancedButtons() {
  const noSsh = !$("ssh-target").value;
  const noAgent = !$("agent-id").value.trim();
  // 実行中は対象未準備の初期文言ではなく実行中であることを示す。
  // 適用ファイル行追加も同じ理由でそろえる（タスクAT）。
  for (const [id, label] of [["ssh-plan", "dry-run計画を実行"],
      ["ssh-run", "SSH操作を実行"]]) {
    $(id).disabled = advancedRunning || noSsh;
    $(id).title = advancedRunning ? "高度操作を実行中です"
      : noSsh ? "SSH接続先を登録して選択すると実行できます" : label;
  }
  $("agent-submit").disabled = advancedRunning || noAgent;
  $("agent-submit").title = advancedRunning ? "高度操作を実行中です"
    : noAgent ? "エージェントIDを入力すると投入できます" : "ジョブを投入";
  for (const id of ["ssh-file-add", "agent-file-add"]) {
    $(id).disabled = advancedRunning;
    $(id).title = advancedRunning
      ? "高度操作の実行中は適用ファイル行を追加できません"
      : "適用ファイル行を追加";
  }
}
syncAdvancedButtons();
// 高度操作は開始時点の入力で実行されるため、実行中に入力を変えると
// 結果と画面上の入力が食い違う。対象・操作・各欄・適用ファイル行と、
// 同じ対象欄を使う接続確認もまとめて固定する（タスクAH）。元々無効
// だった要素は完了後も無効のまま戻す。
const ADVANCED_INPUTS = ["ssh-target", "ssh-operation", "ssh-job",
  "ssh-sha", "ssh-paths", "ssh-directory", "ssh-profile", "ssh-file-add",
  "ssh-probe", "agent-id", "agent-operation", "agent-workspace",
  "agent-worktree", "agent-sha", "agent-paths", "agent-directory",
  "agent-profile", "agent-force", "agent-file-add", "agent-probe",
  "agent-probe-target", "agent-jobs-refresh"];
// 高度操作の失敗は生エラーだけにせず、操作名・対象と、書き込み系で
// 完了したかどうか不明な場合の確認手順を示す。入力検証で止まった
// 場合は送信前であることを nextAction 側でも示す（タスクBK）。
async function runAdvanced(resultId, label, run, note) {
  if (advancedRunning) return;
  for (const id of ADVANCED_INPUTS) $(id)?.removeAttribute("aria-invalid");
  document.querySelectorAll(
    "#ssh-file-rows [aria-invalid], #agent-file-rows [aria-invalid]")
    .forEach((el) => el.removeAttribute("aria-invalid"));
  if (sshProbeRunning || agentProbeRunning) {
    showError(resultId, new Error(
      "接続確認の実行中は高度操作を実行できません。確認が終わってからもう一度押してください"));
    return;
  }
  advancedRunning = true;
  ADVANCED_BUTTONS.forEach((id) => { $(id).disabled = true; });
  syncAdvancedButtons();
  syncProbeButtons();
  syncAgentJobsRefreshTitle();
  const frozen = [...ADVANCED_INPUTS.map((id) => $(id)),
    ...document.querySelectorAll(
      "#ssh-file-rows input,#ssh-file-rows textarea,#ssh-file-rows button," +
      "#agent-file-rows input,#agent-file-rows textarea," +
      "#agent-file-rows button,[data-cancel]")].filter((el) => el && !el.disabled);
  frozen.forEach((el) => { el.disabled = true; });
  $(resultId).setAttribute("aria-busy", "true");
  show(resultId, "実行中…完了するまで他の高度操作はできません。入力欄も固定しています。");
  let invalidField = null;
  try { await run(); }
  catch (e) {
    invalidField = e && e.field ? e.field : null;
    const inputOnly = String(e && e.message || "").startsWith("入力エラー");
    showError(resultId, new Error(label + "を実行できませんでした: " +
      e.message + "。" + (inputOnly
        ? "入力を直してからもう一度押してください。"
        : note)));
  }
  finally {
    advancedRunning = false;
    syncAdvancedButtons();
    frozen.forEach((el) => { el.disabled = false; });
    // 実行中に一覧が再描画された場合、作り直したキャンセルボタンは
    // 高度操作中として無効化されているため現在の行を戻す（タスクAJ）。
    document.querySelectorAll("[data-cancel]").forEach((b) => {
      if (!cancellingAgentJobs.has(b.dataset.cancel)) b.disabled = false;
    });
    syncProbeButtons();
    // 一覧更新の実行中に高度操作が始まった場合、更新ボタンは
    // frozen に入っていないため、ここで更新中かどうかから戻す。
    $("agent-jobs-refresh").disabled = agentJobsRefreshing;
    syncAgentJobsRefreshTitle();
    $(resultId).removeAttribute("aria-busy");
    // 検証は入力凍結中に行われるため、凍結を解いたここで対象欄へ
    // aria-invalid とフォーカスを付ける（タスクCC）。
    if (invalidField) {
      invalidField.setAttribute("aria-invalid", "true");
      invalidField.focus({ preventScroll: true });
    }
  }
}
$("ssh-plan").onclick = () => runAdvanced("ssh-result",
  "SSH計画（対象「" + ($("ssh-target").value || "未選択") + "」）", async () => {
    // dry-run計画は標準操作列の計画。対象パス・プロファイル欄の
    // 現在値をそのまま使い、ジョブID不足は送信前に明示する。
    const jobId = checkJobId($("ssh-job").value.trim(), "ジョブID", true, "ssh-job");
    const baseSha = checkBaseSha($("ssh-sha").value, false, "ssh-sha");
    show("ssh-result", requireResultObject(await post("/api/v1/remote/ssh/plan", {
      target: requireText("ssh-target", "ターゲット"), job_id: jobId,
      files: parsePaths("ssh-paths", "対象ファイルパス", false),
      profile: $("ssh-profile").value.trim() || null,
      base_sha: baseSha || null,
    }), "SSH計画"));
}, "計画の取得のみで、対象PCは変更されていません。接続と権限を確認して、もう一度押してください。");
$("ssh-run").onclick = () => runAdvanced("ssh-result",
  "SSH操作「" + $("ssh-operation").selectedOptions[0].textContent +
    "」（対象「" + ($("ssh-target").value || "未選択") + "」）",
  async () => {
    show("ssh-result", requireResultObject(await post(
      "/api/v1/remote/ssh/operation", buildSshOperation()), "SSH操作"));
  },
  "操作が完了したかどうかはこの表示だけでは分かりません。押し直す前に「状態を更新」と対象PCの状態を確認してください。");
$("agent-submit").onclick = () => runAdvanced("agent-result",
  "エージェントジョブ投入「" +
    $("agent-operation").selectedOptions[0].textContent +
    "」（エージェント「" + ($("agent-id").value.trim() || "未入力") + "」）",
  async () => {
    show("agent-result", requireResultObject(await post(
      "/api/v1/remote/agent/jobs", buildAgentJob()),
      "エージェントジョブ投入"));
    try { await loadAgentJobs(); }
    catch (e) {
      $("agent-result").textContent +=
        "\n\n投入は完了しましたが、ジョブ一覧を再読み込みできませんでした: " +
        e.message + "。「ジョブ一覧を更新」で確認してください。";
    }
  },
  "ジョブが投入されたかどうかはこの表示だけでは分かりません。押し直す前に「ジョブ一覧を更新」して投入済みか確認してください。");
// ジョブ一覧の手動更新は連打で重ねず、更新中は一覧へ aria-busy を
// 付ける。対象切替・画面遷移からの取得は世代番号で古い応答を
// 捨てるため、ここでは手動更新の二重実行だけを止める（タスクAG）。
// 高度操作中は更新を始めず、更新完了でも高度操作中はボタンを
// 再有効化しない。更新の失敗表示が高度操作の結果を上書きしたり、
// 逆に高度操作完了が更新中のボタンを戻したりしないため（タスクAO）。
let agentJobsRefreshing = false;
// ジョブ一覧更新が押せない理由（更新中・高度操作中）を title で示す。
function syncAgentJobsRefreshTitle() {
  $("agent-jobs-refresh").title = agentJobsRefreshing
    ? "ジョブ一覧を更新中です"
    : advancedRunning ? "高度操作の実行中はジョブ一覧を更新できません"
    : "ジョブ一覧を更新";
}
$("agent-jobs-refresh").onclick = async () => {
  if (agentJobsRefreshing || advancedRunning) return;
  agentJobsRefreshing = true;
  $("agent-jobs-refresh").disabled = true;
  syncAgentJobsRefreshTitle();
  $("agent-jobs").setAttribute("aria-busy", "true");
  try { await loadAgentJobs(); }
  catch (e) { showAgentJobsLoadError(e); }
  finally {
    agentJobsRefreshing = false;
    $("agent-jobs-refresh").disabled = advancedRunning;
    syncAgentJobsRefreshTitle();
    $("agent-jobs").removeAttribute("aria-busy");
  }
};
const isSha = (v) => /^[0-9a-fA-F]{40}$/.test((v || "").trim());
// 検証で止めた欄へ aria-invalid とフォーカスを付け、結果欄の
// 文言だけにしない。PRタイトル・PR番号は未入力のまま確認
// ダイアログを通ってサーバーの汎用エラーになっていたため、
// 確認前にここで止める（タスクCC）。
function ghGuard({ sha = false, baseSha = false, job = false,
                   prTitle = false, prNumber = false } = {}) {
  for (const id of ["github-source", "github-sha", "github-base-sha",
                    "github-job", "github-profile", "github-pr-title",
                    "github-pr-number"])
    $(id).removeAttribute("aria-invalid");
  const profile = $("github-profile").value.trim();
  const checks = [
    [!$("github-source").value, "github-source",
     "ソースが未登録です。登録済みソースを選択してください"],
    [sha && !isSha($("github-sha").value), "github-sha",
     "コミットSHAは40桁で入力してください"],
    [baseSha && !isSha($("github-base-sha").value), "github-base-sha",
     "基底SHAは40桁で入力してください"],
    [job && !$("github-job").value.trim(), "github-job",
     "ジョブIDを入力してください（検証記録の束縛に使います）"],
    [!!profile && !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(profile),
     "github-profile",
     "テストプロファイル名は英数字と - _（最大64文字）で入力してください（空欄なら default）"],
    [prTitle && !$("github-pr-title").value.trim(), "github-pr-title",
     "PRタイトルを入力してください"],
    [prNumber && (!Number.isInteger(Number($("github-pr-number").value)) ||
                  Number($("github-pr-number").value) < 1),
     "github-pr-number", "PR番号は1以上の整数で入力してください"],
  ];
  for (const [bad, id, message] of checks) {
    if (!bad) continue;
    $(id).setAttribute("aria-invalid", "true");
    $(id).focus({ preventScroll: true });
    return message;
  }
  return "";
}
for (const id of ["github-source", "github-sha", "github-base-sha",
                  "github-job", "github-profile", "github-pr-title",
                  "github-pr-number",
                  "ssh-job", "ssh-sha", "ssh-paths", "ssh-directory",
                  "ssh-profile", "agent-id", "agent-workspace",
                  "agent-worktree", "agent-sha", "agent-paths",
                  "agent-directory", "agent-profile"])
  $(id).addEventListener("input",
    (e) => e.target.removeAttribute("aria-invalid"));
document.addEventListener("input", (e) => {
  if (e.target.classList?.contains("apply-path") ||
      e.target.classList?.contains("apply-expected"))
    e.target.removeAttribute("aria-invalid");
});
// 検証と出口操作（ブランチ/PR/マージ/削除）は同じ入力（ソース・SHA・
// ジョブ・プロファイル等）を共有するため、どちらか実行中は両方の
// ボタンと入力欄を止める。検証中にマージしたり、実行中に入力を
// 変えて結果の対象を取り違えたりする経路を塞ぐ（タスクAB）。
let ghBusy = false;
const GH_BUTTONS = ["github-verify", "github-exit-status",
  "github-branch-create", "github-pr-create", "github-pr-merge",
  "github-branch-delete"];
const GH_INPUTS = ["github-source", "github-sha", "github-base-sha",
  "github-job", "github-profile", "github-pr-number", "github-pr-title",
  "github-pr-body", "github-merge-method"];
function setGhBusy(busy) {
  ghBusy = busy;
  // ソース未登録・未選択の初期状態では押してもエラーになるだけなので、
  // 接続確認と同じく無効化して理由を title で示す（タスクAM）。
  const noSource = !$("github-source").value;
  const ghLabels = {"github-verify": "取得して検証",
    "github-exit-status": "出口状態を確認",
    "github-branch-create": "固定作業ブランチを作成",
    "github-pr-create": "PRを作成", "github-pr-merge": "PRをマージ",
    "github-branch-delete": "固定作業ブランチを削除（マージ後）"};
  GH_BUTTONS.forEach((id) => {
    $(id).disabled = busy || noSource;
    // 実行中はソース未選択の初期文言ではなく実行中であることを示す。
    $(id).title = busy ? "GitHub操作を実行中です"
      : noSource ? "GitHubソースを登録して選択すると実行できます"
      : ghLabels[id];
  });
  GH_INPUTS.forEach((id) => { $(id).disabled = busy; });
  if (busy) $("github-result").setAttribute("aria-busy", "true");
  else $("github-result").removeAttribute("aria-busy");
}
function syncGhButtons() { if (!ghBusy) setGhBusy(false); }
$("github-source").addEventListener("change", syncGhButtons);
syncGhButtons();
$("github-verify").onclick = async () => {
  if (ghBusy) return;
  const problem = ghGuard({ sha: true, job: true });
  if (problem) { showError("github-result", new Error(problem)); return; }
  try {
    const selection = githubSelection();
    githubVerification = null; updateStepBadges();
    setGhBusy(true);
    show("github-result", "指定コミットを検証中…");
    const result = requireResultObject(await post("/api/v1/remote/github/verify", {
      source: $("github-source").value, sha: $("github-sha").value,
      job_id: $("github-job").value, profile: $("github-profile").value || "default",
    }), "GitHub検証");
    if (result.verification != null &&
        (typeof result.verification !== "object" ||
         Array.isArray(result.verification)))
      throw new Error("GitHub検証の応答を読み取れませんでした");
    const v = result.verification || {};
    if (v.passed === true && v.status === "pass") githubVerification = selection;
    updateStepBadges();
    show("github-result", (githubVerification ? "検証合格" : "検証未合格（" + (v.status || "不明") + "）") + "\n\n" + JSON.stringify(result, null, 2));
  } catch (e) {
    // 生エラーだけでは、どのソース・SHA・ジョブの検証が成立して
    // いないか分からない。検証済み表示は開始時に消してあるため、
    // PR・マージへ進まず再検証する手順まで示す（タスクBJ）。
    showError("github-result", new Error(
      "GitHub検証を実行できませんでした（ソース「" +
      $("github-source").value + "」/ SHA " + $("github-sha").value +
      " / ジョブ " + $("github-job").value + "）: " + e.message +
      "。検証合格は成立していません。入力と接続・権限を確認して、" +
      "もう一度「取得して検証」を押してください。"));
  } finally { setGhBusy(false); }
};

// B方式の出口実行。書き込み系は確認ダイアログを経て confirm=true で送る。
// サーバー側でも allow_github_write + confirm が必須で、競合・検証不合格・
// 先端不一致は明示エラーになる（自動解決・上書きはしない）。
const ghCommon = () => ({
  source: $("github-source").value,
  job_id: $("github-job").value,
  profile: $("github-profile").value || "default",
});
async function ghExit(path, data, confirmText, guard = {}) {
  // 出口操作はブランチ作成・PR作成/マージ/削除を含むため、実行中は
  // 全ボタンを止めて二重送信（PRの二重作成試行など）を防ぐ。
  if (ghBusy) return;
  const problem = ghGuard(guard);
  if (problem) { showError("github-result", new Error(problem)); return; }
  if (confirmText && !confirm(confirmText)) return;
  setGhBusy(true);
  show("github-result", "実行中…完了するまで他の出口操作はできません。");
  // 失敗時に操作名と対象、書き込み系では完了したかどうか不明な
  // 場合があることを示す。確認せず押し直すとPR等の二重作成を
  // 招くため、先に出口状態で確認する手順を添える（タスクBJ）。
  const ghLabels = {
    "/api/v1/remote/github/exit-status": "出口状態の確認",
    "/api/v1/remote/github/branch/create": "固定作業ブランチの作成",
    "/api/v1/remote/github/pull-request/create": "PRの作成",
    "/api/v1/remote/github/pull-request/merge": "PRのマージ",
    "/api/v1/remote/github/branch/delete": "固定作業ブランチの削除",
  };
  const ghLabel = ghLabels[path] || "GitHub出口操作";
  const ghWrite = path !== "/api/v1/remote/github/exit-status";
  try {
    show("github-result", requireResultObject(await post(path, data), ghLabel));
  } catch (e) {
    showError("github-result", new Error(
      ghLabel + "を実行できませんでした（ソース「" +
      $("github-source").value + "」）: " + e.message + "。" +
      (ghWrite
        ? "操作が完了したかどうかはこの表示だけでは分かりません。" +
          "押し直す前に「出口状態を確認」で現在の状態を確認してください。"
        : "出口状態は確認できていません。接続と権限を確認して、" +
          "もう一度「出口状態を確認」を押してください。")));
  }
  finally {
    setGhBusy(false);
  }
}
$("github-exit-status").onclick = () => ghExit(
  "/api/v1/remote/github/exit-status",
  { source: $("github-source").value,
    job_id: $("github-job").value || null,
    profile: $("github-profile").value || "default" });
$("github-branch-create").onclick = () => ghExit(
  "/api/v1/remote/github/branch/create",
  { source: $("github-source").value, base_sha: $("github-base-sha").value,
    job_id: $("github-job").value, confirm: true },
  "固定作業ブランチを基底SHAから作成しますか？\n同名ブランチがある場合は上書きせず停止します。",
  { baseSha: true, job: true });
$("github-pr-create").onclick = () => ghExit(
  "/api/v1/remote/github/pull-request/create",
  { ...ghCommon(), sha: $("github-sha").value,
    title: $("github-pr-title").value, body: $("github-pr-body").value,
    confirm: true },
  "検証合格SHAでPRを作成しますか？\n検証記録（SHA＋ジョブID）が本文へ添付されます。",
  { sha: true, job: true, prTitle: true });
$("github-pr-merge").onclick = () => ghExit(
  "/api/v1/remote/github/pull-request/merge",
  { ...ghCommon(), pr_number: Number($("github-pr-number").value),
    sha: $("github-sha").value, method: $("github-merge-method").value,
    confirm: true },
  "PRをマージしますか？\n競合がある場合は自動解決せず停止します。マージ後はマージ後SHAの再検証が必要です。",
  { sha: true, job: true, prNumber: true });
$("github-branch-delete").onclick = () => ghExit(
  "/api/v1/remote/github/branch/delete",
  { source: $("github-source").value, sha: $("github-sha").value || null,
    job_id: $("github-job").value || null, confirm: true },
  "固定作業ブランチを削除しますか？\nマージ済み証拠がある場合だけ削除し、次回は同名で作り直します。");

