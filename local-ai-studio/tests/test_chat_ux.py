"""チャット画面UX（送信可否・履歴検索/空状態・下書き保持）の回帰テスト。"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ChatUxTest(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.css = (ROOT / "static" / "index.css").read_text(encoding="utf-8")
        self.js = {
            name: (ROOT / "static" / name).read_text(encoding="utf-8")
            for name in ("index-core.js", "index-history.js", "index-run.js",
                         "index-ui.js", "index-render.js", "index-handlers.js")
        }
        self.all_js = "".join(self.js.values())

    def test_send_button_starts_disabled_and_state_is_centralized(self):
        # 空・空白のみでは送信できず、理由が title で分かること。
        self.assertIn('id="send" disabled title="メッセージを入力すると送信できます"',
                      self.html)
        self.assertIn("Enterで送信、Shift+Enterで改行", self.html)
        history = self.js["index-history.js"]
        self.assertIn("function updateSendButton()", history)
        self.assertIn(
            "send.disabled=busy||uploading||loadingHistory||empty", history)
        self.assertIn("$('input').oninput=()=>{saveDraft();updateSendButton()}",
                      history)
        # 直接 disabled を戻す経路が残ると空送信・生成中送信が復活する。
        self.assertNotIn("$('send').disabled=false", self.all_js)
        self.assertNotIn("$('send').disabled=true", self.all_js)

    def test_history_search_is_server_side_debounced_with_snippet(self):
        self.assertIn('id="chatSearch" type="search"', self.html)
        self.assertIn("#chatSearch{", self.css)
        self.assertIn(".listEmpty{", self.css)
        self.assertIn(".chatSnippet{", self.css)
        core = self.js["index-core.js"]
        draw = core.split("function drawChatList()")[1].split(
            "// 検索入力は300ms")[0]
        # 描画自体はAPIを叩かず、本文一致のsnippetをtextContentで出す。
        self.assertNotIn("api(chatListUrl())", draw)
        self.assertIn("sn.textContent=x.match_snippet", draw)
        self.assertIn("タイトルと本文を検索しています", draw)
        self.assertIn("このプロジェクトのチャットはまだありません", draw)
        self.assertIn("aria-current", draw)
        # 入力はdebounce＋世代番号で古い応答を捨てる。refreshも検索語を維持。
        self.assertIn("function scheduleChatSearch()", core)
        self.assertIn("},300)}", core)
        self.assertIn("ticket!==chatSearchTicket", core)
        self.assertIn("'?q='+encodeURIComponent(query)", core)
        self.assertIn("$('chatSearch').oninput=()=>scheduleChatSearch()",
                      self.js["index-history.js"])

    def test_draft_is_kept_per_chat_and_not_carried_over(self):
        ui = self.js["index-ui.js"]
        self.assertIn("function saveDraft()", ui)
        self.assertIn("function restoreDraft()", ui)
        # 切替時に保存して入力欄を空にし、別チャットへ持ち越さない。
        self.assertIn("function resetChat(){saveDraft();", ui)
        self.assertIn("$('input').value='';historyControls()}", ui)
        history = self.js["index-history.js"]
        self.assertIn("restoreDraft();", history)
        # 新規作成（添付の自動作成含む）では新規分下書きを移す。
        self.assertIn("await load(x.id,true)", history)
        self.assertIn("drafts.set(id,draft);drafts.delete('new:'+projectId)",
                      history)
        # 送信したら下書きを消し、削除したチャットの下書きも残さない。
        self.assertIn("drafts.delete(chat);drafts.delete('new:'+projectId)",
                      self.js["index-run.js"])
        self.assertIn("drafts.delete(x.id)", self.js["index-core.js"])
        # ログイン切替で前ユーザーの下書きを残さない。保存はメモリ内のみ。
        self.assertEqual(ui.count("drafts.clear();resetChat()"), 2)
        self.assertNotIn("localStorage.setItem('draft", self.all_js)
        self.assertNotIn("sessionStorage.setItem('draft", self.all_js)

    def test_delete_confirm_names_target_and_empty_states_guide(self):
        # 削除確認は対象チャット名と取消不可を示し、ボタンにもtitleを付ける。
        core = self.js["index-core.js"]
        self.assertIn("del.title='削除'", core)
        self.assertIn("を削除しますか？この操作は取り消せません。", core)
        self.assertNotIn("confirm('この履歴を削除しますか？')", core)
        # 資料管理と関連チャット参照の空状態は次アクションを案内する。
        self.assertIn("資料はまだありません。入力欄への貼り付け",
                      self.js["index-handlers.js"])
        self.assertIn("参照できる他のチャットがまだありません",
                      self.js["index-ui.js"])


if __name__ == "__main__":
    unittest.main()
