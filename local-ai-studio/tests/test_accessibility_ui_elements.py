"""画面アクセシビリティの回帰テスト: 入力部品・表・文章の要素と、その状態の見た目。"""
import pathlib
import unittest
from tests.static_text import read_static

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AccessibilityUiElementsTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = read_static("index.css")

    def test_choice_controls_use_accent_color_and_pointer(self):
        # チェックボックス等の選択系部品は dev画面の広い画面や
        # remote画面の進捗バーで既定色のままだったため、ラジオ・
        # 範囲・進捗も含めアクセント色へそろえ、押せる範囲では
        # カーソルでも示す（タスクCQ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=checkbox],input[type=radio],"
                          "input[type=range],progress"
                          "{accent-color:var(--accent)}", css)
            self.assertIn("input[type=checkbox]:not(:disabled),"
                          "input[type=radio]:not(:disabled),"
                          "label:has(>input[type=checkbox]"
                          ":not(:disabled)),"
                          "label:has(>input[type=radio]"
                          ":not(:disabled)){cursor:pointer}", css)

    def test_figures_and_embeds_stay_within_text_width(self):
        # 図はブラウザ既定の左右余白で本文幅を超え、埋め込み・
        # 音声・描画領域も寸法指定が無いとはみ出し、画像等は
        # ベースライン分だけ下に隙間が空くため、余白と最大幅・
        # 枠・縦位置をそろえる（タスクCQ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("figure{margin:1em 0}", css)
            self.assertIn("figcaption{color:var(--muted);"
                          "font-size:.92em;margin-top:.4em}", css)
            self.assertIn("img,video,canvas,svg,iframe,audio"
                          "{vertical-align:middle}", css)
            self.assertIn("canvas,iframe,audio{max-width:100%}", css)
            self.assertIn("iframe{border:0}", css)

    def test_disabled_controls_show_not_allowed_cursor(self):
        # 無効な操作部品は薄さだけで示していたため、押せない
        # ことをカーソルでも示し、無効な入力欄を含むラベルも
        # 補助文字色へ落とす（タスクCR）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("button:disabled,input:disabled,"
                          "select:disabled,textarea:disabled"
                          "{cursor:not-allowed}", css)
            self.assertIn("label:has(>input:disabled)"
                          "{color:var(--muted);cursor:not-allowed}",
                          css)

    def test_list_and_disclosure_markers_are_toned(self):
        # リストの行頭記号と折りたたみの三角は本文と同じ濃さで
        # 目立っていたため、記号は補助文字色、開閉の三角は
        # アクセント色へそろえる（タスクCR）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("li::marker{color:var(--muted)}", css)
            self.assertIn("summary::marker{color:var(--accent)}", css)

    def test_inline_semantics_match_screen_theme(self):
        # キー表示・強調・上付き下付きはブラウザ既定のままだと
        # 地色が浮いたり行の高さが崩れたりするため、画面の
        # 配色と行間へそろえる（タスクCR）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("kbd{font-family:Consolas,monospace;"
                          "font-size:.92em;"
                          "background:rgba(127,127,127,.2);"
                          "border:1px solid var(--border);"
                          "border-bottom-width:2px;"
                          "border-radius:5px;padding:.05em .35em}",
                          css)
            self.assertIn("mark{background:rgba(245,197,66,.35);"
                          "color:inherit;padding:0 .15em;"
                          "border-radius:3px}", css)
            self.assertIn("sub,sup{font-size:.75em;line-height:0;"
                          "position:relative;"
                          "vertical-align:baseline}", css)
            self.assertIn("sup{top:-.5em}", css)
            self.assertIn("sub{bottom:-.25em}", css)

    def test_list_indent_fits_text_width(self):
        # リストはブラウザ既定の字下げ（40px）が広く、狭い画面や
        # 入れ子では本文幅を圧迫していたため、字下げと入れ子の
        # 上下余白をそろえる（タスクCS）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("ul,ol{padding-inline-start:1.5em}", css)
            self.assertIn("li>ul,li>ol{margin:.25em 0}", css)

    def test_quote_abbreviation_and_italic_match_japanese(self):
        # 引用は既定の欧文引用符のままで、略語は説明があることが
        # 分からず、住所・出典・定義は斜体で日本語が読みにく
        # かったため、日本語の引用符・点線の下線・斜体なしへ
        # そろえる（タスクCS）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn('q{quotes:"「" "」" "『" "』"}', css)
            self.assertIn("abbr[title]{text-decoration:underline dotted;"
                          "text-underline-offset:.18em;cursor:help}",
                          css)
            self.assertIn("address,cite,dfn{font-style:normal}", css)

    def test_readonly_fields_and_fieldset_are_distinct(self):
        # 読み取り専用の入力欄は remote画面以外では編集できる欄と
        # 見分けが付かず、fieldsetは既定の最小幅で格子・横並びの
        # 中で中身を押し広げ得たため、破線の枠と補助文字色、
        # 最小幅の解除でそろえる（タスクCS）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[readonly],textarea[readonly]"
                          "{color:var(--muted);border-style:dashed}",
                          css)
            self.assertIn("fieldset{min-width:0}", css)

    def test_definition_list_indent_fits_text_width(self):
        # 定義リストは説明文（dd）の既定の字下げ（40px）が広く、
        # 見出し語（dt）も本文と同じ濃さで区切りが分かりにく
        # かったため、字下げと太さ・上下余白をそろえる
        # （タスクCT）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("dl{margin:.6em 0}", css)
            self.assertIn("dt{font-weight:600}", css)
            self.assertIn("dd{margin-inline-start:1.5em}", css)

    def test_deleted_and_inserted_text_are_distinct(self):
        # 削除・取消は打ち消し線だけで本文と同じ濃さのままで、
        # 挿入・下線は下線が文字へ重なっていたため、補助文字色と
        # 下線の位置・薄い地色でそろえる（タスクCT）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("del,s{color:var(--muted)}", css)
            self.assertIn("ins{text-decoration:underline;"
                          "text-underline-offset:.18em;"
                          "background:rgba(127,127,127,.18)}", css)
            self.assertIn("u{text-underline-offset:.18em;"
                          "text-decoration-thickness:.08em}", css)

    def test_number_and_search_fields_are_readable(self):
        # 数値入力欄は数字の幅がそろわず桁が読み取りにくく、
        # 検索欄の消去ボタンは押せることがカーソルで分から
        # なかったため、等幅数字とカーソルでそろえる
        # （タスクCT）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=number]"
                          "{font-variant-numeric:tabular-nums}", css)
            self.assertIn("input[type=search]"
                          "::-webkit-search-cancel-button"
                          "{cursor:pointer}", css)

    def test_table_caption_and_head_foot_rows_are_distinct(self):
        # 表の題名は既定で中央寄せになり、見出し行・合計行も
        # 通常行と区別が付かなかったため、左寄せと補助文字色、
        # 太い区切り線でそろえる（タスクCU）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("caption{text-align:left;color:var(--muted);"
                          "font-size:.92em;padding:.4em 0}", css)
            self.assertIn("thead th{border-bottom:2px solid "
                          "var(--border)}", css)
            self.assertIn("tfoot td,tfoot th{border-top:2px solid "
                          "var(--border);font-weight:600}", css)

    def test_blockquote_rule_and_small_match_theme(self):
        # 引用ブロック・区切り線・補足文字はチャット回答内以外
        # ではブラウザ既定の余白・色のままだったため、画面の
        # 配色と余白へそろえる（タスクCU）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("blockquote{margin:.6em 0;padding-left:12px;"
                          "border-left:3px solid var(--border);"
                          "color:var(--muted)}", css)
            self.assertIn("hr{border:0;border-top:1px solid "
                          "var(--border);margin:1em 0}", css)
            self.assertIn("small{font-size:.92em}", css)

    def test_file_color_and_meter_controls_match_theme(self):
        # ファイル選択のボタン・色選択・メーターは既定の見た目で
        # 画面のボタンやアクセント色と合わなかったため、枠・
        # 地色・カーソルをそろえる（タスクCU）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=file]::file-selector-button"
                          "{font:inherit;color:inherit;"
                          "background:rgba(127,127,127,.18);"
                          "border:1px solid var(--border);"
                          "border-radius:6px;padding:.35em .8em;"
                          "margin-right:.6em;cursor:pointer}", css)
            self.assertIn("input[type=color]{cursor:pointer;padding:2px}",
                          css)
            self.assertIn("meter{accent-color:var(--accent);"
                          "max-width:100%;vertical-align:middle}", css)

    def test_legend_and_option_groups_match_theme(self):
        # 入力欄のまとまりの見出し（legend）はremote画面以外では
        # 本文と同じ濃さ・余白なしで、選択肢のまとまりと選べない
        # 選択肢も既定のままだったため、太さ・余白・斜体なし・
        # 補助文字色でそろえる（タスクCV）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("legend{padding:0 .4em;font-weight:600}", css)
            self.assertIn("optgroup{font-style:normal}", css)
            self.assertIn("option:disabled{color:var(--muted)}", css)

    def test_date_and_time_fields_are_readable(self):
        # 日付・時刻の入力欄は数字の幅がそろわず、カレンダーを
        # 開くボタンも押せることがカーソルで分からなかったため、
        # 等幅数字とカーソルでそろえる（タスクCV）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=date],input[type=time],"
                          "input[type=datetime-local],"
                          "input[type=month],input[type=week]"
                          "{font-variant-numeric:tabular-nums}", css)
            self.assertIn("input[type=date]"
                          "::-webkit-calendar-picker-indicator,",
                          css)
            self.assertIn("input[type=week]"
                          "::-webkit-calendar-picker-indicator"
                          "{cursor:pointer}", css)

    def test_ruby_sample_var_and_time_match_theme(self):
        # ルビ・出力例・変数・日時・計算結果はブラウザ既定の
        # 大きさ・斜体・数字幅のままで日本語や桁が読みにくかった
        # ため、大きさ・色・等幅書体・等幅数字へそろえる
        # （タスクCV）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("rt{font-size:.55em;color:var(--muted)}", css)
            self.assertIn("samp{font-family:Consolas,monospace}", css)
            self.assertIn("var{font-style:normal;"
                          "font-family:Consolas,monospace}", css)
            self.assertIn("time,output"
                          "{font-variant-numeric:tabular-nums}", css)

    def test_busy_and_aria_disabled_states_are_visible(self):
        # 処理中・操作不可の状態はaria-busy・aria-disabledで
        # 読み上げへ伝わっても見た目が通常のままで、待つべきか
        # 押せないのか分からなかったため、カーソルと薄さでも
        # 示す（タスクCW）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-busy=true]{cursor:progress}", css)
            self.assertIn("[aria-disabled=true]"
                          "{cursor:not-allowed;opacity:.55}", css)

    def test_in_page_targets_are_visible(self):
        # ページ内リンクの移動先は画面上端へ張り付いて見出しが
        # 欠けたり、どこへ移動したか分からなかったため、移動先の
        # 上余白と枠線で示す（タスクCW）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[id]{scroll-margin-top:16px}", css)
            self.assertIn("section:target,article:target,"
                          "h1:target,h2:target,h3:target,"
                          "h4:target,h5:target,h6:target"
                          "{outline:2px solid var(--accent);"
                          "outline-offset:4px}", css)

    def test_menu_hgroup_search_picture_and_rp_match_theme(self):
        # メニュー・見出し群・検索領域・画像のまとまり・ルビの
        # 代替括弧はブラウザ既定の字下げ・余白・表示のままで、
        # リストや本文とそろっていなかったため、字下げ・余白・
        # 補助文字色へそろえる（タスクCW）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("menu{padding-inline-start:1.5em}", css)
            self.assertIn("li>menu{margin:.25em 0}", css)
            self.assertIn("hgroup{margin:.6em 0}", css)
            self.assertIn("hgroup>p{color:var(--muted);"
                          "margin:.25em 0}", css)
            self.assertIn("search{display:block}", css)
            self.assertIn("picture{display:block;max-width:100%}", css)
            self.assertIn("rp{color:var(--muted)}", css)

    def test_pressed_expanded_and_checked_states_are_visible(self):
        # 押下中・展開中・選択中の状態はaria-pressed・
        # aria-expanded・aria-checkedで読み上げへ伝わっても
        # 見た目が通常のままで、どのボタンが効いているか・
        # 開いているか分からなかったため、枠線と太さ・色でも
        # 示す（タスクCX）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-pressed=true]"
                          "{outline:2px solid var(--accent);"
                          "outline-offset:-2px;font-weight:600}", css)
            self.assertIn("[aria-expanded=true]"
                          "{border-color:var(--accent);"
                          "font-weight:600}", css)
            self.assertIn("[aria-checked=true]"
                          "{color:var(--accent);font-weight:600}", css)

    def test_required_out_of_range_and_indeterminate_are_visible(self):
        # 必須の入力欄はラベルの文言だけが手がかりで、範囲外の
        # 値や一部だけ選択されたチェックボックスも見た目で
        # 区別できなかったため、左辺の線・破線の枠・
        # アクセント色で示す（タスクCX）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input:required,select:required,"
                          "textarea:required"
                          "{border-inline-start:3px solid "
                          "var(--accent)}", css)
            self.assertIn("input:out-of-range"
                          "{outline:2px dashed var(--accent);"
                          "outline-offset:1px}", css)
            self.assertIn("input[type=checkbox]:indeterminate"
                          "{accent-color:var(--accent)}", css)

    def test_spelling_grammar_visited_data_and_bdi_match_theme(self):
        # 綴り・文法の誤りの下線、訪問済みリンク、機械可読な
        # 値や双方向テキストはブラウザ既定の色・数字幅のまま
        # だったため、画面の配色と等幅数字へそろえる
        # （タスクCX）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("::spelling-error"
                          "{text-decoration:underline wavy "
                          "var(--accent) 1px;"
                          "text-underline-offset:3px}", css)
            self.assertIn("::grammar-error"
                          "{text-decoration:underline dotted "
                          "var(--muted) 1px;"
                          "text-underline-offset:3px}", css)
            self.assertIn("a:visited{color:var(--muted)}", css)
            self.assertIn("data{font-variant-numeric:tabular-nums}",
                          css)
            self.assertIn("bdi{unicode-bidi:isolate}", css)

    def test_current_sort_and_checked_option_are_visible(self):
        # 現在位置・並び順・選択済みの選択肢はaria-current・
        # aria-sortや選択状態で読み上げへ伝わっても、remote画面の
        # ナビ以外では見た目が通常のままで、どこにいるか・
        # どの列で並んでいるか分からなかったため、太さと下線・
        # アクセント色でも示す（タスクCY）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-current]"
                          ":not([aria-current=false])"
                          "{font-weight:600;"
                          "text-decoration:underline;"
                          "text-underline-offset:.18em}", css)
            self.assertIn("[aria-sort=ascending],"
                          "[aria-sort=descending]"
                          "{color:var(--accent);"
                          "font-weight:600}", css)
            self.assertIn("option:checked"
                          "{color:var(--accent);"
                          "font-weight:600}", css)

    def test_open_details_and_modal_dialog_are_visible(self):
        # 開いている折りたたみとモーダル表示のダイアログは、
        # 閉じた状態や通常配置と見分けが付かず、背の低い画面では
        # ダイアログが画面からはみ出して操作部品へ届かなかった
        # ため、見出しの色・太さと最大高さ・スクロール・
        # 背景の暗さで示す（タスクCY）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("details[open]>summary"
                          "{color:var(--accent);"
                          "font-weight:600}", css)
            self.assertIn("dialog:modal"
                          "{max-height:calc(100dvh - 32px);"
                          "overflow:auto}", css)
            self.assertIn("dialog::backdrop"
                          "{background:rgba(0,0,0,.55)}", css)

    def test_spin_range_and_target_text_match_theme(self):
        # 数値入力欄の増減ボタンと範囲スライダーは押せることが
        # カーソルで分からず、テキスト断片リンクの移動先の
        # 強調もブラウザ既定色のままで画面の配色と合わなかった
        # ため、カーソルと強調色へそろえる（タスクCY）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=number]"
                          "::-webkit-inner-spin-button,"
                          "input[type=number]"
                          "::-webkit-outer-spin-button"
                          "{cursor:pointer}", css)
            self.assertIn("input[type=range]:not(:disabled)"
                          "{cursor:pointer}", css)
            self.assertIn("::target-text"
                          "{background:rgba(245,197,66,.35);"
                          "color:inherit}", css)


    def test_selected_invalid_and_user_valid_are_visible(self):
        # 選択中のタブ等・不正な入力・入力が妥当になった欄は
        # aria-selected・aria-invalidや検証状態で読み上げへ
        # 伝わっても、dev画面のタブの地色や一部の入力欄以外では
        # 見た目が通常のままで分からなかったため、太さと下辺の
        # 線・輪郭・枠の色でも示す（タスクCZ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-selected=true]"
                          "{font-weight:600;"
                          "box-shadow:inset 0 -3px var(--accent)}", css)
            self.assertIn("[aria-invalid=true]"
                          "{outline:2px solid #e5484d;"
                          "outline-offset:1px}", css)
            self.assertIn("input:user-valid,select:user-valid,"
                          "textarea:user-valid"
                          "{border-color:var(--accent)}", css)

    def test_default_active_and_empty_input_are_visible(self):
        # 既定の送信ボタンと初期選択の選択肢、押している最中の
        # リンク、まだ未入力の欄は、Enterで送られるボタンや
        # 押下・未入力の状態が見た目で区別できなかったため、
        # 太さと枠の色・下線の太さ・破線の枠で示す（タスクCZ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("button:default"
                          "{font-weight:600;"
                          "border-color:var(--accent)}", css)
            self.assertIn("option:default{font-weight:600}", css)
            self.assertIn("a:active{color:var(--accent);"
                          "text-decoration-thickness:.14em}", css)
            self.assertIn("input:placeholder-shown,"
                          "textarea:placeholder-shown"
                          "{border-style:dashed}", css)

    def test_fullscreen_popover_and_cue_match_theme(self):
        # 全画面表示・開いているポップオーバー・動画の字幕は
        # ブラウザ既定の背景や高さのままで、画面の配色と合わず
        # 背の低い画面では操作部品へ届かなかったり字幕が
        # 読みにくかったりしたため、背景色・最大高さと
        # スクロール・字幕の地色へそろえる（タスクCZ）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn(":fullscreen{background:var(--bg);"
                          "color:inherit}", css)
            self.assertIn("[popover]:popover-open"
                          "{max-height:calc(100dvh - 32px);"
                          "overflow:auto}", css)
            self.assertIn("::cue{background:rgba(0,0,0,.75);"
                          "color:#ffffff}", css)

    def test_fieldset_and_checked_label_states_are_visible(self):
        # 入力欄のまとまりは、中の欄へフォーカスが入っても枠が
        # 通常のままで今どのまとまりを編集しているか分からず、
        # 選んだ選択肢のラベルも同じ濃さで、不正な入力を含む
        # まとまりも欄単位でしか分からなかったため、枠の色と
        # ラベルの太さでも示す（タスクDA）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("fieldset:focus-within"
                          "{border-color:var(--accent)}", css)
            self.assertIn("label:has(>input:checked)"
                          "{font-weight:600}", css)
            self.assertIn("fieldset:has([aria-invalid=true],"
                          ":user-invalid){border-color:#e5484d}", css)

    def test_popup_drag_and_editable_hints_are_visible(self):
        # ポップアップを開く操作・ドラッグできる要素・直接編集
        # できる領域は、読み上げや属性では伝わっても見た目に
        # 手がかりが無く、開けること・つかめること・書き換え
        # られることが分からなかったため、三角印とカーソル・
        # 入力カーソルの色でも示す（タスクDA）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[aria-haspopup]"
                          ":not([aria-haspopup=false])::after"
                          "{content:\" \u25be\"}", css)
            self.assertIn("[draggable=true]{cursor:grab}", css)
            self.assertIn("[draggable=true]:active"
                          "{cursor:grabbing}", css)
            self.assertIn("[contenteditable]"
                          ":not([contenteditable=false])"
                          "{cursor:text;"
                          "caret-color:var(--accent)}", css)

    def test_progress_and_range_thumb_match_theme(self):
        # 進捗バーはアクセント色を指定してもブラウザ内部の部品
        # （WebKit・Firefoxの疑似要素）には届かず既定色のままで、
        # 範囲スライダーのつまみもつかめることがカーソルで
        # 分からなかったため、内部部品の地色・進み具合の色と
        # つまみのカーソルへそろえる（タスクDA）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("progress::-webkit-progress-bar"
                          "{background:rgba(127,127,127,.25)}", css)
            self.assertIn("progress::-webkit-progress-value"
                          "{background:var(--accent)}", css)
            self.assertIn("progress::-moz-progress-bar"
                          "{background:var(--accent)}", css)
            self.assertIn("input[type=range]"
                          "::-webkit-slider-thumb{cursor:grab}", css)
            self.assertIn("input[type=range]"
                          "::-moz-range-thumb{cursor:grab}", css)
            self.assertIn("input[type=range]:active"
                          "::-webkit-slider-thumb"
                          "{cursor:grabbing}", css)
            self.assertIn("input[type=range]:active"
                          "::-moz-range-thumb{cursor:grabbing}", css)

    def test_meter_color_and_range_track_match_theme(self):
        # 量の目盛り（meter）・色の見本・範囲スライダーの溝は、
        # アクセント色を指定してもブラウザ内部の部品（WebKit・
        # Firefoxの疑似要素）には届かず既定色・既定の枠のままで、
        # 画面の配色と合わなかったため、内部部品の地色・値の色と
        # 見本の枠・溝の色へそろえる（タスクDB）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("meter::-webkit-meter-bar"
                          "{background:rgba(127,127,127,.25)}", css)
            self.assertIn("meter::-webkit-meter-optimum-value"
                          "{background:var(--accent)}", css)
            self.assertIn("meter::-moz-meter-bar"
                          "{background:var(--accent)}", css)
            self.assertIn("input[type=color]"
                          "::-webkit-color-swatch-wrapper{padding:0}",
                          css)
            self.assertIn("input[type=color]"
                          "::-webkit-color-swatch"
                          "{border:1px solid var(--border);"
                          "border-radius:4px}", css)
            self.assertIn("input[type=color]"
                          "::-moz-color-swatch"
                          "{border:1px solid var(--border);"
                          "border-radius:4px}", css)
            self.assertIn("input[type=range]"
                          "::-webkit-slider-runnable-track"
                          "{background:rgba(127,127,127,.35);"
                          "border-radius:999px}", css)
            self.assertIn("input[type=range]"
                          "::-moz-range-track"
                          "{background:rgba(127,127,127,.35);"
                          "border-radius:999px}", css)
            self.assertIn("input[type=range]"
                          "::-moz-range-progress"
                          "{background:var(--accent);"
                          "border-radius:999px}", css)

    def test_open_controls_and_picture_in_picture_are_visible(self):
        # 開いている選択欄・ダイアログと、別窓へ浮かせた動画は
        # 閉じた状態や通常配置と見分けが付かず、今開いている
        # ものがどれか分からなかったため、枠の色と輪郭でも
        # 示す（タスクDB）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("select:open{border-color:var(--accent)}",
                          css)
            self.assertIn("dialog:open{border-color:var(--accent)}",
                          css)
            self.assertIn(":picture-in-picture"
                          "{outline:2px solid var(--accent);"
                          "outline-offset:2px}", css)

    def test_webkit_scrollbar_matches_theme(self):
        # スクロールバーはFirefox向けの色指定しか無く、WebKit系
        # では既定の太さ・色のままで画面の配色と合わなかった
        # ため、つまみの色と太さ・重ねたときの濃さへそろえる
        # （タスクDB）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("::-webkit-scrollbar"
                          "{width:10px;height:10px}", css)
            self.assertIn("::-webkit-scrollbar-track"
                          "{background:transparent}", css)
            self.assertIn("::-webkit-scrollbar-thumb"
                          "{background:var(--muted);"
                          "border-radius:999px}", css)
            self.assertIn("::-webkit-scrollbar-thumb:hover"
                          "{background:var(--accent)}", css)
            self.assertIn("::-webkit-scrollbar-corner"
                          "{background:transparent}", css)

    def test_meter_warning_and_indeterminate_progress_match_theme(self):
        # 量の目盛り（meter）の注意・危険の域と、値が決まって
        # いない進捗バーは、最適な域・値のある進捗だけ色を
        # そろえてもブラウザ内部の部品には届かず既定色のままで、
        # 注意すべき状態かどうか見分けが付かなかったため、
        # 警告色・危険色と補助文字色へそろえる（タスクDC）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("meter::-webkit-meter-suboptimum-value"
                          "{background:var(--warn,#e5c17a)}", css)
            self.assertIn("meter::-webkit-meter-even-less-good-value"
                          "{background:var(--bad,#ff9b9b)}", css)
            self.assertIn("progress:indeterminate::-moz-progress-bar"
                          "{background:var(--muted)}", css)
            self.assertIn("progress:not([value])"
                          "::-webkit-progress-value"
                          "{background:var(--muted)}", css)

    def test_inert_undefined_and_external_link_are_visible(self):
        # 操作できない領域（inert）・無効な入力欄のまとまりと
        # 選択肢のまとまり、まだ定義されていない要素、別窓で
        # 開くリンクは、読み上げや属性では伝わっても見た目に
        # 手がかりが無く、押せないこと・未完成であること・
        # 別窓で開くことが分からなかったため、薄さ・補助文字色・
        # 非表示・矢印印でも示す（タスクDC）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("[inert]{opacity:.6}", css)
            self.assertIn("fieldset:disabled{opacity:.6}", css)
            self.assertIn("optgroup:disabled{color:var(--muted)}", css)
            self.assertIn(":not(:defined){visibility:hidden}", css)
            self.assertIn('a[target=_blank]::after{content:" ↗";'
                          'font-size:.85em}', css)

    def test_resizer_clear_reveal_and_file_button_states(self):
        # 複数行入力欄の大きさ変更つまみ、入力欄の消去・
        # パスワード表示ボタン、ファイル選択ボタンの重ねた・
        # 押した状態はブラウザ既定の見た目・カーソルのままで、
        # つかめること・押せることが分からなかったため、地色と
        # カーソル・枠の色へそろえる（タスクDC）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("textarea::-webkit-resizer"
                          "{background:transparent}", css)
            self.assertIn("input::-ms-clear{cursor:pointer}", css)
            self.assertIn("input[type=password]::-ms-reveal"
                          "{cursor:pointer}", css)
            self.assertIn("input[type=file]::file-selector-button:hover"
                          "{border-color:var(--accent)}", css)
            self.assertIn("input[type=file]::file-selector-button:active"
                          "{border-color:var(--accent);font-weight:600}",
                          css)

    def test_os_display_and_pointer_settings_are_respected(self):
        # 透明度を減らす・色を反転するOS設定、ホバーできない・
        # 指で触る入力方式への配慮が無く、半透明の背景や字幕が
        # 読みにくかったり、写真・動画だけ反転して見えたり、
        # タップ後にホバーの色が残ったり、画面が広いタブレット
        # 等ではタップ領域が小さいままだったりしたため、背景の
        # 濃さ・媒体の再反転・ホバー色の解除・タップ領域で示す
        # （タスクDD）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(prefers-reduced-transparency:reduce){",
                          css)
            self.assertIn("dialog::backdrop"
                          "{background:rgba(0,0,0,.85)}", css)
            self.assertIn("::cue{background:#000000}", css)
            self.assertIn("@media(inverted-colors:inverted){", css)
            self.assertIn("img,video{filter:invert(1)}", css)
            self.assertIn("@media(hover:none){", css)
            self.assertIn("tbody tr:hover{background:transparent}", css)
            self.assertIn("::-webkit-scrollbar-thumb:hover"
                          "{background:var(--muted)}", css)
            self.assertIn("@media(pointer:coarse){", css)
            self.assertIn("button,select,summary{min-height:44px}", css)
            self.assertIn("input[type=checkbox],input[type=radio]"
                          "{min-width:24px;min-height:24px}", css)

    def test_print_page_breaks_keep_context(self):
        # 印刷では段落の孤立行や見出しだけがページ末尾に残り、
        # 表の行・図・引用がページ境界で割れ、長い表では見出し
        # 行が次ページに出なかったため、改ページ位置と見出し行・
        # 合計行の繰り返しをそろえる（タスクDD）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("p,li,blockquote{orphans:3;widows:3}", css)
            self.assertIn("h1,h2,h3,h4,h5,h6{break-after:avoid}", css)
            self.assertIn("tr,figure,blockquote{break-inside:avoid}",
                          css)
            self.assertIn("thead{display:table-header-group}", css)
            self.assertIn("tfoot{display:table-footer-group}", css)

    def test_input_inner_parts_match_theme(self):
        # 検索欄の候補ボタン、日時欄の消去ボタンと年月日等の
        # 区画、連絡先・資格情報の自動入力ボタン、Caps Lockの
        # 印はブラウザ既定の見た目・カーソルのままで、押せる
        # こと・今どの区画を編集しているか・大文字入力中かが
        # 分からなかったため、カーソルと区画の強調色・警告色へ
        # そろえる（タスクDD）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("input[type=search]"
                          "::-webkit-search-results-button"
                          "{cursor:pointer}", css)
            self.assertIn("input::-webkit-clear-button{cursor:pointer}",
                          css)
            self.assertIn("input::-webkit-datetime-edit-year-field:focus",
                          css)
            self.assertIn("input::-webkit-datetime-edit-ampm-field:focus"
                          "{background:var(--accent);color:var(--bg)}",
                          css)
            self.assertIn("input::-webkit-contacts-auto-fill-button"
                          "{cursor:pointer}", css)
            self.assertIn("input::-webkit-credentials-auto-fill-button"
                          "{cursor:pointer}", css)
            self.assertIn("input::-webkit-caps-lock-indicator"
                          "{color:var(--warn,#e5c17a)}", css)


    def test_slow_update_hybrid_pointer_and_reduced_data(self):
        # 画面の更新が遅い端末ではアニメーションや遷移が残像・
        # ちらつきになり、指でも触れるハイブリッド端末では主入力
        # がマウスのため粗いポインタ向けのタップ領域が効かず、
        # データ節約設定では装飾の背景画像まで取得していたため、
        # 動きの停止・タップ領域・背景画像の省略で示す
        # （タスクDE）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("@media(update:slow){", css)
            self.assertIn("*{animation:none!important;"
                          "transition:none!important}", css)
            self.assertIn("@media(any-pointer:coarse){", css)
            self.assertIn("input[type=checkbox],input[type=radio]"
                          "{min-width:24px;min-height:24px}", css)
            self.assertIn("summary{min-height:40px}", css)
            self.assertIn("@media(prefers-reduced-data:reduce){", css)
            self.assertIn("*{background-image:none!important}", css)

    def test_print_expands_targets_and_keeps_meaning_colors(self):
        # 印刷ではリンク先や略語の説明が紙に残らず、強調・進捗・
        # メーターの色も省かれて意味が伝わらず、閉じた折りたたみ
        # の中身も紙に出なかったため、リンク先と説明の併記・色の
        # 保持・折りたたみの展開をそろえる（タスクDE）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn('a[href^="http"]::after,'
                          'a[href^="mailto:"]::after', css)
            self.assertIn('{content:" (" attr(href) ")";'
                          'overflow-wrap:anywhere}', css)
            self.assertIn('abbr[title]::after'
                          '{content:" (" attr(title) ")"}', css)
            self.assertIn("mark,progress,meter"
                          "{-webkit-print-color-adjust:exact;"
                          "print-color-adjust:exact}", css)
            self.assertIn("details::details-content"
                          "{content-visibility:visible}", css)

    def test_japanese_typesetting_spacing_without_synthesis(self):
        # 日本語と英数字の境目や行頭の約物はブラウザ既定の間隔の
        # ままで詰まって読みにくく、斜体や太字の無い書体では
        # 機械的に傾け・太らせた文字になっていたため、字間の
        # 自動調整と合成なしへそろえる（コード・入力欄は字位置が
        # ずれるため自動調整の対象外）（タスクDE）。
        dev = read_static("dev.css")
        remote_css = read_static("remote.css")
        for css in (self.css, dev, remote_css):
            self.assertIn("body{text-autospace:normal;"
                          "text-spacing-trim:trim-start;"
                          "hanging-punctuation:first allow-end;"
                          "font-synthesis:none}", css)
            self.assertIn("pre,code,kbd,samp,var"
                          "{text-autospace:no-autospace}", css)
            self.assertIn("input,textarea,select"
                          "{text-autospace:no-autospace}", css)


if __name__ == '__main__':
    unittest.main()
