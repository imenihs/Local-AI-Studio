// 外部開発画面: 共通基盤・状態・接続確認（設計ID Rで分割）。
// 外部プロジェクト開発画面。状態確認と許可範囲内の操作を行う。
// 設定変更は remote-settings.js 側で、許可ネットワーク直接アクセス、
// または admin ロールでログインした場合だけ可能（サーバー側で判定）。
"use strict";

const $ = (id) => document.getElementById(id);
// 状態の読み込みは設定画面のファイルより先に終わることがあるので、ここに置く。
function isPlainObject(v) {
  return !!v && typeof v === "object" && !Array.isArray(v);
}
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
  ({ admin: "管理者", operator: "開発者", developer: "開発専用", chat: "チャット利用者" })[role] || "不明";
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
        "。接続を確認して「状態を更新」を押してください";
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
    [/入力エラー/, "エラー文に示した欄を直してから、もう一度実行してください。"],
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
  renderTargetCapabilities(s.targets);
  renderPermissionStatus(s.permissions);
  renderIsolatedState(s.isolated_exec);
  renderCopiesState(s.candidate_copies);
  updateStepBadges();
}
// 対象・環境の能力表示（委任と調査の設計 §27）。remote_statusのtargetsを
// そのまま同じ形で出し、操作入口は増やさない。値は必ずエスケープする。
function renderTargetCapabilities(targets) {
  const box = $("target-capabilities");
  if (!box) return;
  if (!Array.isArray(targets) || !targets.length) {
    box.innerHTML = "<p class='note'>対象の能力情報を取得できませんでした。状態を更新してください。</p>";
    return;
  }
  const capText = (t) => (t.capabilities || []).map((c) =>
    htmlText(c.operation_id) + (c.available ? "：可" :
      "：未提供（" + htmlText(c.unavailable_reason || "理由未提示") + "）")
  ).join("<br>");
  const envText = (t) => (t.environments || []).map((e) =>
    htmlText(e.mode) + (e.available ? "：可" :
      "：未提供" + (e.unavailable_reason ?
        "（" + htmlText(e.unavailable_reason) + "）" : ""))
  ).join("<br>");
  box.innerHTML = "<table><caption>対象ごとの能力・未提供理由・環境</caption>" +
    "<tr><th scope='col'>対象</th><th scope='col'>状態</th>" +
    "<th scope='col'>能力</th><th scope='col'>環境</th></tr>" +
    targets.map((t) => "<tr><td>" + htmlText(t.resource_id) + "</td><td>" +
      (t.enabled ? "有効" : "無効") + " / " +
      (t.online === true ? "オンライン" :
       t.online === false ? "オフライン" : "接続状態不明") +
      "</td><td>" + capText(t) + "</td><td>" + envText(t) +
      "</td></tr>").join("") + "</table>";
}
// 隔離した調査コマンドの状態（実行能力設計 §3.5）。成立しない条件は、
// 何が足りないかが分かるように名前で出す。
function renderIsolatedState(state) {
  const box = $("isolated-state");
  if (!box) return;
  if (!isPlainObject(state)) {
    box.textContent = "状態を取得できませんでした。「状態を更新」を押してください。";
    return;
  }
  const labels = { ready: "使えます", disabled: "許可していません",
    unchecked: "隔離を確認していません", unavailable: "使えません" };
  const check = state.last_check;
  box.textContent = "状態: " + (labels[state.state] || "不明") +
    (state.state === "unavailable" ? "（" + (state.reason || "理由不明") + "）" : "") +
    (check ? " / 最後の確認: " + (check.ok ? "成立" : "不成立。" + (check.reason || "")) +
      "（" + check.checked_at + "）" : "");
}
// 候補の写しの片づけ（自律作業設計 §5.2）。前回の結果と、次の時刻を出す。
function renderCopiesState(state) {
  const box = $("copies-state");
  if (!box) return;
  if (!isPlainObject(state)) {
    box.textContent = "片づけの状態を取得できませんでした。「状態を更新」を押してください。";
    return;
  }
  const time = (v) => new Date(v).toLocaleString("ja-JP");
  const last = state.last_run, parts = [];
  if (state.error) parts.push("片づけられませんでした: " + state.error);
  if (state.running) parts.push("片づけています");
  parts.push(last ? "前回 " + time(last.at) + ": " + last.candidates + "件・" +
    (last.bytes / 1e9).toFixed(2) + " GB" : "前回: まだありません");
  if (last && (last.left || last.failed)) parts.push("使用中などで消せなかったもの: ファイル" +
    last.left + "個・候補" + last.failed + "件（次回もう一度行います）");
  if (state.next_run_at) parts.push("次回 " + time(state.next_run_at));
  box.textContent = parts.join(" / ");
}
async function checkIsolation() {
  const button = $("isolated-check");
  button.disabled = true;
  $("isolated-state").textContent = "隔離を確認しています…";
  try {
    renderIsolatedState(await api("/api/v1/remote/isolated-exec/check", { method: "POST" }));
  } catch (e) {
    $("isolated-state").textContent = "確認できませんでした: " + e.message +
      "。接続と権限を確かめて、もう一度押してください。";
  } finally { button.disabled = false; }
}
if ($("isolated-check")) $("isolated-check").onclick = checkIsolation;
// 許可の実効状態（確定設計 §51）。表示専用で変更入口は増やさない。
// 設定値と実効状態が食い違うものは理由を併記し、実効判定不明は
// 不明と明示する。値は必ずエスケープする。
function renderPermissionStatus(permissions) {
  const box = $("permission-status");
  if (!box) return;
  if (!Array.isArray(permissions) || !permissions.length) {
    box.innerHTML = "<p class='note'>許可の実効状態を取得できませんでした。状態を更新してください。</p>";
    return;
  }
  const state = (v) => v === true ? "有効" : v === false ? "無効" : "不明";
  box.innerHTML = "<table><caption>許可の設定値と実効状態</caption>" +
    "<tr><th scope='col'>対象</th><th scope='col'>許可</th>" +
    "<th scope='col'>設定値</th><th scope='col'>実効状態</th>" +
    "<th scope='col'>理由</th></tr>" +
    permissions.map((p) => "<tr><td>" + htmlText(p.scope) + "</td><td>" +
      htmlText(p.label) + "（" + htmlText(p.key) + "）</td><td>" +
      state(p.configured) + "</td><td>" + state(p.effective) +
      "</td><td>" + htmlText(p.reason || "") + "</td></tr>").join("") +
    "</table>";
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
        : "") +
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
          e.message + "。" +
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
    "「状態を更新」を押してください。")); }
  finally {
    $("refresh").disabled = false;
    $("refresh").title = "状態・設定・一覧を更新";
    $("refresh").removeAttribute("aria-busy");
  }
};
$("ssh-target").onchange = () => { updateStepBadges(); syncProbeButtons(); syncAdvancedButtons(); };
$("agent-id").addEventListener("input", () => syncAdvancedButtons());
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
      "。登録内容（ホスト・ポート・ユーザー・鍵）と対象PCの起動・ネットワーク接続を確認してから、もう一度「接続を確認」を押してください"));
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
      e.message + "。対象PCで" +
      "エージェントが起動しているか、登録が失効していないかを確認してから、もう一度「接続を確認」を押してください"));
  }
  finally {
    agentProbeRunning = false;
    $("agent-probe-target").disabled = false;
    syncProbeButtons();
    $("agent-result").removeAttribute("aria-busy");
  }
};
