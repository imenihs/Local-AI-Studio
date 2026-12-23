"""チャット・dev・remote画面アクセシビリティ回帰テストの続き。

tests/test_accessibility_ui.py が候補編集のファイル上限
（200,000バイト）へ達したため、タスクDT以降の追加分は
こちらへ分ける。
"""
import pathlib
import unittest
from tests.static_text import read_static

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AccessibilityUiContinuedTest(unittest.TestCase):
    def setUp(self):
        self.css = read_static("index.css")
        self.dev_css = read_static("dev.css")
        self.remote_css = read_static("remote.css")
        self.screens = (self.css, self.dev_css, self.remote_css)

    def test_quote_marks_follow_language(self):
        # 引用符は言語によらず日本語の「」『』へ
        # そろえており、英語・中国語の引用まで
        # 日本語の引用符で出て言語の区別がつか
        # なかったため、言語に合わせた引用符へ
        # 切り替える（タスクDT）。
        for css in self.screens:
            self.assertIn(
                'q:lang(en),q:lang(zh){quotes:"\u201c" "\u201d" '
                '"\u2018" "\u2019"}', css)

    def test_block_math_does_not_widen_page(self):
        # 数式表示（MathJax）の器は横へはみ出さない
        # よう止めていたが、素のMathMLの数式は止めて
        # おらず、長い式が狭い画面で本文を横へ押し
        # 広げ得たため、表示数式だけ内側で横へ送れる
        # ようにする（タスクDT）。
        for css in self.screens:
            self.assertIn("math{max-width:100%}", css)
            self.assertIn(
                "math[display=block]{display:block;"
                "overflow-x:auto;overflow-y:hidden;"
                "padding:.4em 0;overscroll-behavior-x:contain}", css)

    def test_hreflang_link_shows_language(self):
        # リンク先の言語（hreflang）は読み上げへだけ
        # 伝わり見た目では分からず、開いてから読め
        # ない言語だと気づくことがあったため、別タブ・
        # ダウンロード・メール・電話の印が付くリンクを
        # 除き、言語コードを併記する（タスクDT）。
        for css in self.screens:
            self.assertIn(
                'a[hreflang]:not([target=_blank])'
                ':not([download]):not([href^="mailto:"])'
                ':not([href^="tel:"]):not([aria-haspopup])'
                '::after{content:" [" attr(hreflang) "]";'
                'font-size:.85em;color:var(--muted)}', css)

    def test_table_row_focus_within_highlight(self):
        # 表の行はマウスを重ねたときだけ色が変わり、
        # キーボードで中のボタン・入力欄へ移った行は
        # 通常のままで、今どの行を操作しているか
        # 分からなかったため、フォーカスを含む行も
        # 同じ濃さで示し、強制カラーでは輪郭で示す
        # （タスクDU）。
        for css in self.screens:
            self.assertIn(
                "tbody tr:focus-within{"
                "background:rgba(127,127,127,.16)}", css)
            self.assertIn(
                "tbody tr:focus-within{"
                "outline:2px solid Highlight;"
                "outline-offset:-2px}", css)

    def test_disabled_field_text_color(self):
        # 無効な入力欄はiOS等で文字色指定が効かず
        # 既定の薄さで二重に薄くなり、ダーク配色では
        # 読みにくかったため、文字色を補助文字色へ
        # そろえて薄さは付けない。強制カラーでは
        # システム色へ戻す（タスクDU）。
        for css in self.screens:
            self.assertIn(
                "input:not([type=checkbox])"
                ":not([type=radio]):not([type=range])"
                ":not([type=color]):not([type=file])"
                ":disabled,select:disabled,"
                "textarea:disabled{color:var(--muted);"
                "-webkit-text-fill-color:var(--muted);"
                "opacity:1}", css)
            self.assertIn(
                "textarea:disabled{color:GrayText;"
                "-webkit-text-fill-color:GrayText}", css)

    def test_table_first_column_sticky(self):
        # 横へ送れる表は見出し行を上端へ固定しても
        # 先頭列が横へ消えて、どの行の値か分からなく
        # なったため、広い画面では先頭列を左端へ
        # 固定し、行の色も先頭列へ重ねる
        # （タスクDU）。
        for css in self.screens:
            self.assertIn(
                "@media screen and (min-width:701px){", css)
            self.assertIn(
                "thead th:first-child,tbody th:first-child,"
                "tbody td:first-child,tfoot th:first-child,"
                "tfoot td:first-child{position:sticky;left:0;"
                "z-index:1;background:var(--bg);"
                "box-shadow:inset -1px 0 0 var(--border);"
                "max-width:16em;overflow-wrap:anywhere}", css)
            self.assertIn("thead th:first-child{z-index:2}", css)
            self.assertIn(
                "tbody tr:hover>:first-child,"
                "tbody tr:focus-within>:first-child{"
                "background-image:linear-gradient("
                "rgba(127,127,127,.16),"
                "rgba(127,127,127,.16))}", css)

    def test_pdf_link_mark(self):
        # PDFへのリンクは通常のリンクと見分けが
        # 付かず、押して初めてPDF表示へ移ることが
        # 分からなかったため、別窓・ダウンロード・
        # ポップアップ・言語の印と重なる場合を除き
        # 種別の印を付ける（タスクDV）。
        for css in self.screens:
            self.assertIn(
                'a[href$=".pdf" i]:not([target=_blank])'
                ':not([download]):not([aria-haspopup])'
                ':not([hreflang])::after,'
                'a[type="application/pdf"]'
                ':not([target=_blank]):not([download])'
                ':not([aria-haspopup]):not([hreflang])'
                '::after{content:" [PDF]";'
                'font-size:.85em;color:var(--muted)}', css)

    def test_field_max_width_and_select_ellipsis(self):
        # 入力欄・選択欄・複数行欄は既定の幅や
        # 長い選択肢で親の幅を超えて格子・横並びを
        # 押し広げ得たため、親幅へ収め、選択欄で
        # 切れた選択肢は省略記号で示す（タスクDV）。
        for css in self.screens:
            self.assertIn(
                "input,select,textarea{max-width:100%}",
                css)
            self.assertIn(
                "select{text-overflow:ellipsis}", css)

    def test_heading_like_long_identifier_wraps(self):
        # 見出し・折りたたみの見出し・入力欄の
        # まとまりの見出し・表の題名・図の説明・
        # 定義の見出し語は、長いURLや識別子が
        # 入ると折り返せずに画面・紙幅を超え得た
        # ため、途中で折り返せるようにする
        # （タスクDV）。
        for css in self.screens:
            self.assertIn(
                "h1,h2,h3,h4,h5,h6,summary,legend,"
                "caption,figcaption,dt{"
                "overflow-wrap:anywhere}", css)

    def test_sort_direction_arrow(self):
        # 表の並び順は色と太字だけで示しており、
        # 昇順か降順かは読み上げへだけ伝わって
        # 見た目では区別が付かなかったため、
        # 向きの印でも示す（タスクDW）。
        for css in self.screens:
            self.assertIn(
                '[aria-sort=ascending]::after{'
                'content:" \u25b2";font-size:.85em}', css)
            self.assertIn(
                '[aria-sort=descending]::after{'
                'content:" \u25bc";font-size:.85em}', css)

    def test_embed_object_progress_fit_parent(self):
        # 埋め込み表示は印刷でだけ親幅へ収めて
        # おり、画面では既定の大きさで親の幅を
        # 超え得たため、画面でも親幅へ収めて
        # 高さを合わせる。進捗表示も量の表示と
        # 違って親幅へ収めておらず、行の中で
        # 下端へ寄っていたためそろえる
        # （タスクDW）。
        for css in self.screens:
            self.assertIn(
                "embed,object{max-width:100%;"
                "height:auto;vertical-align:middle}", css)
            self.assertIn(
                "progress{max-width:100%;"
                "vertical-align:middle}", css)

    def test_coarse_pointer_text_input_height(self):
        # タッチ操作ではボタン・選択欄・折りたたみの
        # 見出しだけ高さの下限があり、文字入力欄は
        # それより低くて押しにくかったため、同じ
        # 下限へそろえる（チェックボックス・
        # ラジオ・範囲・色・ファイル選択・隠し欄は
        # 対象外）（タスクDW）。
        for css in self.screens:
            self.assertIn(
                "@media(pointer:coarse){\n"
                "input:not([type=checkbox])"
                ":not([type=radio]):not([type=range])"
                ":not([type=color]):not([type=file])"
                ":not([type=hidden]){min-height:44px}",
                css)

    def test_file_link_kind_markers(self):
        # PDF以外のファイルへのリンクは通常の
        # リンクと見分けが付かず、押して初めて
        # 圧縮・データ・テキスト・文書・実行
        # ファイルであることが分からなかった
        # ため、種別の印でも示す（別窓・
        # ダウンロード・ポップアップの印と
        # 重なる場合はそちらを優先する）
        # （タスクDX）。
        excl = (":not([target=_blank])"
                ":not([download])"
                ":not([aria-haspopup])::after")
        categories = (
                (('zip', 'tar', 'gz', 'tgz', '7z', 'rar', 'bz2', 'xz'), '圧縮ファイル'),
                (('csv', 'json', 'xml', 'yaml', 'yml', 'toml'), 'データファイル'),
                (('txt', 'md', 'log'), 'テキストファイル'),
                (('doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'odt', 'ods', 'odp', 'rtf', 'epub'), '文書ファイル'),
                (('exe', 'msi', 'dmg', 'pkg', 'deb', 'rpm', 'appimage'), '実行ファイル'),
        )
        for css in self.screens:
            for exts, label in categories:
                expected = ",".join(
                    'a[href$=".%s" i]%s' % (ext, excl)
                    for ext in exts)
                expected += (
                    '{content:" [' + label + ']";'
                    "font-size:.85em;"
                    "color:var(--muted)}")
                self.assertIn(expected, css)

    def test_table_header_scope_alignment(self):
        # 表の見出しセルは行・列の区別なく
        # 中央寄せで、行見出しの長い名称が
        # 中央に寄って読み取りにくかったため、
        # 行見出しは行頭寄せ・列見出しは
        # 中央寄せへそろえる（タスクDX）。
        for css in self.screens:
            self.assertIn(
                "th[scope=row],th[scope=rowgroup]"
                "{text-align:start}", css)
            self.assertIn(
                "th[scope=col],th[scope=colgroup]"
                "{text-align:center}", css)

    def test_target_within_ancestor_outline(self):
        # ページ内リンクの移動先が節・項目の
        # 中にある場合は移動先自体だけが示され、
        # どの節・項目の中か分かりにくかった
        # ため、含む側も破線で示す（移動先自体が
        # 節・項目の場合は従来の実線を保つ）
        # （タスクDX）。
        for css in self.screens:
            self.assertIn(
                "section:target-within:not(:target),"
                "article:target-within:not(:target)"
                "{outline:1px dashed var(--accent);"
                "outline-offset:4px}", css)
            self.assertIn(
                "li:target-within:not(:target)"
                "{outline:1px dashed var(--accent);"
                "outline-offset:2px}", css)


    def test_link_and_state_marker_alt_text(self):
        # リンク・状態の印（↗・↓・✉・☎・▾・
        # ▲▼）は見た目だけの記号で、読み上げ
        # では記号名が読まれたり、aria-haspopup・
        # aria-sortで既に伝わる状態が二重に
        # なったりしたため、生成コンテンツの
        # 代替テキストで意味を伝える（状態と
        # 重複する印は空にする）（タスクDY）。
        for css in self.screens:
            self.assertIn(
                'a[target=_blank]::after'
                '{content:" ↗" / "（別窓）"}', css)
            self.assertIn(
                'a[download]:not([target=_blank])'
                ':not([aria-haspopup])::after'
                '{content:" ↓" / "（ダウンロード）"}',
                css)
            self.assertIn(
                'a[href^="mailto:"]:not([download])'
                ':not([target=_blank])'
                ':not([aria-haspopup])::after'
                '{content:" ✉" / "（メール）"}', css)
            self.assertIn(
                'a[href^="tel:"]:not([download])'
                ':not([target=_blank])'
                ':not([aria-haspopup])::after'
                '{content:" ☎" / "（電話）"}', css)
            self.assertIn(
                '[aria-haspopup]'
                ':not([aria-haspopup=false])::after'
                '{content:" ▾" / ""}', css)
            self.assertIn(
                '[aria-sort=ascending]::after'
                '{content:" ▲" / ""}', css)
            self.assertIn(
                '[aria-sort=descending]::after'
                '{content:" ▼" / ""}', css)

    def test_rtl_direction_reverses_start_side(self):
        # 右から左へ読む言語（dir=rtl）では引用
        # の線・表の題名・先頭列の固定・スキップ
        # リンク等が左側に残って行頭と合わな
        # かったため、行頭側へ反転する
        # （タスクDY）。
        for css in self.screens:
            self.assertIn(
                "blockquote:dir(rtl){border-left:0;"
                "padding-left:0;"
                "border-right:3px solid var(--border);"
                "padding-right:12px}", css)
            self.assertIn(
                "caption:dir(rtl){text-align:right}",
                css)
            self.assertIn(
                ".skipLink:dir(rtl){left:auto;"
                "right:calc(8px + "
                "env(safe-area-inset-right))}", css)
            self.assertIn(
                "input[type=file]:dir(rtl)"
                "::file-selector-button"
                "{margin-right:0;margin-left:.6em}",
                css)
            self.assertIn(
                "input:dir(rtl)"
                "::-webkit-date-and-time-value"
                "{text-align:right}", css)
            self.assertIn(
                "@media screen and (min-width:701px){\n"
                "thead th:first-child:dir(rtl),"
                "tbody th:first-child:dir(rtl),"
                "tbody td:first-child:dir(rtl),"
                "tfoot th:first-child:dir(rtl),"
                "tfoot td:first-child:dir(rtl)"
                "{left:auto;right:0;"
                "box-shadow:inset 1px 0 0 "
                "var(--border)}", css)

    def test_browser_inner_parts_and_readonly_cursor(self):
        # 量の目盛り（meter）の注意・危険の域は
        # WebKit系の内部部品だけ色をそろえて
        # おり、Firefoxでは通常の色のままだった
        # ためそろえ、折りたたみの三角・入力欄
        # の内側枠・読み取り専用欄のカーソルも
        # ブラウザ・状態でそろえる（タスクDY）。
        for css in self.screens:
            self.assertIn(
                "meter:-moz-meter-sub-optimum"
                "::-moz-meter-bar"
                "{background:var(--warn,#e5c17a)}",
                css)
            self.assertIn(
                "meter:-moz-meter-sub-sub-optimum"
                "::-moz-meter-bar"
                "{background:var(--bad,#ff9b9b)}",
                css)
            self.assertIn(
                "summary::-webkit-details-marker"
                "{color:var(--accent)}", css)
            self.assertIn(
                "input::-moz-focus-inner"
                "{border:0;padding:0}", css)
            self.assertIn(
                "input[readonly]:not(:disabled),"
                "textarea[readonly]:not(:disabled),"
                "input[aria-readonly=true]"
                ":not(:disabled),"
                "textarea[aria-readonly=true]"
                ":not(:disabled){cursor:text}", css)

    def test_mixed_and_expanded_state_marks(self):
        # 一部選択（aria-checked・aria-pressedの
        # mixed）は読み上げへだけ伝わり、選択済み・
        # 未選択と見分けが付かなかったため破線で
        # 示し、展開中のポップアップの印は閉じた
        # ときと同じ下向きのままで開いていることが
        # 分からなかったため上向きへ変える
        # （タスクDZ）。
        for css in self.screens:
            self.assertIn(
                "[aria-checked=mixed],"
                "[aria-pressed=mixed]"
                "{outline:2px dashed var(--accent);"
                "outline-offset:-2px;font-weight:600}",
                css)
            self.assertIn(
                '[aria-haspopup]'
                ':not([aria-haspopup=false])'
                '[aria-expanded=true]::after'
                '{content:" ▴" / ""}', css)
            self.assertIn(
                "@media(forced-colors:active){\n"
                "[aria-checked=mixed],"
                "[aria-pressed=mixed]"
                "{outline:2px dashed Highlight;"
                "outline-offset:-2px}", css)

    def test_button_and_image_inputs_match_buttons(self):
        # ボタン型の入力欄（submit・reset・button）
        # はbutton要素と見た目がそろわず、画像型は
        # 親幅を超え得て、印刷ではbutton要素だけ
        # 消えてこれらが紙に残っていたため
        # そろえる（タスクDZ）。
        for css in self.screens:
            self.assertIn(
                "input[type=submit],input[type=reset],"
                "input[type=button]{font:inherit;"
                "color:inherit;"
                "background:rgba(127,127,127,.18);"
                "border:1px solid var(--border);"
                "border-radius:6px;padding:7px 12px;"
                "cursor:pointer}", css)
            self.assertIn(
                "input[type=image]{max-width:100%;"
                "height:auto;vertical-align:middle}",
                css)
            self.assertIn(
                "@media print{\n"
                "input[type=submit],input[type=reset],"
                "input[type=button],input[type=image]"
                "{display:none!important}", css)

    def test_audio_player_uses_parent_width(self):
        # 音声プレーヤーは既定の幅が狭く、狭い
        # 画面では再生位置のつまみを細かく
        # 動かしにくかったため、親幅まで広げる
        # （タスクDZ）。
        for css in self.screens:
            self.assertIn(
                "audio{width:min(100%,32em)}", css)

    def test_coarse_pointer_range_color_file_targets(self):
        # タッチ操作では範囲・色・ファイル選択の
        # 入力欄が文字入力欄の高さ下限から外れて
        # おり、つまみの移動範囲や色の見本・
        # ファイル選択ボタンが小さくて押しにく
        # かったため、粗いポインタではボタン等と
        # 同じ44pxへそろえる（タスクEA）。
        for css in self.screens:
            self.assertIn(
                "@media(pointer:coarse),"
                "(any-pointer:coarse){\n"
                "input[type=range],input[type=file]"
                "{min-height:44px}", css)
            self.assertIn(
                "input[type=color]{min-width:44px;"
                "min-height:44px}", css)
            self.assertIn(
                "input[type=file]::file-selector-button"
                "{box-sizing:border-box;"
                "min-height:44px}", css)

    def test_pdf_embed_and_video_fit_screen(self):
        # PDFの埋め込み表示は高さが既定の小ささの
        # ままで1ページも読めず、動画は縦長だと
        # 画面の高さを超えて操作部が画面外へ出得た
        # ため、PDFは読める高さへ広げ、動画は
        # 画面内に収めて余白を黒地にする
        # （タスクEA）。
        for css in self.screens:
            self.assertIn(
                'object[type="application/pdf"],'
                'embed[type="application/pdf"]'
                "{display:block;width:100%;"
                "height:min(75dvh,48em);"
                "background:#ffffff}", css)
            self.assertIn(
                "video{max-height:80dvh;"
                "background:#000000;"
                "object-fit:contain}", css)

    def test_dialog_backdrop_blurs_behind(self):
        # ダイアログとポップオーバーの背景は暗転
        # だけで後ろの文字が透けて読み取りの邪魔に
        # なるため、少しぼかして後ろを落とし、
        # 透明度を減らす設定・強制カラー・更新の
        # 遅い／できない表示ではぼかしを外す
        # （タスクEA）。
        for css in self.screens:
            self.assertIn(
                "dialog::backdrop,[popover]::backdrop"
                "{-webkit-backdrop-filter:blur(2px);"
                "backdrop-filter:blur(2px)}", css)
            self.assertIn(
                "@media(prefers-reduced-transparency:"
                "reduce),(forced-colors:active),"
                "(update:slow),(update:none){\n"
                "dialog::backdrop,[popover]::backdrop"
                "{-webkit-backdrop-filter:none;"
                "backdrop-filter:none}", css)


    def test_listbox_options_have_room(self):
        # 複数選択・一覧表示の選択欄
        # （select[multiple]・size指定）は選択肢の
        # 余白がブラウザ既定の狭さで、行が詰まって
        # 読みにくく、タッチ操作では隣の選択肢を
        # 押し間違えやすかったため、余白を広げ、
        # 粗いポインタではさらに広げる
        # （タスクEB）。
        for css in self.screens:
            self.assertIn(
                "select[multiple] option,"
                "select[size] option"
                "{padding:.3em .5em}", css)
            self.assertIn(
                "@media(pointer:coarse),"
                "(any-pointer:coarse){\n"
                "select[multiple] option,"
                "select[size] option"
                "{padding:.55em .6em}", css)

    def test_choice_label_shows_keyboard_focus(self):
        # チェックボックス・ラジオボタンは
        # キーボードフォーカスが小さな四角・丸
        # だけに付き、どの項目を選ぼうとしている
        # か見失いやすかったため、ラベル全体へも
        # 輪郭を付ける（強制カラーではHighlight色）
        # （タスクEB）。
        for css in self.screens:
            self.assertIn(
                "label:has(>input[type=checkbox]"
                ":focus-visible),"
                "label:has(>input[type=radio]"
                ":focus-visible)"
                "{outline:2px solid var(--accent);"
                "outline-offset:2px;"
                "border-radius:4px}", css)
            self.assertIn(
                "@media(forced-colors:active){\n"
                "label:has(>input[type=checkbox]"
                ":focus-visible),"
                "label:has(>input[type=radio]"
                ":focus-visible)"
                "{outline:2px solid Highlight;"
                "outline-offset:2px}", css)

    def test_print_shows_edit_dates_and_data_values(self):
        # 印刷では追記・削除の日時（ins・delの
        # datetime）と機械可読値（dataのvalue）が
        # 紙に残らず、いつ直したか・正確な値が
        # 分からなかったため、リンク先や引用元と
        # 同じく併記する（タスクEB）。
        for css in self.screens:
            self.assertIn(
                "ins[datetime]::after,"
                "del[datetime]::after"
                '{content:" (" attr(datetime) ")";'
                "font-size:.85em;color:#333333}", css)
            self.assertIn(
                "data[value]::after"
                '{content:" (" attr(value) ")";'
                "font-size:.85em;color:#333333}", css)

    def test_listbox_checked_option_is_readable(self):
        # 一覧表示の選択欄で選択済みの選択肢は
        # ブラウザ既定の地色の上にアクセント色の
        # 文字が乗り、色が近くなって読みにくかった
        # ため、地色と文字色を対でそろえる
        # （強制カラーではHighlight色の対）
        # （タスクEC）。
        for css in self.screens:
            self.assertIn(
                "select[multiple] option:checked,"
                "select[size] option:checked"
                "{background:var(--accent);"
                "color:var(--bg)}", css)
            self.assertIn(
                "@media(forced-colors:active){\n"
                "select[multiple] option:checked,"
                "select[size] option:checked"
                "{background:Highlight;"
                "color:HighlightText}", css)

    def test_code_and_identifier_inputs_stay_ltr(self):
        # dir=rtlではコードとメール・URL・電話・
        # 数値の入力欄まで右から左へ並び、記号や
        # 桁の順序が読み取りにくかったため、
        # 左から右の並びへ固定する（タスクEC）。
        for css in self.screens:
            self.assertIn(
                "pre{direction:ltr;text-align:left}", css)
            self.assertIn(
                "code,kbd,samp,var"
                "{unicode-bidi:isolate;direction:ltr}", css)
            self.assertIn(
                "input[type=email],input[type=url],"
                "input[type=tel],input[type=number]"
                "{direction:ltr;text-align:left}", css)

    def test_bare_iframe_uses_wide_aspect(self):
        # 寸法指定の無い埋め込み表示（iframe）は
        # 既定の小さな箱のままで、動画等の埋め込みが
        # 読めず操作もしにくかったため、本文幅に
        # 合わせて16:9で広げる（タスクEC）。
        for css in self.screens:
            self.assertIn(
                "iframe:not([width]):not([height])"
                "{display:block;width:100%;"
                "aspect-ratio:16/9;height:auto;"
                "max-height:80dvh}", css)

    def test_ruby_and_abbreviation_use_fitted_glyphs(self):
        # ルビの読み仮名は通常の仮名字形のままで
        # 小さな文字がつぶれて読みにくく、略語の
        # 英字も本文と同じ大きさの大文字で目立ち
        # すぎていたため、ルビ用字形と小さい
        # 大文字へそろえる（タスクED）。
        for css in self.screens:
            self.assertIn(
                "rt{font-variant-east-asian:ruby}", css)
            self.assertIn(
                "abbr{font-variant-caps:all-small-caps;"
                "letter-spacing:.03em}", css)

    def test_container_edge_margins_are_trimmed(self):
        # 引用・図版・箇条書き・表のセル・
        # 折りたたみ・ダイアログ・ポップオーバーは
        # 先頭・末尾の子要素の余白が内側へ残り
        # 上下の間隔がそろわなかったため、端の
        # 余白を切り取る（タスクED）。
        for css in self.screens:
            self.assertIn(
                "blockquote,figure,li,td,th,details,"
                "dialog,[popover]{margin-trim:block}",
                css)

    def test_datalist_picker_indicator_matches_datetime(self):
        # 候補一覧付き入力欄（datalist）の候補
        # ボタンは日時欄のボタンと違い押せることが
        # カーソルで分からず、印刷では候補・日時の
        # ボタンまで紙に残っていたため、カーソルと
        # 薄さをそろえ、印刷では隠す（タスクED）。
        for css in self.screens:
            self.assertIn(
                "input[list]"
                "::-webkit-calendar-picker-indicator"
                "{cursor:pointer;opacity:.7}", css)
            self.assertIn(
                "input[list]"
                "::-webkit-calendar-picker-indicator:hover"
                "{opacity:1}", css)
            self.assertIn(
                "@media print{\n"
                "input[list]"
                "::-webkit-calendar-picker-indicator,"
                "input[type=date]"
                "::-webkit-calendar-picker-indicator,"
                "input[type=time]"
                "::-webkit-calendar-picker-indicator,"
                "input[type=datetime-local]"
                "::-webkit-calendar-picker-indicator,"
                "input[type=month]"
                "::-webkit-calendar-picker-indicator,"
                "input[type=week]"
                "::-webkit-calendar-picker-indicator"
                "{display:none}", css)

    def test_scroll_containers_reserve_scrollbar_gutter(self):
        # コード表示・複数行欄・一覧表示の選択欄・
        # ダイアログ・ポップオーバーは、スクロール
        # バーが出た瞬間に中身の幅が狭くなり、行の
        # 折り返し位置や選択肢の見え方がずれた
        # ため、バーの溝を確保する（タスクEE）。
        for css in self.screens:
            self.assertIn(
                "pre,textarea,select[multiple],"
                "select[size],dialog,[popover]"
                "{scrollbar-gutter:stable}", css)

    def test_generated_marks_use_text_presentation(self):
        # リンク・並び順・ポップアップの印は環境に
        # よって色付き絵文字で出て、大きさ・色が
        # 本文と合わなかったため、文字としての
        # 字形へそろえる（タスクEE）。
        for css in self.screens:
            self.assertIn(
                "a::after,[aria-sort]::after,"
                "[aria-haspopup]::after"
                "{font-variant-emoji:text}", css)

    def test_print_headings_and_figure_captions_not_orphaned(self):
        # 印刷では折りたたみの見出し・見出し群だけが
        # ページ末尾へ残って中身が次ページへ送られ、
        # 図の説明だけが図から離れ得たため、見出しと
        # 中身・図と説明を離さない（タスクEE）。
        for css in self.screens:
            self.assertIn(
                "@media print{\n"
                "summary,hgroup{break-after:avoid}\n"
                "figcaption{break-before:avoid}", css)

    def test_dev_stylesheet_is_external_and_served(self):
        # dev.htmlはインラインstyleで候補編集上限
        # （200,000バイト）近傍まで膨らみ、CSS追加の
        # たびにコメント短縮が要っていたため、規則を
        # static/dev.cssへ分離した（タスクEF）。読み込み
        # linkと配信ルート・公開許可リストの登録が
        # そろっていることを固定する。
        dev_html = read_static("dev.html")
        self.assertIn(
            '<link rel="stylesheet" href="static/dev.css">', dev_html)
        self.assertNotIn("<style>", dev_html)
        integration = (ROOT / "studio" / "integration.py").read_text(
            encoding="utf-8")
        # 配信は列挙した静的ファイル名だけ（設計ID Rの分割分を含む）。
        for asset in ("dev.css", "dev-components.css", "dev-core.js",
                      "dev-accessibility.css", "dev-jobs.js",
                      "dev-workflows.js", "remote-ops.js", "remote-admin.js",
                      "remote-settings-changes.js",
                      "remote-settings-save.js",
                      "remote-settings-grants.js"):
            self.assertIn(f"('{asset}'", integration, asset)
        for name in ("app.py", "mcp_gateway.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("'/static/dev.css'", text, name)
            self.assertIn("'/static/dev-core.js'", text, name)

    def test_images_follow_exif_orientation(self):
        # 画像は撮影時の向き（EXIF）をブラウザ既定
        # 任せにしており、既定で向きを直さない環境
        # ではスマホで撮った写真が横倒し・逆さまに
        # 出得たため、撮影時の向きで出すよう画面・
        # 印刷とも明示する（タスクEG）。
        for css in self.screens:
            self.assertIn(
                "@media screen{\n"
                "img{image-orientation:from-image}", css)
            self.assertIn(
                "@media print{\n"
                "img{image-orientation:from-image}", css)

    def test_dir_auto_code_and_textarea_use_plaintext_bidi(self):
        # 行ごとに言語が混ざるコード表示・複数行欄で
        # 方向を内容から決める場合（dir=auto）は、
        # 先頭行の方向で全体が決まり、逆方向の行の
        # 記号・数字の並びが崩れ得たため、行ごとに
        # 内容の先頭の強い文字で方向を決める分離へ
        # そろえる（タスクEG）。
        for css in self.screens:
            self.assertIn(
                "pre[dir=auto],textarea[dir=auto]"
                "{unicode-bidi:plaintext}", css)

    def test_print_shows_exact_time_datetime(self):
        # 印刷では相対表示の日時（timeのdatetime）が
        # 紙に残らず、いつの記録か正確に分からな
        # かったため、追記・削除の日時と同じく
        # 併記する（タスクEG）。
        for css in self.screens:
            self.assertIn(
                "time[datetime]::after"
                '{content:" (" attr(datetime) ")";'
                "font-size:.85em;color:#333333}", css)




    def test_images_fit_without_distortion(self):
        # 画像・画像型入力は動画・SVGと違い
        # 収め方が既定任せで、幅・高さの両方が
        # 決まると縦横比が崩れて歪み得たため、
        # 全体が見える収め方と中央寄せへ
        # そろえる（タスクEH）。
        for css in self.screens:
            self.assertIn(
                "@media screen{\n"
                "img,input[type=image]"
                "{object-fit:contain;"
                "object-position:center}", css)
            self.assertIn(
                "@media print{\n"
                "img{object-fit:contain;"
                "object-position:center}", css)

    def test_inline_svg_uses_text_color_and_parent_clicks(self):
        # インラインSVGは塗りが既定の黒のままで、
        # ダーク配色ではアイコン・図版が地へ
        # 沈んで見えず、ボタン・リンク内のSVGは
        # クリックの対象がSVG側になって操作の
        # 判定がずれ得たため、文字色で塗り、
        # 操作は親へ通す（タスクEH）。
        for css in self.screens:
            self.assertIn(
                "object-position:center}\n"
                "svg{fill:currentColor}\n"
                "button svg,a svg"
                "{pointer-events:none}", css)
            self.assertIn(
                "object-position:center}\n"
                "svg{fill:currentColor}\n"
                "input[type=search]", css)

    def test_print_hides_inner_input_and_video_controls(self):
        # 印刷では検索・数値・ファイル選択・
        # 自動入力等の入力欄内部のボタンと動画の
        # 操作部が紙に残り、押せない部品が値の
        # 読み取りを邪魔していたため、日時・候補
        # ボタンと同じく隠す（タスクEH）。
        for css in self.screens:
            self.assertIn(
                "input[type=search]"
                "::-webkit-search-cancel-button,"
                "input[type=search]"
                "::-webkit-search-results-button,"
                "input[type=number]"
                "::-webkit-inner-spin-button,"
                "input[type=number]"
                "::-webkit-outer-spin-button,"
                "input[type=file]"
                "::file-selector-button,"
                "input::-webkit-clear-button,"
                "input::-ms-clear,"
                "input[type=password]::-ms-reveal,"
                "input"
                "::-webkit-contacts-auto-fill-button,"
                "input"
                "::-webkit-credentials-auto-fill-button,"
                "input::-webkit-caps-lock-indicator,"
                "video::-webkit-media-controls"
                "{display:none}", css)

    def test_icons_and_choice_inputs_do_not_shrink(self):
        # ボタン・リンク内のアイコン（SVG・画像）と
        # ラベル内のチェックボックス・ラジオは、
        # 横並びの中で幅が足りないと潰れて形が崩れ、
        # 押せる範囲も狭くなっていたため、縮まない
        # ようにする（タスクEI）。
        for css in self.screens:
            self.assertIn(
                "button svg,a svg,button img,a img"
                "{flex:none}", css)
            self.assertIn(
                "label>input[type=checkbox],"
                "label>input[type=radio]{flex:none}", css)

    def test_label_for_shows_pointer_cursor(self):
        # for属性で入力欄と結ばれたラベルは、押して
        # も欄へ移れるのにカーソルが通常のままで
        # 押せることが分からなかったため、指
        # カーソルへそろえる（タスクEI）。
        for css in self.screens:
            self.assertIn("label[for]{cursor:pointer}", css)

    def test_print_hides_password_field(self):
        # 印刷ではパスワード欄の伏せ字が紙に残り、
        # 文字数だけでも読み取れてしまうため、
        # 欄ごと隠す（タスクEI）。
        for css in self.screens:
            self.assertIn(
                "@media print{\n"
                "input[type=password]"
                "{visibility:hidden}", css)

    def test_interactive_roles_show_pointer_without_selection(self):
        # ボタン・リンク・タブ等の役割（role）を
        # 付けた要素は、読み上げへ押せることが
        # 伝わってもカーソルが通常のままで、連打や
        # ドラッグで文字が選択されて操作の邪魔に
        # なっていたため、操作不可・処理中を除き
        # 指カーソルにして文字選択を止める
        # （タスクEJ）。
        for css in self.screens:
            self.assertIn(
                "[role=button]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=link]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=tab]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=menuitem]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=menuitemcheckbox]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=menuitemradio]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=option]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=checkbox]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=radio]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=switch]:not([aria-disabled=true]):not([aria-busy=true]),"
                "[role=treeitem]:not([aria-disabled=true]):not([aria-busy=true]){cursor:pointer;-webkit-user-select:none;user-select:none}", css)

    def test_anchor_targets_are_outlined(self):
        # ページ内リンクの移動先は節・見出しだけ
        # 枠線で示しており、段落・項目・定義・図・
        # 引用・表の行へ移った場合はどこへ移動
        # したか分からなかったため、同じ枠線で
        # 示す（タスクEJ）。
        for css in self.screens:
            self.assertIn(
                "p:target,li:target,dt:target,dd:target,"
                "figure:target,blockquote:target,"
                "tr:target{outline:2px solid var(--accent);"
                "outline-offset:2px}", css)

    def test_print_keeps_value_and_media_colors(self):
        # 印刷では色そのものが値や内容である
        # 色見本・範囲と、画像・動画・図版の色が
        # 省かれて読み取れなくなり得たため、
        # 強調・進捗・選択部品と同じく色を保つ
        # （タスクEJ）。
        for css in self.screens:
            self.assertIn(
                "@media print{\n"
                "img,video,canvas,svg,input[type=range],"
                "input[type=color],"
                "input[type=color]::-webkit-color-swatch,"
                "input[type=color]::-moz-color-swatch{"
                "-webkit-print-color-adjust:exact;"
                "print-color-adjust:exact}", css)

    def test_form_controls_can_shrink_in_rows(self):
        # 入力欄・選択欄・複数行欄は横並びの中で
        # 既定の最小幅より狭くなれず、器を押し
        # 広げて横へはみ出し得たため、器に合わせて
        # 縮めるようにする（タスクEK）。
        for css in self.screens:
            self.assertIn(
                "input,select,textarea{min-width:0}", css)

    def test_summary_and_image_map_area_show_pointer(self):
        # 折りたたみ見出しは画面によって指カーソル
        # が付く範囲が違い、画像マップの領域は
        # リンク先があるのに通常カーソルのまま
        # だったため、指カーソルへそろえる
        # （タスクEK）。
        for css in self.screens:
            self.assertIn(
                "summary,area[href]{cursor:pointer}", css)

    def test_print_keeps_label_with_its_field(self):
        # 印刷ではラベルだけが前ページの末尾に
        # 残り、対応する入力欄が次ページへ離れて
        # どの欄の説明か分からなくなり得たため、
        # 直後での改ページを避ける（タスクEK）。
        for css in self.screens:
            self.assertIn(
                "@media print{\n"
                "label{break-after:avoid}", css)

    def test_hover_feedback_for_non_button_controls(self):
        # 折りたたみ見出しと入力欄へ結ばれた
        # ラベル、ボタン・リンク・タブ等の役割
        # 要素は指カーソルでもホバーで色・地色・
        # 枠が変わらず、押せる範囲が分かりにく
        # かったため、ホバーできる環境では反応を
        # 示す（タスクEL）。
        for css in self.screens:
            self.assertIn(
                "@media screen and (hover:hover){\n"
                "summary:hover,label[for]:hover"
                "{color:var(--accent)}", css)
            self.assertIn(
                "[role=tab]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true])"
                ":not([aria-selected=true]),"
                "[role=menuitem]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true]),"
                "[role=option]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true])"
                ":not([aria-selected=true]),"
                "[role=treeitem]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true])"
                ":not([aria-selected=true])"
                "{background:rgba(127,127,127,.16)}", css)
            self.assertIn(
                "[role=button]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true]),"
                "[role=checkbox]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true]),"
                "[role=radio]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true]),"
                "[role=switch]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true])"
                "{outline:1px solid var(--accent);"
                "outline-offset:2px}", css)
            self.assertIn(
                "[role=link]:hover"
                ":not([aria-disabled=true])"
                ":not([aria-busy=true])"
                "{text-decoration:underline;"
                "text-underline-offset:.18em}", css)
            self.assertIn(
                "@media(forced-colors:active){\n"
                "summary:hover,label[for]:hover"
                "{color:Highlight}", css)

    def test_checkbox_and_radio_size_and_alignment(self):
        # チェックボックスとラジオは既定の
        # 大きさが本文文字より小さく、行の中で
        # は位置も文字とそろわず押しにくかった
        # ため、少し大きくして文字の中心へ
        # 合わせる（タスクEL）。
        for css in self.screens:
            self.assertIn(
                "input[type=checkbox],"
                "input[type=radio]{width:1.15em;"
                "height:1.15em;"
                "vertical-align:-.18em}", css)

    def test_print_listbox_shows_options_and_selection(self):
        # 印刷では一覧表示の選択欄は画面の
        # 高さで切れて下の選択肢が紙に残らず、
        # 選択済みの選択肢は白文字に黒地の
        # 指定のうち地色だけ省かれて白地に
        # 白文字になり得たため、高さを内容に
        # 合わせ、選択済みの色を保つ
        # （タスクEL）。
        for css in self.screens:
            self.assertIn(
                "@media print{\n"
                "select[multiple],select[size]"
                "{height:auto!important;"
                "max-height:none;overflow:visible}",
                css)
            self.assertIn(
                "select[multiple] option:checked,"
                "select[size] option:checked"
                "{-webkit-print-color-adjust:exact;"
                "print-color-adjust:exact}", css)

    def test_search_text_highlight_is_visible(self):
        # ページ内検索の一致箇所はブラウザ既定の
        # 黄色地のままで、ダーク配色では文字色と
        # 合わず、現在の一致と他の一致の区別も
        # 付きにくかったため、対応ブラウザでは
        # 画面の配色へそろえ、現在の一致は濃い色で
        # 示す（強制カラーではHighlight色と下線）
        # （タスクEM）。
        for css in self.screens:
            self.assertIn(
                "::search-text{background:#f5c542;"
                "color:#161719}", css)
            self.assertIn(
                "::search-text:current{"
                "background:#ff8a3d;color:#161719}", css)
            self.assertIn(
                "::search-text{background:Highlight;"
                "color:HighlightText}", css)
            self.assertIn(
                "::search-text:current{"
                "background:Highlight;color:HighlightText;"
                "text-decoration:underline}", css)

    def test_autofill_buttons_show_pointer_and_hide_in_print(self):
        # 強いパスワード・クレジットカードの
        # 自動入力ボタンは連絡先・資格情報の
        # ボタンと違い押せることがカーソルで
        # 分からず、印刷でも紙に残り得たため、
        # カーソルと印刷での非表示をそろえる
        # （タスクEM）。
        for css in self.screens:
            self.assertIn(
                "input::-webkit-strong-password-"
                "auto-fill-button,"
                "input::-webkit-credit-card-"
                "auto-fill-button{cursor:pointer}", css)
            self.assertIn(
                "@media print{\n"
                "input::-webkit-strong-password-"
                "auto-fill-button,"
                "input::-webkit-credit-card-"
                "auto-fill-button{display:none}", css)

    def test_print_undims_inert_and_disabled_regions(self):
        # 印刷では操作できない領域・無効な
        # 入力欄のまとまり・操作不可の要素が
        # 画面の薄さのまま紙に出て値が読み取り
        # にくかったため、薄さを解いて読み取れる
        # 濃さにする（タスクEM）。
        for css in self.screens:
            self.assertIn(
                "[inert],fieldset:disabled,"
                "[aria-disabled=true]{opacity:1}", css)


if __name__ == "__main__":
    unittest.main()
