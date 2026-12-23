"""画面アクセシビリティの回帰テスト: 取得失敗の説明、壊れた応答の拒否、画面の基本の見た目。"""
import pathlib
import unittest
from tests.static_text import read_static
from tests.test_accessibility_ui import _contrast

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AccessibilityUiPagesTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = read_static("index.css")

    def test_git_load_failure_shows_freshness(self):
        # Git状態・差分の取得失敗で、表示中が前回取得分か初回
        # 未表示かを示し、古い表示を最新と誤認させない（タスクBK）。
        dev = read_static("dev.html")
        for marker in ("let gitStatusLoaded=false,gitDiffLoadedLabel='';",
                       "gitStatusLoaded=true;text('gitStatus'",
                       "表示中の状態・直近コミット・コミット対象は"
                       "前回取得したままで、最新とは限りません。",
                       "状態はまだ表示できていません。",
                       "gitDiffLoadedLabel=label;",
                       "表示中の差分は前回取得した「'",
                       "今回取得しようとした「'",
                       "差分はまだ表示できていません。"):
            self.assertIn(marker, dev)
        self.assertNotIn("text('gitStatus','取得失敗: '", dev)

    def test_dev_account_badge_failure_explains_reason_and_retry(self):
        # 主体表示の取得失敗は理由と未確認の範囲、再試行方法を
        # 示し、古いセッション期限titleを残さない（タスクBL）。
        dev = read_static("dev.html")
        for marker in ("accountLabel='主体表示の取得失敗: '+e.message+",
                       "ログイン主体と権限は確認できていません。",
                       "接続を確認して「更新」を押してください",
                       "el.title=accountLabel.startsWith"
                       "('主体表示の取得失敗')?accountLabel:"):
            self.assertIn(marker, dev)
        self.assertNotIn("accountLabel='主体表示の取得失敗';", dev)

    def test_git_commit_validation_focuses_missing_field(self):
        # Gitコミットの入力不足は対象欄へaria-invalidとフォーカスを
        # 付け、入力し直しで解く（タスクBO）。
        dev = read_static("dev.html")
        for marker in ("for(const id of ['gitPaths','gitMessage'])"
                       "$(id).addEventListener('input',"
                       "()=>$(id).removeAttribute('aria-invalid'));",
                       "const field=$(!paths.length?'gitPaths':'gitMessage');"
                       "field.setAttribute('aria-invalid','true');",
                       "field.focus();return}",
                       "$('gitPaths').removeAttribute('aria-invalid');"
                       "$('gitMessage').removeAttribute('aria-invalid');"):
            self.assertIn(marker, dev)


    def test_dev_api_error_fallback_explains_permission(self):
        # dev画面でdetailが無い403/404/409や通信断を生表示にせず、
        # 権限・状態の確認先を示す（タスクBP）。
        dev = read_static("dev.html")
        for marker in ("function httpErrorText(status){",
                       "status===403?'この操作を行う権限がありません。",
                       "status===404?'対象が見つかりませんでした。",
                       "status===409?'ほかの操作と競合しました。",
                       "if(r.ok)throw Error('サーバー応答を"
                       "読み取れませんでした。",
                       "detailText(data.detail)||data.error||"
                       "httpErrorText(r.status)",
                       "'サーバーに接続できませんでした。接続を確認して"
                       "もう一度お試しください。'"):
            self.assertIn(marker, dev)
        self.assertNotIn("throw Error('HTTP '+r.status)", dev)

    def test_dev_paging_rejects_broken_responses(self):
        # イベント・差分のページング応答が壊れていると、生の英語
        # エラー、同じページの繰り返し取り込み、"undefined" を
        # 差分として保存、取得が終わらない、のいずれかになるため
        # 検証して日本語で止める（タスクBR）。
        dev = read_static("dev.html")
        for marker in ("!Array.isArray(p.events)||"
                       "p.events.some(e=>!e||typeof e!=='object')",
                       "p.has_more&&nextAfter<=cursor",
                       "イベント履歴の応答を読み取れませんでした",
                       "typeof p.text!=='string'",
                       "Number.isFinite(p.next_offset)&&p.next_offset>off",
                       "差分の応答を読み取れませんでした"):
            self.assertIn(marker, dev)

    def test_dev_job_list_and_detail_reject_broken_responses(self):
        # ジョブ一覧・詳細の応答が壊れていると、生の英語エラーや
        # 読み込み中のまま残る表示になり、jobsLoaded だけ立って
        # 前回分と誤案内するため、描画前に検証する（タスクBS）。
        dev = read_static("dev.html")
        for marker in ("!Array.isArray(rows)||rows.some(r=>!r||"
                       "typeof r!=='object'||typeof r.id!=='string'||",
                       "ジョブ一覧の応答を読み取れませんでした",
                       "function validJobDetail(r){",
                       "if(!validJobDetail(r))throw Error(",
                       "ジョブ詳細の応答を読み取れませんでした"):
            self.assertIn(marker, dev)
        self.assertEqual(
            dev.count("ジョブ詳細の応答を読み取れませんでした"), 2)
        # 一覧検証は jobsLoaded を立てる前に置く。
        self.assertLess(
            dev.index("ジョブ一覧の応答を読み取れませんでした"),
            dev.index("jobsLoaded=true;detectJobTransitions(rows);"))

    def test_dev_workflows_and_git_reject_broken_responses(self):
        # 開発計画一覧・詳細とGit状態の応答が壊れていると、生の
        # 英語エラーや undefined 表示になり、取得済みの印だけ
        # 立って前回分と誤案内した。描画・状態書き換え前に
        # 検証する（タスクBT）。
        dev = read_static("dev.html")
        for marker in ("!Array.isArray(rows)||rows.some(r=>!r||"
                       "typeof r!=='object'||typeof r.id!=='string'||"
                       "typeof r.title!=='string'",
                       "開発計画一覧の応答を読み取れませんでした",
                       "!Array.isArray(w.steps)||"
                       "w.steps.some(s=>!s||typeof s!=='object')",
                       "開発計画詳細の応答を読み取れませんでした",
                       "Array.isArray(state?.attempts)?state.attempts:[]",
                       "!Array.isArray(g.changed)||"
                       "g.changed.some(c=>!c||"
                       "typeof c.status!=='string'||"
                       "typeof c.path!=='string')",
                       "!Array.isArray(g.commits)",
                       "Git状態の応答を読み取れませんでした"):
            self.assertIn(marker, dev)
        self.assertLess(
            dev.index("開発計画一覧の応答を読み取れませんでした"),
            dev.index("workflowsLoaded=true;"))
        self.assertLess(
            dev.index("Git状態の応答を読み取れませんでした"),
            dev.index("gitStatusLoaded=true;"))

    def test_dev_health_and_git_diff_reject_broken(self):
        # 稼働状況の応答が壊れていると undefined 表示や生の英語
        # エラーになり、Git差分の text が無い応答は「差分なし」
        # と誤表示してコミット判断を誤らせかねなかった。表示を
        # 書き換える前に検証する（タスクBU）。
        dev = read_static("dev.html")
        for marker in ("typeof h.version!=='string'",
                       "!Number.isFinite(h.active_jobs)",
                       "!Number.isFinite(h.active_workflows)",
                       "typeof h.development_enabled!=='boolean'",
                       "稼働状況の応答を読み取れませんでした",
                       "typeof d.text!=='string'",
                       "Git差分の応答を読み取れませんでした"):
            self.assertIn(marker, dev)
        self.assertLess(
            dev.index("稼働状況の応答を読み取れませんでした"),
            dev.index("text('healthText','接続済み / '+h.version);"))
        self.assertLess(
            dev.index("Git差分の応答を読み取れませんでした"),
            dev.index("gitDiffLoadedLabel=label;"))


    def test_dev_submit_reject_broken_id(self):
        # ジョブ・開発計画の投入応答のIDが壊れていると catch 側で
        # 落ち、投入済みか分からないまま再投入・再登録を招いた。
        # IDを検証し、投入だけ完了している可能性を示す（タスクBV）。
        dev = read_static("dev.html")
        for marker in ("submittedMaybe=true;",
                       "if(!r||r.id==null||r.id==='')",
                       "ジョブ投入の応答を読み取れませんでした",
                       "ジョブだけ投入されている可能性があります",
                       "再投入する前に「更新」で一覧を確認してください",
                       "if(!w||w.id==null||w.id==='')",
                       "開発計画登録の応答を読み取れませんでした",
                       "開発計画だけ登録されている可能性があります",
                       "再登録する前に「一覧更新」で確認してください"):
            self.assertIn(marker, dev)
        self.assertNotIn("submitted.id.slice", dev)
        self.assertNotIn("submitted=r;", dev)
        self.assertNotIn("submitted=w;", dev)
        self.assertLess(dev.index("ジョブ投入の応答を"
                                  "読み取れませんでした"),
                        dev.index("await selectJob(submitted)"))
        self.assertLess(dev.index("開発計画登録の応答を"
                                  "読み取れませんでした"),
                        dev.index("selectedWorkflow=submitted;"))

    def test_dev_promote_and_revert_reject_broken(self):
        # 正式反映の応答が壊れていると例外で表示が出ず再反映を
        # 招き、revert の summary が無いと再読み込み失敗と
        # 誤表示した。完了の可能性を示して検証する（タスクBW）。
        dev = read_static("dev.html")
        for marker in ("!Array.isArray(r.changed)",
                       "正式反映の応答を読み取れませんでした",
                       "反映だけ完了している可能性があります",
                       "typeof r.summary!=='string'",
                       "取り消し（revert）は完了しましたが、"
                       "応答を読み取れませんでした",
                       "押し直さないでください"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("正式反映の応答を"
                                  "読み取れませんでした"),
                        dev.index("promoted=true;"))
        self.assertLess(dev.index("typeof r.summary!=='string'"),
                        dev.index("r.summary.split"))

    def test_dev_diagnostic_reject_broken(self):
        # GPU/IDE診断の応答が壊れていると "null" 等を結果として
        # 表示してしまった。表示前に検証する（タスクBX）。
        dev = read_static("dev.html")
        for marker in ("if(!result||typeof result!=='object')",
                       "label+'の応答を読み取れませんでした'"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("label+'の応答を読み取れませんでした'"),
                        dev.index("text('diagnostic',pretty(result))"))


    def test_dev_account_me_reject_broken(self):
        # 主体情報の応答が壊れていると username 等が
        # [object Object] や undefined で表示された。表示前に
        # 検証し、既存の取得失敗案内へ回す（タスクBZ）。
        dev = read_static("dev.html")
        for marker in ("const validAccountMe=me=>",
                       "typeof me.kind==='string'",
                       "typeof me.role==='string'",
                       "if(!validAccountMe(me))throw Error("
                       "'アカウント情報の応答を"
                       "読み取れませんでした')"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("アカウント情報の応答を"
                                  "読み取れませんでした"),
                        dev.index("setAccountBadge(me)}"))


    def test_dev_job_rows_and_detail_reject_broken_fields(self):
        # 一覧行や詳細の入れ子が壊れていると slice 例外や描画途中
        # の生英語エラーになり、detail だけ壊れた値へ置き換わった
        # ため、描画前に検証する（タスクCA）。
        dev = read_static("dev.html")
        for marker in ("typeof r.goal!=='string'",
                       "typeof r.category_label!=='string'",
                       "typeof r.disposable!=='boolean'",
                       "Number.isFinite(r.updated)",
                       "const optText=v=>",
                       "r.steps.every(s=>",
                       "r.promotion.changed.every(x=>"
                       "typeof x==='string')"):
            self.assertIn(marker, dev)
        self.assertEqual(dev.count("if(!validJobDetail(r))"), 2)
        self.assertLess(dev.index("function validJobDetail(r){"),
                        dev.index("function renderDetail(r){"))

    def test_dev_commit_and_api_reject_broken_success(self):
        # Gitコミットは revert と違い応答未検証で「コミット完了」
        # と表示しメッセージも消していた。成功応答のJSONが
        # 壊れている場合は「通信エラー（HTTP 200）」になっていた
        # ため、どちらも読み取れない応答として示す（タスクCB）。
        dev = read_static("dev.html")
        for marker in ("r.committed!==true",
                       "typeof r.summary!=='string'",
                       "コミットは完了しましたが、"
                       "応答を読み取れませんでした",
                       "再コミットは不要です",
                       "if(r.ok)throw Error('サーバー応答を"
                       "読み取れませんでした。"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("r.committed!==true"),
                        dev.index("text('gitNote','コミット完了:"))
        self.assertNotIn("throw Error(httpErrorText(r.status))})", dev)

    def test_dev_git_commit_rejects_duplicate_and_absolute_paths(self):
        # コミット対象の重複・絶対パス・.. は確認ダイアログを
        # 通ってサーバーの汎用エラーになっていたため、確認前に
        # 対象欄へ aria-invalid とフォーカスを付けて止める
        # （タスクCC）。
        dev = read_static("dev.html")
        for marker in ("const duplicatePath=paths.find(",
                       "const invalidPath=paths.find(",
                       "が重複しています。1件だけにしてください",
                       "リポジトリ内の相対パス（/区切り、..なし）"
                       "で入力してください",
                       "$('gitPaths').setAttribute('aria-invalid',"
                       "'true')"):
            self.assertIn(marker, dev)
        self.assertLess(dev.index("const duplicatePath="),
                        dev.index("if(!confirm(paths.length+"
                                  "'件をコミットしますか？"))

    def test_dev_reduced_motion_and_field_descriptions(self):
        # dev画面だけ動きを減らす設定への配慮が無く、Gitコミット
        # 欄と結果欄、ログイン欄とヒントが関連付いていなかった。
        # ワークスペース名・パス・SHA等の識別子欄では自動大文字化
        # 等が入力を書き換えかねなかった（タスクCD）。
        dev = "".join(read_static(f) for f in ("dev.html", "dev.css"))
        ui = (ROOT / "static" / "index-ui.js").read_text(encoding="utf-8")
        self.assertIn("@media(prefers-reduced-motion:reduce)", dev)
        for field in ("gitPaths", "gitMessage"):
            self.assertRegex(
                dev, rf'id="{field}"[^>]*aria-describedby="gitNote"')
        for field in ("workspace", "remoteBaseSha", "workflowParent"):
            self.assertRegex(
                dev, rf'id="{field}"[^>]*autocapitalize="off"')
        for marker in ("userHint.id='loginUserHint'",
                       "keyHint.id='loginKeyHint'",
                       "userInput.setAttribute('aria-describedby',"
                       "'loginUserHint')",
                       "input.setAttribute('aria-describedby',"
                       "'loginKeyHint')",
                       "userInput.autocapitalize='off'",
                       "name.autocapitalize='off'"):
            self.assertIn(marker, ui)

    def test_login_hint_and_status_role_and_heading_order(self):
        # ログイン欄の aria-describedby をパスワード欄の宣言前に
        # 付けていたため、宣言前参照（TDZ）で例外になりログイン
        # モーダル自体が開かなかった（タスクCE）。宣言後に付ける。
        ui = (ROOT / "static" / "index-ui.js").read_text(encoding="utf-8")
        self.assertLess(
            ui.index("const [passLabel,passInput]="),
            ui.index("passInput.setAttribute('aria-describedby',"
                     "'loginUserHint')"))
        # 接続確認の成功時に role=status を消したまま戻しておらず、
        # 以後の状態変化が読み上げられなかった。再試行欄から
        # フォーカスが落ちないよう入力欄へ移す（タスクCE）。
        history = (ROOT / "static"
                   / "index-history.js").read_text(encoding="utf-8")
        self.assertIn("$('status').setAttribute('role','status')", history)
        self.assertNotIn("$('status').removeAttribute('role')", history)
        self.assertIn("const statusHadFocus="
                      "document.activeElement===$('status')", history)
        self.assertIn("if(statusHadFocus)$('input').focus("
                      "{preventScroll:true})", history)
        # チャット画面だけ h1 が無く、モーダル見出しが h3 で
        # 見出し階層が飛んでいた（タスクCE）。
        self.assertIn("<h1>Local AI Studio ", self.html)
        self.assertIn('<h2 id="modalTitle"></h2>', self.html)
        self.assertNotIn("<h2>Local AI Studio ", self.html)
        self.assertNotIn('<h3 id="modalTitle">', self.html)
        self.assertIn("aside h1{font-size:16px;margin:0}", self.css)
        self.assertIn("dialog h2{font-size:1.17em}", self.css)
        self.assertNotIn("aside h2{", self.css)

    def test_skip_links_and_dev_forced_colors(self):
        # 各画面ともサイドバー／ヘッダーの操作をすべてたどらないと
        # 本文へ届かなかったため、フォーカス時だけ表示される
        # スキップリンクを先頭へ付けた（タスクCF）。
        dev = "".join(read_static(f) for f in ("dev.html", "dev.css"))
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        remote_js = read_static("remote.js")
        remote_css = read_static("remote.css")
        for page in (self.html, dev, remote):
            self.assertIn('<a class="skipLink" href="#mainContent">'
                          '本文へスキップ</a>', page)
            self.assertIn('id="mainContent" tabindex="-1"', page)
            # スキップリンクは本文より前に置く。
            self.assertLess(page.index('class="skipLink"'),
                            page.index('id="mainContent"'))
        for css in (self.css, dev, remote_css):
            self.assertIn(".skipLink{position:absolute", css)
            self.assertIn(".skipLink:focus-visible{top:8px}", css)
        # remote画面ではハッシュ遷移にすると表示中パネルが概要へ
        # 戻るため、ハッシュを変えずフォーカスだけ移す。
        self.assertIn('document.querySelector(".skipLink")'
                      '?.addEventListener("click"', remote_js)
        self.assertIn('$("mainContent")?.focus()', remote_js)
        # dev画面だけ強制カラーモードへの配慮が無く、リンク・
        # summary・tabindex要素のフォーカス表示も欠けていた。
        self.assertIn("@media(forced-colors:active)", dev)
        self.assertIn("border:1px solid CanvasText", dev)
        self.assertIn(".job.selected,.tabs button[aria-selected=true]"
                      "{outline:2px solid Highlight}", dev)
        self.assertIn("a:focus-visible,button:focus-visible", dev)
        self.assertIn("summary:focus-visible,[tabindex]:focus-visible",
                      dev)

    def test_dev_remote_mobile_targets_and_input_hints(self):
        # dev・remote画面だけモバイルのタップ領域・入力欄16px
        # （iOS自動ズーム回避）が無かった（タスクCG）。
        dev = "".join(read_static(f) for f in ("dev.html", "dev.css"))
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        remote_css = read_static("remote.css")
        self.assertIn("@media screen and (max-width:700px){", dev)
        self.assertIn("button,select{min-height:44px}", dev)
        self.assertIn("input,select,textarea{font-size:16px}", dev)
        self.assertIn("@media screen and (max-width:760px){", remote_css)
        self.assertIn("button,select,td button{min-height:44px}",
                      remote_css)
        self.assertIn("input:not([type=checkbox]),select,textarea"
                      "{font-size:16px}", remote_css)
        # 数値欄はモバイルで数字キーボード、検索欄は検索キー表示。
        for page, ids in ((remote, ("set-ssh-port", "set-ssh-retention",
                                    "set-agent-lease", "github-pr-number",
                                    "set-audit-retention",
                                    "set-worktree-retention")),
                          (dev, ("remoteTimeout",))):
            for fid in ids:
                self.assertIn(f'id="{fid}" type="number" '
                              'inputmode="numeric"', page)
        self.assertIn('id="chatSearch" type="search"', self.html)
        self.assertIn('enterkeyhint="search"', self.html)
        self.assertIn('<input id="search" type="search" '
                      'enterkeyhint="search"', dev)
        for fid in ("audit-q", "audit-status", "audit-operation"):
            line = [ln for ln in remote.splitlines() if f'id="{fid}"' in ln]
            self.assertEqual(len(line), 1)
            self.assertIn('enterkeyhint="search"', line[0])

    def test_scrollable_regions_are_keyboard_focusable(self):
        # フォーカスできる要素を含まないスクロール領域は、キーボード
        # だけでは送れない。領域自体へ tabindex と名前を付ける（CH）。
        self.assertIn('<div id="scroll" tabindex="0" role="region" '
                      'aria-label="会話履歴（スクロール可能）">', self.html)
        render = (ROOT / "static" / "index-render.js").read_text(
            encoding="utf-8")
        self.assertIn("table.tabIndex=0", render)
        self.assertIn("pre.tabIndex=0", render)
        dev = read_static("dev.html")
        self.assertIn('<div class="events" tabindex="0" role="region"',
                      dev)
        self.assertEqual(dev.count('class="scrolltable" tabindex="0"'), 2)
        for pid in ("diffText", "verification", "gitStatus"):
            self.assertIn(f'<pre id="{pid}" tabindex="0" aria-label=',
                          dev)
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        # 固定件数は置かない（§52）。全スクロール領域がキーボードで
        # 到達できることと、領域自体が存在することを検証する。
        self.assertGreater(remote.count('class="table-scroll"'), 0)
        self.assertEqual(remote.count('class="table-scroll"'),
                         remote.count('class="table-scroll" tabindex="0"'))
        self.assertIn('aria-label="監査ログ一覧（横スクロール可能）"',
                      remote)
        self.assertIn('<pre id="ssh-result" class="result" tabindex="0"',
                      remote)

    def test_noscript_guidance_on_all_screens(self):
        # JavaScript 無効時は操作ボタンだけ並んで無反応に見えるため、
        # 理由と有効化・再読み込みの手順を各画面の先頭で示す（CI）。
        pages = [self.html]
        for name in ("dev.html", "remote.html"):
            pages.append((ROOT / "static" / name).read_text(
                encoding="utf-8"))
        for page in pages:
            self.assertIn('<noscript><p class="noScript" role="alert">'
                          'JavaScriptが無効なため、この画面は操作'
                          'できません。', page)
            self.assertIn('JavaScriptを有効にしてから再読み込みして'
                          'ください。</p></noscript>', page)
            # スキップリンクの直後（本文より前）に置く。
            self.assertLess(page.index('class="skipLink"'),
                            page.index('<noscript>'))
        # 案内文の見た目は各画面のスタイルで確保する。
        for name in ("index.css", "remote.css", "dev.css"):
            css = read_static(name)
            self.assertIn(".noScript{margin:16px;", css)

    def test_safe_area_insets_on_all_screens(self):
        # ノッチ・ホームインジケータのある端末で操作部品が画面端の
        # 死角へ入らないよう、各画面とも viewport-fit=cover で広げた
        # うえでセーフエリア内へ寄せる（タスクCJ）。
        self.assertIn('initial-scale=1,viewport-fit=cover', self.html)
        self.assertIn('env(safe-area-inset-top)', self.css)
        self.assertIn('env(safe-area-inset-bottom)', self.css)
        self.assertIn('@media(max-width:700px){aside{padding:'
                      'calc(16px + env(safe-area-inset-top))', self.css)
        dev = "".join(read_static(f) for f in ("dev.html", "dev.css"))
        self.assertIn('initial-scale=1,viewport-fit=cover', dev)
        self.assertIn('.layout{padding-left:calc(16px + '
                      'env(safe-area-inset-left))', dev)
        remote_html = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        self.assertIn('initial-scale=1, viewport-fit=cover', remote_html)
        remote_css = read_static("remote.css")
        self.assertIn('.remote-sidebar{padding-top:calc(22px + '
                      'env(safe-area-inset-top))', remote_css)
        self.assertIn('.content{padding:14px calc(12px + '
                      'env(safe-area-inset-right))', remote_css)
        # 印刷規則を後置きの画面用規則で上書きしない。
        for css in (self.css, dev, remote_css):
            self.assertIn('@media screen{', css)

    def test_enter_key_hints_match_the_action(self):
        # メッセージ欄は Enter で送信するため、モバイルキーボードの
        # 確定キーも「送信」表示にする。ログイン・パスワード変更・
        # ユーザー登録は次の欄／確定を区別し、検索欄では過去の検索語
        # を候補として出さない（タスクCJ）。
        self.assertIn('enterkeyhint="send" required', self.html)
        self.assertNotIn('enterkeyhint="enter"', self.html)
        self.assertIn('enterkeyhint="search" autocomplete="off">',
                      self.html)
        dev = read_static("dev.html")
        self.assertIn('enterkeyhint="search" autocomplete="off" '
                      'placeholder=', dev)
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        for fid in ("audit-q", "audit-status", "audit-operation"):
            self.assertIn(f'id="{fid}" autocomplete="off" placeholder=',
                          remote)
        ui = (ROOT / "static" / "index-ui.js").read_text(encoding="utf-8")
        self.assertIn("input.enterKeyHint='go'", ui)
        self.assertIn("userInput.enterKeyHint='next'", ui)
        self.assertIn("passInput.enterKeyHint='go'", ui)
        self.assertIn("[again,'new-password','go']", ui)
        # 管理者が他人のアカウントを作る欄へ自分のユーザー名を
        # 自動入力させない。
        self.assertIn("name.autocomplete='off';name.enterKeyHint='next'",
                      ui)
        self.assertIn("password.enterKeyHint='go'", ui)

    def test_sidebar_landmarks_and_tabular_numbers(self):
        # dev・remote 画面のサイドバー（complementary）だけ名前が無く、
        # ランドマーク一覧で区別できなかったため、チャット画面と
        # そろえて名前を付ける。更新される数字は等幅にして桁の揺れを
        # 止める（タスクCJ）。
        dev = "".join(read_static(f) for f in ("dev.html", "dev.css"))
        self.assertIn('<aside class="sidebar" '
                      'aria-label="開発履歴とジョブ検索">', dev)
        self.assertIn('table,.badge,.metric{'
                      'font-variant-numeric:tabular-nums}', dev)
        remote = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        self.assertIn('<aside class="remote-sidebar" '
                      'aria-label="外部プロジェクト開発">', remote)
        remote_css = read_static("remote.css")
        self.assertIn('table,.result,.badge,.account-badge{'
                      'font-variant-numeric:tabular-nums}', remote_css)
        self.assertIn('#status,#sessionExpiry,.meta,.rendered table{'
                      'font-variant-numeric:tabular-nums}', self.css)
        # チャット画面のチェックボックスだけアクセント色が無かった。
        self.assertIn('input[type=checkbox]{accent-color:var(--accent)}',
                      self.css)

    def test_unsaved_input_warns_before_leaving(self):
        # 未送信の下書き（チャット）・入力中のジョブ指示／開発計画／
        # コミットメッセージ（dev）は画面内にしか無いため、再読み込みや
        # タブを閉じる操作で黙って消えないよう離脱前に確認する。
        # remote画面の設定未保存警告とそろえる（タスクCK）。
        handlers = (ROOT / "static" / "index-handlers.js").read_text(
            encoding="utf-8")
        self.assertIn("addEventListener('beforeunload',e=>{"
                      "if(drafts.size||$('input').value)", handlers)
        dev = read_static("dev.html")
        self.assertIn("addEventListener('beforeunload',e=>{"
                      "if(jobFormDirty()||"
                      "workflowDirty()||"
                      "$('gitMessage').value.trim())", dev)
        # コミット対象パスは状態取得で自動入力されるため、未入力でも
        # 警告が出続けないよう対象に含めない。
        unload = dev.split("addEventListener('beforeunload'", 1)[1]
        self.assertNotIn("gitPaths", unload.split("\n", 1)[0])
        remote = read_static("remote-settings.js")
        self.assertIn('window.addEventListener("beforeunload"', remote)

    def test_placeholder_selection_and_caret_are_readable(self):
        # プレースホルダはブラウザ既定の薄い色に任せず、補助文字色
        # （入力欄の地に対してWCAG AA以上）で全画面そろえる。
        # 選択範囲・入力カーソルもアクセント色へそろえる（タスクCK）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("::placeholder{color:var(--muted);opacity:1}",
                          css)
            self.assertIn("::selection{background:var(--accent);"
                          "color:var(--bg)}", css)
            self.assertIn("input,textarea{caret-color:var(--accent)}",
                          css)
        # 補助文字色と入力欄の地、選択範囲の文字と地のコントラスト。
        for fg, bg in (("#a5a8ad", "#303236"), ("#a8a8a8", "#2b2b2b"),
                       ("#b0b3b8", "#303236"), ("#4b5563", "#ffffff"),
                       ("#212224", "#9bbaf1"), ("#181818", "#86b8e8"),
                       ("#ffffff", "#1d4ed8"), ("#eef0f3", "#1d4ed8")):
            self.assertGreaterEqual(_contrast(fg, bg), 4.5, (fg, bg))

    def test_scroll_layout_does_not_shift_or_chain(self):
        # 横向き時の文字の自動拡大を止め、スクロールバーの出没で
        # 本文幅が揺れないよう溝を確保し、内側スクロールの勢いが
        # 外側（ページの再読み込み等）へ伝わらないようにする
        # （タスクCK）。印刷規則は上書きしない。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("html{-webkit-text-size-adjust:100%;"
                          "text-size-adjust:100%}", css)
        self.assertIn("#scroll,aside,#sidebar #list{"
                      "scrollbar-gutter:stable;"
                      "overscroll-behavior:contain}", self.css)
        self.assertIn(".rendered pre,.rendered table{"
                      "overscroll-behavior-x:contain}", self.css)
        self.assertIn("html,.jobs,.events,.scrolltable,pre{"
                      "scrollbar-gutter:stable}", dev)
        self.assertIn(".jobs,.events,.scrolltable,pre{"
                      "overscroll-behavior:contain}", dev)
        self.assertIn("html,.remote-sidebar,.result{"
                      "scrollbar-gutter:stable}", remote_css)
        self.assertIn(".table-scroll{overscroll-behavior-x:contain}",
                      remote_css)

    def test_autofill_matches_field_colors(self):
        # ブラウザの自動入力は明るい地色を上書きするため、ダーク配色
        # では入力欄だけ浮き、文字色も地と合わなかった。全画面で
        # 入力欄の地色・文字色へそろえ、ライト配色では白地へ替える
        # （タスクCL）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:#eee;"
                      "box-shadow:0 0 0 1000px #303236 inset", self.css)
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:#1a1c1e;"
                      "box-shadow:0 0 0 1000px #ffffff inset", self.css)
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:var(--text);"
                      "box-shadow:0 0 0 1000px #2b2b2b inset", dev)
        self.assertIn("input:-webkit-autofill{"
                      "-webkit-text-fill-color:var(--text);"
                      "box-shadow:0 0 0 1000px #303236 inset", remote_css)
        for css in (dev, remote_css):
            self.assertIn("input:-webkit-autofill{"
                          "box-shadow:0 0 0 1000px #ffffff inset", css)
        # 自動入力後の文字と地のコントラスト（両テーマ）。
        for fg, bg in (("#eeeeee", "#303236"), ("#1a1c1e", "#ffffff"),
                       ("#e4e4e4", "#2b2b2b")):
            self.assertGreaterEqual(_contrast(fg, bg), 4.5, (fg, bg))

    def test_press_feedback_and_touch_action(self):
        # 押下時の反応が無く、タップ時の既定ハイライトとダブルタップ
        # 拡大の待ちも残っていた。チャット画面だけダーク配色の
        # ホバーも無く、remote画面の主要ボタンのホバー色は汎用
        # ボタンの規則に詳細度で負けて効いていなかった（タスクCL）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev):
            self.assertIn("button,select,summary{"
                          "touch-action:manipulation;"
                          "-webkit-tap-highlight-color:transparent}", css)
        self.assertIn("button,select,summary,.remote-sidebar nav a{"
                      "touch-action:manipulation;"
                      "-webkit-tap-highlight-color:transparent}",
                      remote_css)
        for css in (self.css, dev, remote_css):
            self.assertIn("button:active:not(:disabled){"
                          "filter:brightness(1.18)}", css)
            self.assertIn("button:active:not(:disabled){"
                          "filter:brightness(.94)}", css)
        # 送信ボタンと選択中チャットは地色が異なるため、汎用ホバーで
        # 上書きしない。ライト配色ではホバー色を明るい地へ替える。
        self.assertIn("button:hover:not(:disabled):not(.send){"
                      "background:#3a3d42}", self.css)
        self.assertIn("button:hover:not(:disabled):not(.send){"
                      "background:#e2e6eb}", self.css)
        self.assertIn(".send:hover:not(:disabled){"
                      "background:#ffffff}", self.css)
        self.assertIn("button.active:hover:not(:disabled){"
                      "background:#444850}", self.css)
        # 主要ボタンのホバーは詳細度を上げて汎用規則に勝たせる。
        self.assertIn("button.primary:hover:not(:disabled){"
                      "background:#c3d5f6}", remote_css)
        self.assertIn("button.primary:hover:not(:disabled){"
                      "background:#1e40af}", remote_css)

    def test_viewport_keyboard_and_color_scheme_meta(self):
        # ソフトウェアキーボード表示時にレイアウトが縮まないと、
        # 入力欄や送信ボタンがキーボードの下へ隠れる。対応ブラウザ
        # では interactive-widget=resizes-content で縮める。CSS読み込み
        # 前の地色・部品色も、color-scheme メタで両テーマ対応を
        # 先に伝える（タスクCL）。
        dev = read_static("dev.html")
        remote_html = (ROOT / "static" / "remote.html").read_text(
            encoding="utf-8")
        for html in (self.html, dev):
            self.assertIn("viewport-fit=cover,"
                          "interactive-widget=resizes-content", html)
        self.assertIn("viewport-fit=cover, "
                      "interactive-widget=resizes-content", remote_html)
        for html in (self.html, dev, remote_html):
            self.assertIn('<meta name="color-scheme" '
                          'content="dark light">', html)

    def test_scrollbar_color_matches_theme(self):
        # スクロールバーはOS既定の明るい色のままだとダーク配色で
        # 浮くため、補助文字色へそろえる。強制カラーモードでは
        # システム色へ戻す（タスクCM）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("*{scrollbar-color:var(--muted) transparent}",
                          css)
            self.assertIn("@media(forced-colors:active)"
                          "{*{scrollbar-color:auto}}", css)

    def test_heading_and_body_text_wrap(self):
        # 見出しの行の長さが大きく偏ったり、本文の最後の行に
        # 短い断片だけ残ったりしていたため、対応ブラウザでは
        # 見出しを balance、本文・リストを pretty で折り返す
        # （タスクCM）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("h1,h2,h3,h4,h5,h6{text-wrap:balance}", css)
            self.assertIn("p,li{text-wrap:pretty}", css)

    def test_input_focus_border_shows_current_field(self):
        # キーボード時のフォーカス輪郭はあるが、マウスで選んだ
        # 入力欄は枠色が変わらず現在位置が分かりにくかったため、
        # フォーカス中の欄の枠をアクセント色にする（タスクCM）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        self.assertIn("dialog input:not([type=checkbox]):focus,"
                      "dialog select:focus,dialog textarea:focus,"
                      "#chatSearch:focus{border-color:var(--accent)}",
                      self.css)
        for css in (dev, remote_css):
            self.assertIn("input:focus,select:focus,textarea:focus"
                          "{border-color:var(--accent)}", css)

    def test_media_fits_content_width(self):
        # 画像・動画に寸法指定が無いと本文幅を超えてはみ出し、
        # 横スクロールやレイアウト崩れを招くため、本文幅へ収めて
        # 縦横比を保つ（タスクCN）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("img,video{max-width:100%;height:auto}", css)

    def test_tab_size_matches_code_indent(self):
        # タブを含むコード・ログ・入力欄は既定のタブ幅8で
        # 字下げが過大になるため4へそろえる。remote画面の
        # 結果欄も対象にする（タスクCN）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev):
            self.assertIn("pre,textarea{tab-size:4}", css)
        self.assertIn("pre,textarea,.result{tab-size:4}", remote_css)

    def test_anchor_target_keeps_top_space(self):
        # アンカーやスキップリンクの移動先が画面上端へ張り付くと
        # 見出しが読みにくく、remote画面では上部に張り付く
        # 結果・未保存表示の下へ隠れるため、上に余白を残して
        # 止める（タスクCN）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        self.assertIn("html,#scroll{scroll-padding-top:"
                      "calc(16px + env(safe-area-inset-top))}", self.css)
        self.assertIn("html{scroll-padding-top:"
                      "calc(16px + env(safe-area-inset-top))}", dev)
        self.assertIn("html{scroll-padding-top:"
                      "calc(72px + env(safe-area-inset-top))}",
                      remote_css)

    def test_controls_do_not_select_text_on_click(self):
        # ボタン・summary・ナビは連打やドラッグで文字が選択されて
        # 反転し操作の邪魔になるため選択を止める。内容を持つ
        # チャット／ジョブ一覧のボタンはコピーできるよう戻す
        # （タスクCO）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev):
            self.assertIn("button,summary{-webkit-user-select:none;"
                          "user-select:none}", css)
        self.assertIn("button,summary,.remote-sidebar nav a{"
                      "-webkit-user-select:none;user-select:none}",
                      remote_css)
        self.assertIn(".chatitem button{-webkit-user-select:text;"
                      "user-select:text}", self.css)
        self.assertIn(".job{-webkit-user-select:text;user-select:text}",
                      dev)

    def test_code_glyphs_stay_distinct(self):
        # コード・ログは合字で記号が1文字に見えたり 0 と O を
        # 見分けにくかったりするため、合字を止めて斜線付きゼロと
        # 等幅数字にする。remote画面の結果欄も対象（タスクCO）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        glyphs = ("{font-variant-ligatures:none;"
                  "font-variant-numeric:tabular-nums slashed-zero}")
        for css in (self.css, dev):
            self.assertIn("pre,code" + glyphs, css)
        self.assertIn("pre,code,.result" + glyphs, remote_css)

    def test_user_invalid_field_border(self):
        # 入力欄は操作後に値が規則へ合わない場合でも送信するまで
        # 見た目が変わらなかったため、枠をエラー色にする。
        # 未操作の欄には出さない :user-invalid を使い、ライト
        # 配色では明るい地に合う濃さへ替える（タスクCO）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        selector = ("input:user-invalid,select:user-invalid,"
                    "textarea:user-invalid")
        self.assertIn(selector + "{border-color:#ffb4a9}", self.css)
        self.assertIn(selector + "{border-color:#b91c1c}", self.css)
        for css in (dev, remote_css):
            self.assertIn(selector + "{border-color:var(--bad)}", css)

    def test_japanese_line_break_is_strict(self):
        # 日本語の本文・見出しは小書き仮名や長音符が行頭へ来ると
        # 読みにくいため、禁則処理を厳しくする（タスクCP）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("h1,h2,h3,h4,h5,h6,p,li{line-break:strict}",
                          css)

    def test_link_underline_clears_text(self):
        # リンクの下線は文字の下部へ重なって読みにくいため、
        # 少し離して太さをそろえる（タスクCP）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("a{text-underline-offset:.18em;"
                          "text-decoration-thickness:.08em}", css)

    def test_textarea_resizes_vertically_only(self):
        # 複数行入力欄は横へ広げるとレイアウトが崩れるため、
        # 縦方向だけへそろえる。remote画面では一部の欄だけ
        # 指定されていた（タスクCP）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("textarea{resize:vertical}", css)

    def test_table_rows_are_striped_and_highlighted(self):
        # 表は行の区切りが罫線だけだと横に長い表で目がずれやすい
        # ため、偶数行に薄い地色を付け、指している行を少し濃く
        # する（タスクCQ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("tbody tr:nth-child(even)"
                          "{background:rgba(127,127,127,.08)}", css)
            self.assertIn("tbody tr:hover"
                          "{background:rgba(127,127,127,.16)}", css)


if __name__ == '__main__':
    unittest.main()
