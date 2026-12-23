"""画面アクセシビリティの回帰テスト: 印刷、表示環境の違い、ブラウザごとの差。"""
import pathlib
import unittest
from tests.static_text import read_static

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AccessibilityUiMediaTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = read_static("index.css")

    def test_scripting_display_mode_and_monochrome(self):
        # JavaScriptが無効な環境では案内文が出ても操作部品は
        # 通常の見た目のままで押せば動くように見え、アプリと
        # して開いた表示では引っ張る操作で再読み込みが走って
        # 入力途中の内容を失いかねず、モノクロ表示ではリンクの
        # 色の違いが消えて本文と見分けが付かなかったため、
        # JS依存部品の薄さと押せないカーソル・引っ張り更新の
        # 停止・リンクの下線で示す（タスクDF）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(scripting:none){", css)
            self.assertIn("button,input,select,textarea"
                          "{opacity:.55;cursor:not-allowed}", css)
            self.assertIn("@media(display-mode:standalone),"
                          "(display-mode:fullscreen){", css)
            self.assertIn("body{overscroll-behavior-y:none}", css)
            self.assertIn("@media(monochrome){", css)
            self.assertIn("a{text-decoration:underline;"
                          "text-underline-offset:.15em}", css)

    def test_print_page_numbers_and_table_caption(self):
        # 印刷ではページ番号が無く紙の順序が分からず、電話番号
        # のリンク先も紙に残らず、表の題名の位置も既定任せ
        # だったため、ページ番号と総ページ数・電話リンクの
        # 併記・題名を表の上へそろえる（タスクDF）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn('@page{@bottom-center{content:counter(page)'
                          '" / "counter(pages);font-size:9pt;'
                          'color:#333333}}', css)
            self.assertIn('a[href^="tel:"]::after'
                          '{content:" (" attr(href) ")"}', css)
            self.assertIn("caption{caption-side:top}", css)

    def test_ruby_definition_and_heading_kerning(self):
        # ルビは読みの位置と配分が既定任せで、定義・出典・
        # 連絡先は斜体を止めただけでは本文と見分けが付かず、
        # 見出しの字詰めと欧文の行分割も既定任せだったため、
        # ルビの上配置・太さと補助文字色・字詰めと
        # ハイフネーションへそろえる（タスクDF）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("ruby{ruby-position:over;"
                          "ruby-align:space-around}", css)
            self.assertIn("dfn{font-weight:650}", css)
            self.assertIn("cite,address{color:var(--muted)}", css)
            self.assertIn("h1,h2,h3,h4,h5,h6{font-kerning:normal;"
                          "font-optical-sizing:auto}", css)
            self.assertIn('[lang^="en"]{hyphens:auto}', css)

    def test_less_contrast_and_landscape_short_height(self):
        # コントラストを弱めるOS設定への配慮が無く境界線と
        # 無効ボタンが通常の濃さのままで、横向きで高さの低い
        # 画面ではダイアログとポップオーバーの上下余白が
        # 相対的に大きく表示できる高さが削られていたため、
        # 境界を地色へ寄せて無効ボタンを薄くし、余白を詰める
        # （タスクDG）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media screen and "
                          "(prefers-contrast:less){", css)
            self.assertIn(":root{--border:#2e3034}", css)
            self.assertIn("button:disabled{opacity:.35}", css)
            self.assertIn("@media screen and "
                          "(prefers-color-scheme:light) and "
                          "(prefers-contrast:less){", css)
            self.assertIn(":root{--border:#dde1e6}", css)
            self.assertIn("@media screen and "
                          "(orientation:landscape) and "
                          "(max-height:500px){", css)
            self.assertIn("dialog:modal,[popover]:popover-open"
                          "{max-height:calc(100dvh - 16px)}", css)

    def test_print_first_page_table_cells_and_svg(self):
        # 印刷では1ページ目も他ページと同じ上余白で題名が
        # 下がり、表のセル内の長い識別子が紙幅を超え、SVG
        # 図版も紙幅を超えて切れ得たため、1ページ目の上余白・
        # セル内の折り返し・図版の最大幅をそろえる（タスクDG）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@page:first{margin-top:10mm}", css)
            self.assertIn("th,td{overflow-wrap:anywhere}", css)
            self.assertIn("svg{max-width:100%;height:auto}", css)

    def test_empty_cells_heading_palt_and_svg_fit(self):
        # 表の空セルは値が無いのか表示できていないのか
        # 分からず、見出しの日本語の約物は等幅のままで
        # 間延びし、SVG図版は寸法指定が無いと本文幅を超え
        # 得たため、空セルの印・見出しの詰め字・図版の
        # 収め方へそろえる（タスクDG）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("table{empty-cells:show}", css)
            self.assertIn('td:empty::after{content:"—";'
                          'color:var(--muted)}', css)
            self.assertIn("h1,h2,h3,h4,h5,h6"
                          '{font-feature-settings:"palt"}', css)
            self.assertIn("svg{max-width:100%;height:auto;"
                          "object-fit:contain}", css)

    def test_foldable_segments_and_update_none(self):
        # 折りたたみ端末では画面がヒンジで2分割され、
        # ダイアログとポップオーバーが折り目を跨いで読み
        # にくく、画面を更新できない表示ではアニメーション
        # や遷移が意味を持たなかったため、片側の区画へ寄せて
        # 収め、動きを止める（タスクDH）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(horizontal-viewport-segments:2){",
                          css)
            self.assertIn("dialog:modal{margin-inline:16px auto}",
                          css)
            self.assertIn(
                "dialog:modal,[popover]:popover-open{max-width:calc("
                "env(viewport-segment-width 0 0,100vw) - 32px)}", css)
            self.assertIn("@media(vertical-viewport-segments:2){",
                          css)
            self.assertIn("dialog:modal{margin-block:16px auto}",
                          css)
            self.assertIn(
                "dialog:modal,[popover]:popover-open{max-height:calc("
                "env(viewport-segment-height 0 0,100dvh) - 32px)}", css)
            self.assertIn("@media(update:none){", css)
            self.assertIn("*{animation:none!important;"
                          "transition:none!important}", css)

    def test_print_gutter_pre_wrap_and_media_fit(self):
        # 印刷では両面印刷の綴じ代が左右ページで同じ余白の
        # ため綴じ側の文字が綴じ目へ寄り、コード・ログの
        # 長い行と画像・動画も紙幅を超えて切れ得たため、
        # 左右ページの綴じ代・行の折り返し・媒体の最大幅を
        # そろえる（タスクDH）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@page:left{margin-left:12mm;"
                          "margin-right:20mm}", css)
            self.assertIn("@page:right{margin-left:20mm;"
                          "margin-right:12mm}", css)
            self.assertIn("pre{white-space:pre-wrap;"
                          "overflow-wrap:anywhere}", css)
            # 画面用（タスクCN）に加え印刷用にもあること。
            self.assertEqual(
                css.count("img,video{max-width:100%;height:auto}"), 2)

    def test_download_mail_and_tel_link_marks(self):
        # ダウンロード・メール・電話のリンクは通常のリンクと
        # 見分けが付かず、押して初めて保存や別アプリ起動に
        # なることが分からなかったため、種別の印でも示す
        # （別窓の印と重なる場合は別窓を優先する）（タスクDH）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "a[download]:not([target=_blank])"
                ':not([aria-haspopup])::after{content:" ↓";'
                "font-size:.85em}", css)
            self.assertIn(
                'a[href^="mailto:"]:not([download])'
                ":not([target=_blank]):not([aria-haspopup])::after"
                '{content:" ✉";font-size:.85em}', css)
            self.assertIn(
                'a[href^="tel:"]:not([download])'
                ":not([target=_blank]):not([aria-haspopup])::after"
                '{content:" ☎";font-size:.85em}', css)


    def test_wide_gamut_and_hdr_media(self):
        # 広色域（P3）表示ではアクセント色がsRGBの範囲に
        # 閉じ込められ、HDR表示では画像・動画だけが画面
        # より明るく光ってまぶしかったため、対応表示では
        # アクセントを広色域の色へ替え（ライト配色では
        # 明るい地向けに上書き、印刷には効かせない）、
        # 媒体の明るさを画面の範囲へ収める（タスクDI）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media screen and (color-gamut:p3){", css)
            self.assertIn(
                ":root{--accent:color(display-p3 .62 .74 1)}", css)
            self.assertIn(
                "@media screen and (prefers-color-scheme:light) "
                "and (color-gamut:p3){", css)
            self.assertIn(
                ":root{--accent:color(display-p3 .07 .27 .92)}", css)
            self.assertIn("@media(dynamic-range:high){", css)
            self.assertIn(
                "img,video{dynamic-range-limit:standard}", css)

    def test_print_summary_media_and_choice_color(self):
        # 印刷では折りたたみを展開しても開閉の三角印が
        # 紙に残り、画像・動画・SVGがページ境界で割れ、
        # 選択済みチェックボックス・ラジオの色も省かれて
        # 選択状態が分からなかったため、三角印を消し、
        # 媒体を割らず、選択部品の色を保持する（タスクDI）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("summary{list-style:none}", css)
            self.assertIn(
                "details>summary::-webkit-details-marker"
                "{display:none}", css)
            self.assertIn("img,video,svg{break-inside:avoid}", css)
            self.assertIn(
                "input[type=checkbox],input[type=radio]"
                "{-webkit-print-color-adjust:exact;"
                "print-color-adjust:exact}", css)

    def test_emphasis_dots_font_adjust_and_heading_spacing(self):
        # 強調（em・i）は斜体が既定で日本語が読みにくく、
        # 代替書体では文字の大きさの見え方がずれ、見出し
        # の字間も詰まっていたため、日本語の傍点で示し、
        # 書体の大きさをそろえ、見出しの字間を少し開ける
        # （タスクDI）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "em,i{font-style:normal;text-emphasis:filled dot "
                "var(--accent);text-emphasis-position:over right}", css)
            self.assertIn("body{font-size-adjust:from-font}", css)
            self.assertIn(
                "h1,h2,h3,h4,h5,h6{letter-spacing:.01em}", css)

    def test_pointer_none_smooth_scroll_and_forced_color_meaning(self):
        # ポインタの無い環境ではフォーカスの輪郭が見分け
        # にくく、動きを減らす設定が無い環境でもページ内
        # リンクの移動が瞬時に跳び、強制カラー表示では
        # 図版・色見本・蛍光ペンの色まで置き換えられて
        # 意味が消えていたため、輪郭を太くし、移動を
        # なめらかにし、意味を持つ色は保持する（タスクDJ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(pointer:none){", css)
            self.assertIn(
                ":focus-visible{outline-width:3px;"
                "outline-offset:3px}", css)
            self.assertIn(
                "@media screen and "
                "(prefers-reduced-motion:no-preference){", css)
            self.assertIn("html{scroll-behavior:smooth}", css)
            self.assertIn(
                "canvas,input[type=color]"
                "{forced-color-adjust:none}", css)
            self.assertIn(
                "mark{forced-color-adjust:none;"
                "background:#ffff00;color:#000000}", css)

    def test_print_form_values_popover_and_embedded_media(self):
        # 印刷では入力欄・選択欄・複数行欄が画面の暗い
        # 地色のままで値が読みにくく、選択欄の矢印が紙に
        # 残り、複数行欄の隠れた行は切れ、開いた
        # ポップオーバーと音声プレーヤーが紙に残り、
        # 図版・埋め込みも紙幅を超え得たため、白地に
        # 黒文字へそろえ、矢印を消して欄を広げ、不要な
        # 部品を隠して媒体を紙幅へ収める（タスクDJ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input:not([type=checkbox]):not([type=radio])"
                ":not([type=range]):not([type=color])"
                ":not([type=file]),select,textarea"
                "{background:#ffffff!important;"
                "color:#000000!important;"
                "border:1px solid #999999}", css)
            self.assertIn(
                "select{-webkit-appearance:none;"
                "appearance:none}", css)
            self.assertIn(
                "textarea{height:auto!important;"
                "max-height:none;overflow:visible}", css)
            self.assertIn("[popover],audio{display:none!important}", css)
            self.assertIn(
                "canvas,iframe,embed,object"
                "{max-width:100%;break-inside:avoid}", css)

    def test_japanese_phrase_break_underline_and_hyphen_limits(self):
        # 日本語の本文・箇条書きは文節の切れ目を考えずに
        # 折り返され、長い単語・URLは欄を超え、リンクの
        # 下線は文字に重なり、欧文のハイフネーションも
        # 短い断片を残し得たため、文節単位の折り返しと
        # 長い単語の分割、下線の位置と文字回避、断片の
        # 下限へそろえる（タスクDJ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "p,li{word-break:auto-phrase;"
                "overflow-wrap:break-word}", css)
            self.assertIn(
                "a{text-underline-position:under;"
                "text-decoration-skip-ink:auto}", css)
            self.assertIn(
                '[lang^="en"]{hyphenate-limit-chars:6 3 2}', css)

    def test_standard_autofill_and_textarea_field_sizing(self):
        # ブラウザの自動入力はWebKit系の疑似クラスでしか
        # 地色・文字色をそろえておらず、標準の疑似クラスに
        # 対応するブラウザ（Firefox等）では明るい地色のまま
        # 浮いて見えたため、標準側でもそろえる。複数行欄は
        # 入力行数に合わせて伸びず、隠れた行をスクロールで
        # 追う必要があったため、内容に合わせて伸ばす
        # （既存の最小・最大高さとダイアログ内の上限は保つ）
        # （タスクDK）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input:autofill{-webkit-text-fill-color:", css)
            self.assertIn(
                "@media screen and (prefers-color-scheme:light){\n"
                "input:autofill{", css)
            self.assertIn("textarea{field-sizing:content}", css)
            self.assertIn("dialog textarea{max-height:60dvh}", css)

    def test_print_decoration_clone_code_break_and_wrap(self):
        # 印刷では蛍光ペン・コード・キー表示が改行・改ページで
        # 分割されると地色・枠が途中で切れ、長いコードは
        # 丸ごと次ページへ送られて大きな空白ができ、本文中の
        # 長いURLは紙幅を超え得たため、装飾を分割先でも
        # 複製し、コードは途中で改ページできるようにして、
        # 本文・箇条書きの折り返しを印刷でも効かせる
        # （タスクDK）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "mark,code,kbd{-webkit-box-decoration-break:clone;"
                "box-decoration-break:clone}", css)
            self.assertIn(".rendered pre,pre{break-inside:auto}", css)
            self.assertIn(
                "@media print{\nmark,code,kbd{", css)
            self.assertIn("p,li{overflow-wrap:break-word}", css)

    def test_hidpi_hairlines_and_heading_text_box_trim(self):
        # 高解像度表示では1pxの罫線が相対的に太くぼやけて
        # 見え、見出しは行送りの余白で上下の間隔がそろわず、
        # 欧文の合字・字間も既定任せだったため、罫線を細くし、
        # 見出しの余白を文字の実寸へ切り詰めて字間を整える
        # （タスクDK）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen and (min-resolution:2dppx){\n"
                "hr{border-top-width:.5px}\n"
                "th,td{border-bottom-width:.5px}", css)
            self.assertIn(
                "h1,h2,h3,h4,h5,h6{text-rendering:optimizeLegibility;"
                "text-box-trim:trim-both;"
                "text-box-edge:cap alphabetic}", css)

    def test_dialog_popover_open_close_transition(self):
        # ダイアログとポップオーバーは開閉が瞬時に切り替わり、
        # 開いたこと・閉じたことが目で追いにくかったため、
        # 動きを減らす設定が無い環境では薄く浮かぶ遷移で示す
        # （閉じる遷移も表示・重なりを保って行う）（タスクDL）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen and "
                "(prefers-reduced-motion:no-preference){\n"
                "dialog,[popover]{transition:opacity .18s ease,"
                "transform .18s ease,overlay .18s allow-discrete,"
                "display .18s allow-discrete}", css)
            self.assertIn(
                "dialog:not(:open),[popover]:not(:popover-open)"
                "{opacity:0;transform:translateY(8px)}", css)
            self.assertIn(
                "@starting-style{\n"
                "dialog:open,[popover]:popover-open{opacity:0;"
                "transform:translateY(8px)}", css)
            self.assertIn(
                "dialog::backdrop{transition:opacity .18s ease,"
                "overlay .18s allow-discrete,"
                "display .18s allow-discrete}", css)
            self.assertIn(
                "@starting-style{\ndialog:open::backdrop{opacity:0}",
                css)

    def test_print_placeholder_and_heading_breaks(self):
        # 印刷では未入力欄の案内文（placeholder）が入力値の
        # ように紙へ残り、定義の見出し語・表の題名・入力欄の
        # まとまりの見出しだけがページ末尾へ残って説明が
        # 次ページへ送られ得たため、案内文を消し、見出しと
        # 中身を離さない（タスクDL）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media print{\n"
                "input::placeholder,textarea::placeholder"
                "{color:transparent}", css)
            self.assertIn("dt,caption,legend{break-after:avoid}", css)
            self.assertIn("dd{break-before:avoid}", css)

    def test_nested_list_marker_types(self):
        # 入れ子のリストは階層が深くなっても行頭記号・番号の
        # 形式が同じで階層を判別しにくかったため、階層ごとに
        # 記号・番号形式を替え、番号は等幅数字でそろえる
        # （タスクDL）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("li>ul,li>menu{list-style-type:circle}", css)
            self.assertIn(
                "li>ul ul,li>menu menu{list-style-type:square}", css)
            self.assertIn("li>ol{list-style-type:lower-alpha}", css)
            self.assertIn("li>ol ol{list-style-type:lower-roman}", css)
            self.assertIn(
                "li::marker{font-variant-numeric:tabular-nums}", css)


    def test_cross_document_view_transition(self):
        # チャット・dev・remote画面の間を移動すると画面が瞬時に
        # 切り替わり、どこへ移ったか目で追いにくかったため、
        # 対応ブラウザでは薄く切り替わる遷移で示す（動きを
        # 減らす設定や更新の遅い表示では遷移しない）
        # （タスクDM）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@view-transition{navigation:auto}", css)
            self.assertIn(
                "::view-transition-old(root),"
                "::view-transition-new(root)"
                "{animation-duration:.18s}", css)
            self.assertIn(
                "@media(prefers-reduced-motion:reduce),"
                "(update:slow),(update:none){\n"
                "::view-transition-group(*),"
                "::view-transition-old(*),"
                "::view-transition-new(*)"
                "{animation:none!important}", css)

    def test_details_open_close_transition(self):
        # 折りたたみ（details）は開閉が瞬時に切り替わり、
        # 中身がどこから現れたか分かりにくかったため、動きを
        # 減らす設定が無い環境では高さの遷移で示す（印刷では
        # 従来どおり展開した状態で出す）（タスクDM）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen and "
                "(prefers-reduced-motion:no-preference){\n"
                ":root{interpolate-size:allow-keywords}", css)
            self.assertIn(
                "details::details-content{height:0;overflow:clip;"
                "transition:height .18s ease,"
                "content-visibility .18s allow-discrete}", css)
            self.assertIn(
                "details[open]::details-content{height:auto}", css)

    def test_print_drops_screen_effects(self):
        # 印刷では色反転設定の画像・動画の反転や、画面用の
        # 影・背景画像が紙へ持ち込まれて読みにくくインクも
        # 使うため、紙ではそれらを外す（タスクDM）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media print{\nimg,video{filter:none}", css)
            self.assertIn(
                "*{box-shadow:none!important;"
                "text-shadow:none!important;"
                "background-image:none!important}", css)

    def test_hidden_attribute_always_hides(self):
        # チャット画面だけ hidden 属性の全体規則が無く、表示
        # 方式を指定した部品（flex・grid等）へ hidden を
        # 付けても消えない恐れがあったため、dev・remote画面と
        # そろえて全体で隠す（タスクDN）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[hidden]{display:none!important}", css)

    def test_table_header_row_stays_visible_on_screen(self):
        # 長い表は見出し行がスクロールで消えると列の意味が
        # 分からなくなるため、画面では見出し行を上端へ固定
        # する（印刷は従来どおり各ページへ見出しを繰り返す）
        # （タスクDN）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media screen{\n"
                "thead th{position:sticky;top:0;z-index:1;"
                "background:var(--bg);"
                "box-shadow:inset 0 -2px 0 var(--border)}", css)

    def test_print_hides_buttons(self):
        # 印刷ではチャット画面だけ操作ボタンが紙へ残っていた
        # ため、dev・remote画面とそろえてボタンを出さない
        # （タスクDN）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@media print{\nbutton{display:none!important}\n}",
                css)

    def test_scrollbar_width_is_thin_in_standard_browsers(self):
        # スクロールバーはWebKit系だけ10pxの細さへそろえて
        # おり、標準の太さ指定が無いFirefox等では太い既定の
        # ままだったため、標準側でも細くする（強制カラーでは
        # システム既定へ戻す）（タスクDO）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("*{scrollbar-width:thin}", css)
            self.assertIn(
                "@media(forced-colors:active)"
                "{*{scrollbar-width:auto}}", css)

    def test_table_footer_row_stays_visible_on_screen(self):
        # 長い表は合計行（tfoot）がスクロールで消えると合計を
        # 確認しにくいため、画面では下端へ固定する（印刷は
        # 従来どおり各ページへ繰り返す）（タスクDO）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "tfoot td,tfoot th{position:sticky;bottom:0;"
                "z-index:1;background:var(--bg);"
                "box-shadow:inset 0 2px 0 var(--border)}", css)

    def test_firefox_button_inner_border_is_removed(self):
        # Firefoxはボタン内側へ既定の枠・余白を足し、他
        # ブラウザよりボタンが大きくフォーカス表示も二重に
        # 見えたため、内側の枠・余白を外す（タスクDO）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "button::-moz-focus-inner{border:0;padding:0}", css)

    def test_firefox_focus_ring_and_invalid_shadow_match(self):
        # Firefoxはキーボードフォーカス時に既定の点線枠を
        # 別に出し、:focus-visible の輪郭と二重に見え得た
        # ため、同じ輪郭へそろえる（強制カラーではシステム
        # 色へ戻す）。不正な入力欄もFirefoxだけ赤い影を足し、
        # 枠の色で示す他ブラウザと見え方が違ったため、影を
        # 外してそろえる（タスクDP）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                ":-moz-focusring{outline:2px solid var(--accent);"
                "outline-offset:2px}", css)
            self.assertIn(
                "@media(forced-colors:active)"
                "{:-moz-focusring{outline-color:Highlight}}", css)
            self.assertIn(
                "input:-moz-ui-invalid,select:-moz-ui-invalid,"
                "textarea:-moz-ui-invalid{box-shadow:none}", css)

    def test_touch_defaults_cover_links_fields_and_labels(self):
        # タップ時の既定ハイライトとダブルタップ拡大の待ちは
        # ボタン等だけ止めており、リンク・入力欄・ラベルでは
        # 残っていたため、そちらも止める（範囲スライダーは
        # つまみのドラッグを妨げないよう除く）。ボタン等の
        # 長押しでiOSの既定メニューが出て操作を邪魔しない
        # ようにする（タスクDP）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "a,input:not([type=range]),textarea,label,"
                "[role=button]{touch-action:manipulation;"
                "-webkit-tap-highlight-color:transparent}", css)
            self.assertIn(
                "button,summary,label,[role=button]"
                "{-webkit-touch-callout:none}", css)

    def test_dialog_and_code_scroll_does_not_chain(self):
        # ダイアログ・ポップオーバー・複数行欄・コード表示は
        # 端までスクロールすると勢いが背後の画面へ伝わり、
        # 背景が動いて現在位置を見失い得たため、内側で
        # 止める（タスクDP）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "dialog,[popover]:popover-open,textarea,pre"
                "{overscroll-behavior:contain}", css)

    def test_webkit_inner_parts_match_other_fields(self):
        # WebKit系では検索欄の内側装飾が余白を足して他の
        # 入力欄とずれ、ファイル選択ボタンも旧来の疑似要素
        # しか効かないブラウザでは既定の書体・カーソルの
        # ままだった。日時欄の値はiOS等で中央寄せになり
        # 字の開始位置がそろわなかったため、内部部品も
        # そろえる（タスクDQ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input[type=search]::-webkit-search-decoration"
                "{-webkit-appearance:none}", css)
            self.assertIn(
                "input[type=file]::-webkit-file-upload-button"
                "{font:inherit;color:inherit;cursor:pointer}", css)
            self.assertIn(
                "input::-webkit-date-and-time-value"
                "{text-align:left}", css)

    def test_aria_required_and_readonly_match_attributes(self):
        # 必須・読み取り専用は属性で示した欄だけ左辺の線・
        # 破線の枠が付き、aria-required・aria-readonlyで
        # 読み上げへだけ伝わる欄は見た目が通常のまま
        # だったため、同じ示し方へそろえる（タスクDQ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "input[aria-required=true],"
                "select[aria-required=true],"
                "textarea[aria-required=true]"
                "{border-inline-start:3px solid var(--accent)}", css)
            self.assertIn(
                "input[aria-readonly=true],"
                "textarea[aria-readonly=true]"
                "{color:var(--muted);border-style:dashed}", css)

    def test_print_shows_blockquote_source(self):
        # 印刷ではリンク先・略語の説明は紙へ併記されるのに、
        # 引用ブロックの引用元URLだけ紙に残らず出典を
        # たどれなかったため、引用の後に併記する
        # （タスクDQ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                'blockquote[cite]::after{content:" (" attr(cite) ")";'
                "overflow-wrap:anywhere}", css)


    def test_forced_colors_use_system_colors(self):
        # 強制カラー表示では地色・影がシステム色へ
        # 置き換えられ、選択範囲・リンク・訪問済み・
        # 無効な部品・案内文や、影で示していた選択中・
        # 現在位置の区別が消え得たため、システム色と
        # 輪郭でも示す（タスクDR）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "::selection{background:Highlight;"
                "color:HighlightText}", css)
            self.assertIn("a{color:LinkText}", css)
            self.assertIn("a:visited{color:VisitedText}", css)
            self.assertIn(
                "button:disabled,input:disabled,"
                "select:disabled,textarea:disabled"
                "{color:GrayText;border-color:GrayText}", css)
            self.assertIn("::placeholder{color:GrayText}", css)
            self.assertIn(
                "[aria-selected=true],"
                "[aria-current]:not([aria-current=false])"
                "{outline:2px solid Highlight;"
                "outline-offset:-2px}", css)

    def test_print_page_size_and_relative_sources(self):
        # 印刷では用紙の大きさが既定任せで余白・
        # ページ番号の位置が用紙ごとにずれ、相対
        # リンク先と行内引用の引用元も紙に残らなかった
        # ため、A4へそろえて併記する（タスクDR）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@page{size:A4}", css)
            self.assertIn(
                'a[href]:not([href^="http"])'
                ':not([href^="mailto:"])'
                ':not([href^="tel:"])'
                ':not([href^="#"])'
                ':not([href^="javascript:"])::after'
                '{content:" (" attr(href) ")";'
                "overflow-wrap:anywhere}", css)
            self.assertIn(
                'q[cite]::after{content:" (" attr(cite) ")";'
                "overflow-wrap:anywhere}", css)

    def test_media_playback_state_is_visible(self):
        # 動画・音声は再生中・一時停止・消音・
        # 読み込み中が見た目で区別できず、鳴っている
        # のか止まっているのか分からなかったため、
        # 輪郭・濃さ・カーソルでも示す（タスクDR）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "video:playing{outline:2px solid var(--accent);"
                "outline-offset:2px}", css)
            self.assertIn(
                "video:paused{outline:2px dashed var(--muted);"
                "outline-offset:2px}", css)
            self.assertIn(
                "audio:muted,video:muted{opacity:.75}", css)
            self.assertIn(
                "video:seeking,video:buffering"
                "{cursor:progress}", css)


    def test_hidden_until_found_stays_revealable(self):
        # hidden=until-found はページ内検索で見つかれば
        # 開ける隠し方だが、全体規則がそれも消して
        # 検索で開けなくなっていたため、表示方式を
        # ブラウザ既定へ戻して中身だけ隠し、印刷では
        # 折りたたみと同様に中身を出す（タスクDS）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "[hidden=until-found]{display:revert!important;"
                "content-visibility:hidden}", css)
            self.assertIn(
                "[hidden=until-found]{display:revert!important;"
                "content-visibility:visible}", css)

    def test_non_link_anchor_and_in_range_input(self):
        # hrefの無いa要素はリンクではないのにリンク色・
        # 下線・ポインタのままで押せるように見え、範囲
        # 指定のある入力欄も範囲外だけ破線で示され
        # 範囲内かどうかが分からなかったため、本文色・
        # 下線なし・通常カーソルと枠色でも示す
        # （タスクDS）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "a:not([href]){color:inherit;"
                "text-decoration:none;cursor:default}", css)
            self.assertIn(
                "input:in-range:not([type=range])"
                "{border-color:var(--accent)}", css)

    def test_print_blank_page_has_no_page_number(self):
        # 印刷では両面印刷の空白ページにもページ番号
        # だけが残り紙の順序が分かりにくかったため、
        # 空白ページでは番号を出さない（タスクDS）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(
                "@page:blank{@bottom-center{content:none}}", css)


if __name__ == '__main__':
    unittest.main()
