// 外部プロジェクト開発画面。状態確認と許可範囲内の操作を行う。
// 設定変更は remote-settings.js 側で、許可ネットワーク直接アクセス、
// または admin ロールでログインした場合だけ可能（サーバー側で判定）。
"use strict";

const $ = (id) => document.getElementById(id);
// 方式ごとに表示を切り替える。URLのハッシュで戻る・進む・直リンクも機能する。
function activateRemotePanel() {
  const panels = [...document.querySelectorAll(".remote-panel")];
  const requested = location.hash.slice(1);
  const selected = panels.some(p => p.id === requested) ? requested : "status";
  panels.forEach(p => { p.hidden = p.id !== selected; });
  document.querySelectorAll("[data-panel]").forEach(a => {
    if (a.dataset.panel === selected) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}
window.addEventListener("hashchange", () => { activateRemotePanel(); window.scrollTo(0,0); });
activateRemotePanel();
// スキップリンクをハッシュ遷移にすると表示中パネルが概要へ戻って
// しまうため、ハッシュを変えずに本文へフォーカスだけ移す。
document.querySelector(".skipLink")?.addEventListener("click", e => {
  e.preventDefault();
  $("mainContent")?.focus();
});
const htmlText = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function fillSelect(id, entries) {
  const el = $(id), before = el.value;
  el.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
  if (entries.some(([value]) => value === before)) el.value = before;
}
function agentLabel(a) {
  if (a.revoked_at) return "失効済み";
  if (a.online === true) return "オンライン";
  return a.last_seen_at ? "オフライン" : "未接続";
}
function agentAgeText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  if (seconds < 60) return "約" + Math.floor(seconds) + "秒前";
  if (seconds < 3600) return "約" + Math.floor(seconds / 60) + "分前";
  if (seconds < 86400) return "約" + Math.floor(seconds / 3600) + "時間前";
  return "約" + Math.floor(seconds / 86400) + "日前";
}
function agentLastSeen(a) {
  if (!a.last_seen_at) return "—";
  const when = new Date(a.last_seen_at * 1000).toLocaleString("ja-JP");
  // サーバー算出の stale_seconds で鮮度を添える。絶対時刻だけでは
  // 「たった今」か「数日前」か一目で分からない（タスクBD）。
  const stale = Number.isFinite(a.stale_seconds) ? a.stale_seconds
    : (Date.now() / 1000 - a.last_seen_at);
  const age = agentAgeText(stale);
  return age ? when + "（" + age + "）" : when;
}
const show = (id, value) => {
  $(id).textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
};
// 高度操作・GitHub出口の応答が壊れていると "null" 等を成功表示
// として出し、完了したかどうか分からないまま再実行を招いた。
// 表示前に検証し、既存の失敗案内（完了不明・確認手順）へ回す
// （タスクBY）。
function requireResultObject(value, label) {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new Error(label + "の応答を読み取れませんでした");
  return value;
}

// 公開パス配下（中継経由）でも動くよう、API は画面の場所を基準にする。
const appBase = new URL(".", location.href).pathname;
const appPath = (path) => appBase + path.replace(/^\//, "");
const remoteWeb = appBase !== "/";
// ブラウザ認証: 直接アクセスでは '/' や '/dev' と同じ localai_key を使う。
// 中継経由（remoteWeb）では Bearer キーを送らず、ユーザーログイン
// セッションに任せる（設定変更は admin ロールの場合だけサーバーが許可）。
// 直接アクセスでキーが無い・失効している場合は 401 を受けて一度だけ
// 入力を求め、sessionStorage に保持して再試行する。
let apiKey = remoteWeb ? "" : (sessionStorage.getItem("localai_key") ||
  localStorage.getItem("localai_key") || "");
let keyPrompt = null;

function askKey() {
  // 状態取得と設定取得が同時に401になっても入力は1回だけにする。
  if (!keyPrompt) {
    keyPrompt = Promise.resolve().then(() => {
      const entered = remoteWeb ? "" : (prompt(
        "Local AI Studio の APIキー（api-key.txt の値）を入力してください。ユーザーログイン済みの場合はキャンセルして、トップ画面（/）でログインしてください") || "").trim();
      if (entered) {
        apiKey = entered;
        sessionStorage.setItem("localai_key", entered);
      }
      return entered;
    }).finally(() => { keyPrompt = null; });
  }
  return keyPrompt;
}

// detailは文字列とは限らない（入力検証エラーは[{loc,msg}]）。
// そのままErrorへ渡すと「[object Object]」になるため項目名付きで整える。
function detailText(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => {
      if (typeof item === "string") return item;
      const field = Array.isArray(item?.loc)
        ? item.loc.filter((x) => x !== "body").join(".") : "";
      const message = item?.msg || item?.message || "";
      return message ? (field ? field + ": " + message : message) : "";
    }).filter(Boolean).join("／");
  }
  if (detail && typeof detail === "object")
    return detail.msg || detail.message || "";
  return "";
}

// detailが無い応答でも権限不足・対象なし・競合を「HTTP 403 Forbidden」
// 等の生表示にせず確認先を示す。HTTP番号は残し、次アクション判定
// （nextAction の 403 等）も効くようにする（タスクBP）。
function httpErrorText(status) {
  if (status === 401) return "認証が必要です。ログインとAPIキーを確認してください。（HTTP 401）";
  if (status === 403) return "この操作を行う権限がありません。ログイン中のアカウントと権限を確認してください。（HTTP 403）";
  if (status === 404) return "対象が見つかりませんでした。削除済みか、表示が古い可能性があります。「状態を更新」で確認してください。（HTTP 404）";
  if (status === 409) return "ほかの操作と競合しました。「状態を更新」で現在の状態を確認してからもう一度お試しください。（HTTP 409）";
  if (status === 429) return "混み合っています。時間をおいてもう一度お試しください。（HTTP 429）";
  if (status >= 500) return "サーバー側でエラーが発生しました。時間をおいてもう一度お試しください。（HTTP " + status + "）";
  return "通信エラー（HTTP " + status + "）";
}
async function api(path, options = {}, retried = false) {
  const headers = { ...(options.headers || {}),
    ...(apiKey ? { Authorization: "Bearer " + apiKey } : {}) };
  let res;
  try {
    res = await fetch(appPath(path), { ...options, headers });
  } catch (e) {
    // 再起動中・停止中・ネットワーク切断では fetch 自体が失敗する。
    // 生の "Failed to fetch" では原因も次の行動も分からないため言い換える。
    const err = new Error("サーバーに接続できませんでした。" +
      "アプリが再起動中または停止しているか、ネットワークが切れている" +
      "可能性があります（" + (e && e.message ? e.message : e) + "）");
    err.connection = true;
    throw err;
  }
  if (res.status === 401 && !retried && await askKey()) {
    return api(path, options, true);
  }
  if (res.status === 204) return {};
  let body;
  try {
    body = await res.json();
  } catch {
    // 成功応答が壊れているのを {} に化かすと、キャンセル等が
    // "{}" の成功表示になった。エラー応答だけ従来どおり
    // HTTP番号から案内を作る（タスクCB）。
    if (res.ok) {
      const err = new Error("サーバー応答を読み取れませんでした。" +
        "接続を確認してもう一度お試しください。");
      err.status = res.status;
      throw err;
    }
    body = {};
  }
  if (!res.ok) {
    // 502/503/504 は中継・プロキシがアプリへ届かなかった応答で、
    // アプリ側のエラー文は入っていない。再起動の瞬間に起きやすい。
    const gateway = [502, 503, 504].includes(res.status) &&
      !body.detail && !body.error;
    const err = new Error(detailText(body.detail) || body.error || (gateway
      ? "サーバーに接続できませんでした（HTTP " + res.status + "）。" +
        "アプリが再起動中または停止している可能性があります"
      : httpErrorText(res.status)));
    err.status = res.status;
    err.code = body.code || (gateway ? "SERVER_UNREACHABLE" : null);
    err.connection = gateway;
    throw err;
  }
  return body;
}
const post = (path, data) => api(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(data),
});
// アカウント共通表示（担当AO）。メイン画面（担当AL/AK）と同じ主体・
// role・期限の文言契約で /api/auth/me を表示する。新規共有JSは公開
// ページ列挙（app.py/mcp_gateway.py）と配信経路の変更が要るため作らず、
// dev/remote 両画面に同じ DOM id・文言で置き、テストで parity を固定する。
// 取得失敗で画面本体を止めず、前主体の表示を残さない。username は
// textContent 経由でのみ表示する（innerHTML を使わない）。
let accountExpiresAt = null, accountTimer = null;
let accountLabel = "主体を確認中…";
let accountBadgeTicket = 0;
const accountRoleLabel = (role) =>
  ({ admin: "管理者", operator: "開発者", chat: "チャット利用者" })[role] || "不明";
// 主体情報の応答が壊れていると username 等が [object Object] や
// undefined で表示された。表示前に検証し、既存の取得失敗案内へ
// 回す（タスクBZ）。
const validAccountMe = (me) => !!me && typeof me === "object" &&
  !Array.isArray(me) && typeof me.kind === "string" && !!me.kind &&
  typeof me.role === "string" && !!me.role &&
  (me.username == null || typeof me.username === "string") &&
  (!["user", "gateway_user"].includes(me.kind) || !!me.username) &&
  (me.categories == null || (Array.isArray(me.categories) &&
    me.categories.every((k) => typeof k === "string")));
function accountRemaining(seconds) {
  if (seconds <= 0) return "期限切れ";
  const total = Math.ceil(seconds);
  if (total < 60) return "あと約" + total + "秒";
  const minutes = Math.ceil(total / 60);
  if (minutes < 60) return "あと約" + minutes + "分";
  const hours = Math.floor(minutes / 60), rest = minutes % 60;
  return "あと約" + hours + "時間" + (rest ? rest + "分" : "");
}
function renderAccountBadge() {
  const el = $("accountBadge");
  if (!el) return;
  if (!accountExpiresAt) {
    el.textContent = accountLabel;
    el.classList.remove("warn");
    el.title = accountLabel.startsWith("主体表示の取得失敗")
      ? accountLabel : "ログイン主体・ロール・セッション期限";
    return;
  }
  const seconds = (accountExpiresAt - Date.now()) / 1000;
  if (seconds <= 0) {
    el.textContent = accountLabel + " / セッション期限切れ。再度ログインしてください";
    el.classList.add("warn");
    if (accountTimer) { clearInterval(accountTimer); accountTimer = null; }
    return;
  }
  const until = new Date(accountExpiresAt).toLocaleTimeString("ja-JP",
    { hour: "2-digit", minute: "2-digit" });
  const warn = seconds <= 30*60;
  el.classList.toggle("warn", warn);
  const label = accountLabel + " / " +
    (warn ? "まもなくセッション期限切れ " : "セッション期限 ") + until +
    "（" + accountRemaining(seconds) + "）" +
    (warn ? "。再ログインで延長できます" : "");
  if (el.textContent !== label) el.textContent = label;
  el.title = "セッション期限: " + new Date(accountExpiresAt).toLocaleString("ja-JP");
}
function setAccountBadge(me) {
  const individual = !!me && (me.kind === "user" || me.kind === "gateway_user") && !!me.username;
  const shared = !!me && ["api_key", "gateway_key", "mcp_key"].includes(me.kind);
  if (individual) {
    accountLabel = me.username + " / " +
      (me.kind === "gateway_user" ? "中継ユーザー" : "直接ユーザー") + " / " +
      accountRoleLabel(me.role) + " (" + me.role + ")";
  } else if (shared) {
    accountLabel = "共有キー接続 / 個別アカウントではありません / " +
      accountRoleLabel(me.role) + "相当 (" + me.role + ")";
  } else if (me) {
    accountLabel = "認証方式不明 / 権限を確認できません";
  } else {
    accountLabel = "未ログイン / 認証が必要";
  }
  // 残り秒数を優先し、ブラウザとサーバの時計ずれで残り時間がずれないようにする。
  const remain = me?.session_expires_in_seconds, at = me?.session_expires_at;
  if (typeof remain === "number" && Number.isFinite(remain) && remain > 0) {
    accountExpiresAt = Date.now() + remain * 1000;
  } else if (typeof at === "number" && Number.isFinite(at) && at > 0) {
    accountExpiresAt = at * 1000;
  } else {
    accountExpiresAt = null;
  }
  if (!accountExpiresAt && me) {
    accountLabel += " / セッション期限: 表示なし（中継・共有キーのため）";
  }
  if (accountTimer) { clearInterval(accountTimer); accountTimer = null; }
  renderAccountBadge();
  if (accountExpiresAt) accountTimer = setInterval(renderAccountBadge, 1000);
}
async function loadAccountBadge() {
  // 古い取得結果・失敗で新しい主体表示を上書きしない（タスクZ）。
  const ticket = ++accountBadgeTicket;
  try {
    const me = await api("/api/auth/me");
    if (ticket !== accountBadgeTicket) return;
    if (!validAccountMe(me))
      throw new Error("アカウント情報の応答を読み取れませんでした");
    setAccountBadge(me);
  } catch (e) {
    if (ticket !== accountBadgeTicket) return;
    if (e.status === 401) {
      setAccountBadge(null);
    } else {
      accountExpiresAt = null;
      if (accountTimer) { clearInterval(accountTimer); accountTimer = null; }
      accountLabel = "主体表示の取得失敗: " + e.message +
        "。ログイン主体と権限は確認できていません。" +
        "接続を確認して「状態を更新」を押してください";
      renderAccountBadge();
    }
  }
}
// 背景タブではタイマーが間引かれるため、戻った時点で即時再描画する。
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) renderAccountBadge();
});


// エラー時に「次にやること」を添える。サーバーの文言だけでは次の一手が
// 分からないため、代表的な失敗を手順へ対応付ける（判定は表示専用で、
// 権限・成否の最終判定はサーバー側のまま）。
function nextAction(message) {
  const m = String(message || "");
  const rules = [
    [/サーバーに接続できませんでした|HTTP 50[234]/, "数十秒待ってから「状態を更新」などで再確認してください。作成・保存などの操作は、実行されたかどうかを状態表示で確認してから再実行してください（届いていた場合の二重実行を避けるため）。戻らない場合はアプリが起動しているか確認してください。"],
    [/401|Unauthorized|APIキー/, "トップ画面（/）でログインし直すか、APIキー設定を確認してください。"],
    [/403|Forbidden|許可ネットワーク|admin/, "設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセスか、adminロールでのログインが必要です。トップ画面でadminログインしてから開き直してください。"],
    [/無効です|有効化/, "該当方式の「有効化」チェックを入れて「設定を保存」を押してから、もう一度実行してください。"],
    [/未登録|登録されていません|not found|見つかりません/i, "手順1で登録して「一覧へ追加」→手順2で保存まで済んでいるか確認してください。"],
    [/host key|known_hosts|ホスト鍵/i, "対象PCのホスト鍵が未登録か変わっています。このPCのターミナルで一度 ssh 接続して鍵を確認・登録してから再実行してください。"],
    [/Permission denied|認証|鍵ファイル|key_file|identity/i, "ユーザー名と鍵ファイルパス（~/.ssh/config の User / IdentityFile と同じか）、対象PC側に公開鍵が登録されているかを確認してください。"],
    [/timed out|timeout|接続できません|Connection refused|unreachable|名前解決/i, "ホスト（IP）とポートが正しいか、対象PCが起動してSSHが待ち受けているか、LAN/VPNに接続できているかを確認してください。"],
    [/入力エラー/, "エラー文に示した欄を直してから、もう一度実行してください。送信はまだ行われていません。"],
    [/SHA|40桁/, "コミットSHAは40桁のフルSHAで入力してください（短縮形は使えません）。"],
    [/競合|CONFLICTING|DIRTY|mergeable/i, "競合は自動解決しません。GitHub上で競合を解消し、新しい先端SHAを再検証してから進めてください。"],
    [/gh |gh CLI|auth login/i, "このPCで gh auth login が済んでいるか、git の認証（SSH鍵／資格情報ヘルパー）が通るかを確認してください。"],
    [/検証.*(不合格|記録|合格)|not_run/, "先に「取得して検証」で対象SHA＋ジョブIDの合格記録を作ってください。未実施・不合格のままPR・マージはできません。"],
  ];
  for (const [pattern, hint] of rules) {
    if (pattern.test(m)) return hint;
  }
  return "入力値と手順の進み具合（上部のバッジ）を確認し、直してから再実行してください。";
}
function showError(id, error) {
  const message = String(error && error.message ? error.message : error);
  show(id, message + "\n\n次にやること: " + nextAction(message));
}

// 進み具合バッジ。登録・有効化は状態から自動判定し、接続確認だけは
// この画面で成功した時点で「済」にする（サーバーに履歴は残らないため）。
let lastStatus = null;
// 状態・ジョブ・バックアップ取得の世代番号。更新を重ねたとき、遅れて
// 返った古い応答（や古い失敗）が新しい表示を上書きしないようにする。
let statusLoadTicket = 0;
let agentJobsLoadTicket = 0;
// キャンセル実行中のジョブ。一覧を再描画しても同じジョブの
// キャンセルボタンが再有効化されて二重に送られないようにする（タスクAI）。
const cancellingAgentJobs = new Set();
let backupLoadTicket = 0;
let sshProbeTarget = null;
let agentProbeTarget = null;
let githubVerification = null;
function updateStepBadges() {
  const s = lastStatus || {};
  const done = {
    "ssh-1": (s.ssh_targets || []).length > 0,
    "ssh-2": !!s.ssh_enabled,
    "ssh-3": !!s.ssh_enabled && !!$("ssh-target").value && sshProbeTarget === $("ssh-target").value,
    "agent-1": !!s.agent_enabled,
    "agent-2": (s.agents || []).some((a) => a.agent_id && !a.revoked_at),
    "agent-3": !!s.agent_enabled && !!$("agent-probe-target").value && agentProbeTarget === $("agent-probe-target").value,
    "gh-1": (s.github_sources || []).length > 0,
    "gh-2": !!s.github_enabled,
    "gh-3": !!s.github_enabled && githubVerification !== null && githubVerification === githubSelection(),
  };
  document.querySelectorAll("[data-step]").forEach((li) => {
    const badge = li.querySelector(".badge");
    if (!badge) return;
    const isDone = !!done[li.dataset.step];
    badge.textContent = isDone ? "確認済" : (li.dataset.step.endsWith("-3") ? "未確認" : "未設定");
    badge.className = "badge " + (isDone ? "done" : "todo");
  });
}

function githubSelection() { return JSON.stringify([$("github-source").value, $("github-sha").value.trim().toLowerCase(), $("github-job").value.trim(), $("github-profile").value || "default"]); }
function card(title, enabled, detail) {
  return `<div class="card"><strong>${title}</strong><br>` +
    `<span class="${enabled ? "on" : "off"}">${enabled ? "有効" : "無効"}</span>` +
    `<br>${detail}</div>`;
}

async function loadStatus() {
  const ticket = ++statusLoadTicket;
  let s;
  try { s = await api("/api/v1/remote/status"); }
  catch (e) { if (ticket !== statusLoadTicket) return null; throw e; }
  if (ticket !== statusLoadTicket) return null;
  // 応答が壊れていると生の英語エラーや途中まで描画された状態に
  // なり、lastStatus だけ壊れた値で置き換わった。代入前に
  // 検証して前回分を残す（タスクBU）。
  if (!s || typeof s !== "object" || !Array.isArray(s.ssh_targets)
      || s.ssh_targets.some(n => typeof n !== "string")
      || !Array.isArray(s.github_sources)
      || s.github_sources.some(n => typeof n !== "string")
      || !Array.isArray(s.agents)
      || s.agents.some(a => !a || typeof a !== "object")
      || typeof s.ssh_enabled !== "boolean"
      || typeof s.agent_enabled !== "boolean"
      || typeof s.github_enabled !== "boolean"
      || typeof s.host_test_execution_enabled !== "boolean")
    throw new Error("状態の応答を読み取れませんでした");
  lastStatus = s;
  const agents = (s.agents || []).filter(a => a.agent_id);
  const active = agents.filter(a => !a.revoked_at);
  const listError = (s.agents || []).some(a => a.error);
  const next = (flow, label) => '<a href="#' + flow + '">' + label + ' →</a>';
  $("status-cards").innerHTML =
    card("SSH接続", s.ssh_enabled, "登録 " + s.ssh_targets.length + " 件<br>" + next("flow-ssh", "接続先を管理")) +
    card("エージェント", s.agent_enabled, (listError ? "端末一覧の取得失敗" :
      "登録 " + active.length + " 台 / オンライン " + active.filter(a => a.online === true).length + " 台")
      + "<br>" + next("flow-agent", "端末を管理")) +
    card("GitHub", s.github_enabled, "登録 " + s.github_sources.length + " 件<br>" + next("flow-github", "リポジトリを管理")) +
    card("ホスト試験実行", s.host_test_execution_enabled, "実行許可の状態。接続・試験の成功を示すものではありません。");
  for (const [id, enabled] of [["ssh-state",s.ssh_enabled],["agent-state",s.agent_enabled],["github-state",s.github_enabled]]) {
    $(id).textContent = enabled ? "方式：有効" : "方式：無効";
    $(id).className = "badge " + (enabled ? "done" : "todo");
  }
  fillSelect("ssh-target", s.ssh_targets.map(n => [n,n]));
  fillSelect("github-source", s.github_sources.map(n => [n,n]));
  fillSelect("agent-probe-target", active.map(a => [a.agent_id, a.name || a.agent_id]));
  syncProbeButtons();
  syncGhButtons();
  syncAdvancedButtons();
  $("agents").innerHTML = listError ? "<p class='fail'>端末一覧を取得できません。状態を更新してください。</p>" : agents.length
    ? "<table><caption>登録端末の一覧</caption><tr><th scope='col'>名前</th><th scope='col'>接続状態</th><th scope='col'>最終通信</th></tr>" +
      agents.map(a => "<tr><td>" + htmlText(a.name || a.agent_id) + "</td><td>" + htmlText(agentLabel(a))
      + "</td><td>" + htmlText(agentLastSeen(a)) + "</td></tr>").join("") + "</table>"
    : "<p class='note'>登録端末はありません。下の「＋ 端末を登録・配置バンドルを発行」から登録してください。</p>";
  if (typeof configEditable !== "undefined" && !configEditable) {
    $("ssh-target-list").textContent = s.ssh_targets.join("、") ||
      "登録なし。現在の権限では登録できません。設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセスか、adminロールでのログインが必要です。";
    $("github-source-list").textContent = s.github_sources.join("、") ||
      "登録なし。現在の権限では登録できません。設定変更は許可ネットワーク（localhost/LAN/VPN）直接アクセスか、adminロールでのログインが必要です。";
  }
  if (typeof configEditable !== "undefined" && configEditable) {
    if (listError) $("settings-agents").textContent = "端末一覧の取得に失敗しました。";
    else renderSettingsAgents(agents);
  }
  updateStepBadges();
}
// 端末ジョブ一覧の取得失敗は生エラーだけにせず、表示中が前回取得分
// か切替前の端末分か初回未表示かと、次アクションを示す（タスクBH）。
let agentJobsLoadedFor = null;
function showAgentJobsLoadError(e) {
  const selected = $("agent-probe-target").value;
  showError("agent-result", new Error(
    "この端末のジョブ一覧を取得できませんでした: " + e.message + "。" +
    (agentJobsLoadedFor && agentJobsLoadedFor !== selected
      ? "表示中の一覧は切替前の端末のままで、選択中の端末のものではありません。"
      : agentJobsLoadedFor
        ? "表示中の一覧は前回取得したままで、最新とは限りません。"
        : "一覧はまだ表示できていません。") +
    "接続と権限を確認して、「ジョブ一覧を更新」を押して再試行してください。"));
}
async function loadAgentJobs() {
  const ticket = ++agentJobsLoadTicket;
  const selected = $("agent-probe-target").value;
  if (!selected) { agentJobsLoadedFor = null; $("agent-jobs").textContent = "登録端末がありません。手順1で端末を登録してから選択してください。"; return; }
  let response;
  try { response = await api("/api/v1/remote/agent/jobs?limit=50"); }
  catch (e) { if (ticket !== agentJobsLoadTicket) return; throw e; }
  if (ticket !== agentJobsLoadTicket || $("agent-probe-target").value !== selected) return;
  // jobs が無い応答を「ジョブはまだありません」と誤表示し、
  // 取得済みの印だけ立てないよう検証する（タスクBU）。
  if (!response || typeof response !== "object"
      || !Array.isArray(response.jobs)
      || response.jobs.some(j => !j || typeof j !== "object"
          || typeof j.job_id !== "string"
          || typeof j.operation !== "string"
          || typeof j.status !== "string"
          || typeof j.agent_id !== "string"))
    throw new Error("端末ジョブ一覧の応答を読み取れませんでした");
  const jobs = response.jobs.filter(j => j.agent_id === selected);
  const probe = jobs.find(j => j.operation === "probe" && j.agent_id === selected);
  agentProbeTarget = probe && probe.status === "done" && probe.result?.ok === true ? selected : null;
  updateStepBadges();
  const cls = (j) => j.status === "done" ? "pass"
    : (j.status === "failed" || j.status === "cancelled") ? "fail" : "notrun";
  const jobStatusLabels = { pending: "待機中", leased: "貸出中",
    running: "実行中", done: "完了", failed: "失敗", cancelled: "中止" };
  $("agent-jobs").innerHTML = jobs.length
    ? "<table><caption>この端末のジョブ一覧</caption><tr><th scope='col'>ジョブ</th><th scope='col'>操作</th><th scope='col'>状態</th><th scope='col'>キャンセル</th></tr>" +
      jobs.map((j) => `<tr><td>${htmlText(j.job_id)}</td><td>${htmlText(j.operation)}</td>` +
        `<td class="${cls(j)}">${htmlText(jobStatusLabels[j.status] ? jobStatusLabels[j.status] + "（" + j.status + "）" : j.status)}</td>` +
        `<td>${["pending","leased","running"].includes(j.status) ? '<button data-cancel="' + htmlText(j.job_id) + '" data-operation="' + htmlText(j.operation) + '"' + ((cancellingAgentJobs.has(j.job_id) || advancedRunning) ? " disabled" : "") + ' aria-label="ジョブ「' + htmlText(j.operation) + ' / ' + htmlText(j.job_id) + '」をキャンセル">キャンセル</button>' : "—"}</td></tr>`).join("") + "</table>"
    : "<p class='note'>この端末のジョブはまだありません。「接続を確認」で接続確認ジョブを実行できます。</p>";
  agentJobsLoadedFor = selected;
  document.querySelectorAll("[data-cancel]").forEach((b) => {
    b.onclick = async () => {
      if (b.disabled || cancellingAgentJobs.has(b.dataset.cancel)) return;
      if (!confirm("ジョブ「" + (b.dataset.operation || "") + " / " + b.dataset.cancel + "」のキャンセルを要求しますか？実行中の処理は対象PC側で中止されます。")) return;
      cancellingAgentJobs.add(b.dataset.cancel);
      b.disabled = true;
      let cancelled = false;
      try {
        show("agent-result", await api("/api/v1/remote/agent/jobs/" + encodeURIComponent(b.dataset.cancel), { method: "DELETE" }));
        cancelled = true;
        await loadAgentJobs();
      } catch(e) {
        // キャンセル成功後の再読込失敗で成功表示を上書きしない。
        if (cancelled) $("agent-result").textContent +=
          "\n\nキャンセル要求は完了しましたが、ジョブ一覧を再読み込み" +
          "できませんでした: " + e.message +
          "。「ジョブ一覧を更新」を押してください。再キャンセルは不要です。";
        else showError("agent-result", new Error(
          "ジョブ「" + (b.dataset.operation || "") + " / " +
          b.dataset.cancel + "」のキャンセル要求を送れませんでした: " +
          e.message + "。表示中の一覧はそのままです。" +
          "「ジョブ一覧を更新」で状態を確認してから、必要なら" +
          "もう一度キャンセルしてください。"));
      }
      finally {
        cancellingAgentJobs.delete(b.dataset.cancel);
        // 再読込で作り直した行はキャンセル中として無効化されているため、
        // 現在の行を対象に、高度操作中でない限り戻す（タスクAJ）。
        document.querySelectorAll("[data-cancel]").forEach((x) => {
          if (x.dataset.cancel === b.dataset.cancel && !advancedRunning)
            x.disabled = false;
        });
        if (!cancelled && !advancedRunning) b.disabled = false;
      }
    };
  });
}

$("refresh").onclick = async () => {
  if ($("refresh").disabled) return;
  $("refresh").disabled = true;
  $("refresh").title = "状態を更新中です";
  $("refresh").setAttribute("aria-busy", "true");
  // 途中で失敗しても、更新済みの表示まで「更新前のまま」と案内しない。
  // 失敗した取得を名指しし、どこまで更新済みかを示す。
  let stage = "状態";
  try {
    await loadAccountBadge(); await loadStatus();
    stage = "設定"; await loadSettings();
    if (location.hash === "#flow-agent") { stage = "ジョブ一覧"; await loadAgentJobs(); }
    if (location.hash === "#backup") { stage = "バックアップ一覧"; await loadBackup(); }
    if (location.hash === "#models") { stage = "モデル一覧"; await loadModels(false); }
  } catch (e) { showError("settings-result", new Error(
    "状態を更新できませんでした: " + stage + "の取得に失敗しました（" +
    e.message + "）。" + (stage === "状態"
      ? "表示中の状態は更新前のままです。"
      : "状態表示は更新済みで、" + stage + "だけ更新前のままです。") +
    "「状態を更新」をもう一度押して再試行してください。")); }
  finally {
    $("refresh").disabled = false;
    $("refresh").title = "状態・設定・一覧を更新";
    $("refresh").removeAttribute("aria-busy");
  }
};
$("ssh-target").onchange = () => { updateStepBadges(); syncProbeButtons(); syncAdvancedButtons(); };
$("agent-id").addEventListener("input", syncAdvancedButtons);
$("agent-probe-target").onchange = () => { agentProbeTarget = null; updateStepBadges(); syncProbeButtons(); loadAgentJobs().catch(showAgentJobsLoadError); };
// 接続確認は対象が未登録・未選択の間は押せないようにする（押してから
// 「未登録です」とだけ出る経路を塞ぐ）。確認中・高度操作中は、状態の
// 再取得でボタンが再有効化されないよう実行中フラグでも止める（タスクAH）。
let sshProbeRunning = false;
let agentProbeRunning = false;
function syncProbeButtons() {
  // 押せない理由（確認中・高度操作中・対象未選択）を title で示す。
  // 実行中でも対象未選択の初期文言が残らないようにする（タスクAT）。
  $("ssh-probe").disabled = sshProbeRunning || advancedRunning ||
    !$("ssh-target").value;
  $("ssh-probe").title = sshProbeRunning ? "接続確認中です"
    : advancedRunning ? "高度操作の実行中は接続確認できません"
    : !$("ssh-target").value
      ? "SSH接続先を登録して選択すると接続確認できます" : "接続を確認";
  $("agent-probe").disabled = agentProbeRunning || advancedRunning ||
    !$("agent-probe-target").value;
  $("agent-probe").title = agentProbeRunning ? "接続確認中です"
    : advancedRunning ? "高度操作の実行中は接続確認できません"
    : !$("agent-probe-target").value
      ? "端末を登録して選択すると接続確認できます" : "接続を確認";
}
for (const id of ["github-source","github-sha","github-job","github-profile"]) $(id).addEventListener("input",updateStepBadges);
window.addEventListener("hashchange", () => { if (location.hash === "#flow-agent" && !advancedRunning) loadAgentJobs().catch(showAgentJobsLoadError); });

// 手順3の接続確認。probe の成否を言葉で示し、失敗時は次の一手を添える。
$("ssh-probe").onclick = async () => {
  if ($("ssh-probe").disabled || sshProbeRunning) return;
  if (advancedRunning) {
    showError("ssh-result", new Error(
      "高度操作の実行中は接続確認できません。完了してからもう一度押してください"));
    return;
  }
  const target = $("ssh-target").value;
  if (!target) {
    showError("ssh-result", new Error(
      "SSH接続先が未登録です。手順1で接続先を登録して保存してから選択してください"));
    return;
  }
  sshProbeRunning = true;
  syncProbeButtons();
  sshProbeTarget = null; updateStepBadges();
  // 確認中に対象を切り替えると、結果と選択中の対象が食い違うため固定する。
  $("ssh-probe").disabled = true;
  $("ssh-target").disabled = true;
  $("ssh-result").setAttribute("aria-busy", "true");
  show("ssh-result", "接続確認中…（対象: " + target + "）");
  try {
    const r = await post("/api/v1/remote/ssh/operation", {
      target, operation: "probe", job_id: null, base_sha: null, params: {},
    });
    // 応答が壊れていると r.status で生の英語エラーになり、接続
    // できたかどうかも分からなかった。判定前に検証する（タスクBX）。
    if (!r || typeof r !== "object" || typeof r.status !== "string")
      throw new Error("SSH接続確認の応答を読み取れませんでした。" +
        "接続できたかどうかは確認できていません");
    if (r.status === "succeeded") {
      sshProbeTarget = target;
      updateStepBadges();
      show("ssh-result", "接続OK: " + target +
        " へSSH接続できました。SSH方式の準備は完了です。\n\n" +
        JSON.stringify(r, null, 2));
    } else {
      show("ssh-result", "接続確認は成功していません（status: " + r.status + "）\n\n" +
        JSON.stringify(r, null, 2) +
        "\n\n次にやること: " + nextAction(JSON.stringify(r)));
    }
  } catch (e) {
    // 失敗時は対象名と「接続は成立していない」ことを名指しする。
    // 生エラーだけでは、どの接続先の確認が失敗したか分からなかった
    // （タスクAX）。元の文言は残し、showError の次アクション判定
    // （鍵・タイムアウト等のキーワード）もそのまま効かせる。
    showError("ssh-result", new Error(
      "SSH接続確認に失敗しました（対象: " + target + "）: " + e.message +
      "。接続は成立していません。登録内容（ホスト・ポート・ユーザー・鍵）と対象PCの起動・ネットワーク接続を確認してから、もう一度「接続を確認」を押してください"));
  } finally {
    sshProbeRunning = false;
    $("ssh-target").disabled = false;
    syncProbeButtons();
    $("ssh-result").removeAttribute("aria-busy");
  }
};
$("agent-probe").onclick = async () => {
  if ($("agent-probe").disabled || agentProbeRunning) return;
  if (advancedRunning) {
    showError("agent-result", new Error(
      "高度操作の実行中は接続確認できません。完了してからもう一度押してください"));
    return;
  }
  const agentId = $("agent-probe-target").value;
  if (!agentId) {
    showError("agent-result", new Error(
      "エージェントが未登録です。手順1で端末を登録してから選択してください"));
    return;
  }
  agentProbeRunning = true;
  syncProbeButtons();
  // 投入中に対象を切り替えると、一覧の絞り込みと結果が食い違うため固定する。
  $("agent-probe").disabled = true;
  $("agent-probe-target").disabled = true;
  $("agent-result").setAttribute("aria-busy", "true");
  let submitted = false;
  try {
    agentProbeTarget = null; updateStepBadges();
    const r = await post("/api/v1/remote/agent/jobs", {
      agent_id: agentId, operation: "probe", args: {},
    });
    submitted = true;
    // 応答が壊れていると投入済みか分からないまま「投入しました」と
    // 表示し、再投入で probe を重複させかねなかった。投入だけ
    // 完了している可能性と一覧確認の手順を示す（タスクBX）。
    if (!r || typeof r !== "object" || Array.isArray(r)) {
      show("agent-result",
        "probeジョブだけ投入されている可能性がありますが、応答を" +
        "読み取れませんでした。再投入する前に「ジョブ一覧を更新」で" +
        "probeジョブが増えていないか確認してください。");
      await loadAgentJobs();
      return;
    }
    show("agent-result", "probeジョブを投入しました。下のジョブ一覧で done になれば接続OKです。" +
      "数十秒待って「ジョブ一覧を更新」を押してください。\n\n" +
      JSON.stringify(r, null, 2));
    await loadAgentJobs();
  } catch (e) {
    // 投入成功後の再読込失敗を投入失敗と混同させない（再投入で重複する）。
    if (submitted) $("agent-result").textContent +=
      "\n\nprobeジョブは投入済みですが、ジョブ一覧を再読み込み" +
      "できませんでした: " + e.message +
      "。「ジョブ一覧を更新」を押してください。再投入は不要です。";
    else showError("agent-result", new Error(
      "エージェント接続確認に失敗しました（対象: " + agentId + "）: " +
      e.message + "。probeジョブは投入されていません。対象PCで" +
      "エージェントが起動しているか、登録が失効していないかを確認してから、もう一度「接続を確認」を押してください"));
  }
  finally {
    agentProbeRunning = false;
    $("agent-probe-target").disabled = false;
    syncProbeButtons();
    $("agent-result").removeAttribute("aria-busy");
  }
};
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

// バックアップ（担当Y）。状態表示と確認付き手動作成だけを行い、
// 保存先の指定は config.local.json 側（画面からパスを受け取らない）。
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
      ? "保存先が未指定です。下の「保存先・定期実行の設定方法」で指定してください"
      : "今すぐバックアップを作成";
}
function backupWhen(value) {
  return value ? new Date(value).toLocaleString("ja-JP") : "—";
}
function backupSize(bytes) {
  if (bytes == null) return "—";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
}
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
  // 作成中に状態を再読み込みしても、サーバー側 running がまだ
  // 立っていない瞬間の応答で作成ボタンを再有効化しない（タスクAB）。
  syncBackupCreate();
  if (!s.configured) {
    // 未指定・設定不正は理由と直し方をそのまま出す。作成はできない。
    $("backup-status").innerHTML =
      "<p class='fail'>" + htmlText(s.error || "保存先が未指定です") + "</p>" +
      (s.destination
        ? "<p class='note'>保存先は指定済みです。接続と読み取り権限を直してから、状態を再読み込みしてください。</p>"
        : "<p class='note'>下の「保存先・定期実行の設定方法」で config.local.json に保存先を指定してから、状態を再読み込みしてください。</p>");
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
  const rows = (s.backups || []).map((b) =>
    "<tr><td>" + htmlText(b.name) + "</td><td>" + backupWhen(b.created_at) +
    "</td><td>" + backupWhen(b.expires_at) +
    (b.protected_by_keep_min ? "（最新" + s.keep_min + "件のため期限後も保持）" : "") +
    "</td><td>" + backupSize(b.size_bytes) + "</td><td>" +
    (b.error ? htmlText(b.error) : "—") + "</td></tr>").join("");
  $("backup-status").innerHTML =
    "<dl>" +
    "<dt>保存先</dt><dd>" + htmlText(s.destination) + "</dd>" +
    "<dt>保持</dt><dd>" + s.retention_days + "日（最新" + s.keep_min +
      "件は期限切れでも保持）</dd>" +
    "<dt>定期実行</dt><dd>" + (s.schedule_enabled
      ? s.schedule_interval_hours + "時間ごと。次回: " + backupWhen(s.next_run_at)
      : "無効（schedule_interval_hours=0）") + "</dd>" +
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
      : "状態はまだ表示できていません。") +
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
  if (!confirm("今すぐバックアップを作成しますか？\n保持期限を過ぎた古いバックアップ（最新分を除く）は作成時に削除されます。")) return;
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
        ((r.pruned || []).length ? "\n期限切れを削除: " + r.pruned.join("、") : ""));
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
  refused: "拒否" };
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
      "audit-operation"]) $(id).disabled = true;
  $("audit-entries").setAttribute("aria-busy", "true");
  $("audit-result").textContent = "検索中…";
  try {
    const params = new URLSearchParams({ limit: String(AUDIT_LIMIT),
      offset: String(auditOffset) });
    for (const [id, name] of [["audit-q", "q"], ["audit-event", "event"],
        ["audit-status", "status"], ["audit-operation", "operation"]]) {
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
      "</td><td>" + htmlText(auditLabel(AUDIT_EVENT_LABELS, e.event)) +
      "</td><td>" + auditCell(e.operation) + "</td><td>" +
      auditCell(e.target) + "</td><td>" + auditCell(e.job_id) +
      "</td><td>" + htmlText(auditLabel(AUDIT_STATUS_LABELS, e.status)) +
      "</td><td>" +
      (e.duration_ms == null ? "—" : htmlText(e.duration_ms) + " ms") +
      "</td><td>" + auditDetailCell(e) + "</td></tr>").join("");
    $("audit-entries").innerHTML = rows
      ? "<table><caption>監査ログの検索結果</caption><tr><th scope='col'>時刻</th><th scope='col'>イベント</th><th scope='col'>操作</th><th scope='col'>対象</th>" +
        "<th scope='col'>ジョブID</th><th scope='col'>状態</th><th scope='col'>所要</th><th scope='col'>詳細</th></tr>" +
        rows + "</table>"
      : "<p class='note'>条件に合う記録はありません。キーワードや状態・操作の" +
        "条件を減らすか、保持期間内にSSH固定操作が実行されたか確認してください。</p>";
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
        "audit-operation"]) $(id).disabled = false;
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
        : "一覧はまだ表示できていません。") +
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
      : "一覧はまだ表示できていません。") +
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
    "。SSH・エージェント・GitHubの状態は表示できていません。" +
    "接続とログイン・権限を確認して、「状態を更新」を押してください。";
});
