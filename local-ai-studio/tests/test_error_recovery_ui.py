"""エラー復旧UX（担当BB）の回帰テスト。

通信失敗・再試行・オフライン表示の配線を固定する。実ブラウザでの
認証後通し確認は未実施のため、静的な配線確認に留める（既存の
画面UXテストと同じ方式）。送信済みPOSTの自動再送は二重送信に
なるため、GETのみ1回再試行であることも固定する。
"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ErrorRecoveryUiTest(unittest.TestCase):
    def setUp(self):
        self.core = (ROOT / "static" / "index-core.js").read_text(
            encoding="utf-8")
        self.run = (ROOT / "static" / "index-run.js").read_text(
            encoding="utf-8")
        self.history = (ROOT / "static" / "index-history.js").read_text(
            encoding="utf-8")

    def test_network_failure_is_japanese_with_next_action(self):
        # fetch自体の失敗（Failed to fetch等の生英語）を出さない。
        self.assertIn("function networkError(err)", self.core)
        self.assertIn("オフラインです。接続が戻ったらもう一度お試しください。",
                      self.core)
        self.assertIn("サーバーに接続できませんでした。接続を確認して"
                      "もう一度お試しください。", self.core)
        # 意図的な中断（AbortError）は変換せずそのまま通す。
        self.assertIn("if(err?.name==='AbortError')return err;", self.core)
        self.assertIn("e.network=true;", self.core)

    def test_only_get_retries_once_and_never_offline(self):
        # POST等の再送は二重送信になるため、GETだけ1回自動再試行する。
        self.assertIn("const retryable=!opts.method||opts.method==='GET';",
                      self.core)
        self.assertIn("retryable&&attempt===0&&navigator.onLine!==false",
                      self.core)
        # HTTPエラー応答（status付き）は再試行せず即座に返す。
        self.assertIn("if(err?.name==='AbortError'||err?.status)throw err;",
                      self.core)

    def test_server_error_and_rate_limit_guidance(self):
        # detailが無い5xx/429でも、次に何をすればよいか分かる文言にする。
        self.assertIn("混み合っています。時間をおいてもう一度お試しください。",
                      self.core)
        self.assertIn("サーバー側でエラーが発生しました。時間をおいて"
                      "もう一度お試しください。", self.core)
        # 空のdetailで空メッセージにしない。配列detail（入力検証
        # エラー）は項目名付き文言へ整えてから使う（タスクX）。
        self.assertIn("const message=detailText(detail);", self.core)
        self.assertIn("let err=Error(message?message:fallback);", self.core)

    def test_offline_banner_is_persistent_and_announced(self):
        self.assertIn("offlineBanner.id='offlineBanner';", self.core)
        self.assertIn("offlineBanner.setAttribute('aria-live','polite');",
                      self.core)
        self.assertIn("オフラインです。接続が戻ると自動で再接続します。", self.core)
        self.assertIn("offlineBanner.hidden=navigator.onLine!==false",
                      self.core)
        self.assertIn("addEventListener('online',updateOfflineBanner);",
                      self.core)
        self.assertIn("addEventListener('offline',updateOfflineBanner);",
                      self.core)

    def test_reconnect_shows_attempt_and_wait(self):
        # 再接続の回数と次回までの秒数が分かる表示にする。
        self.assertIn("'/30回目、約'", self.run)
        self.assertIn("秒後に再試行）", self.run)
        self.assertIn("オフラインのため待機中…接続が戻ると自動で再接続します",
                      self.run)
        # online復帰で待ちを打ち切って即時再接続する。
        self.assertIn("function waitReconnect(ms)", self.run)
        self.assertIn("addEventListener('online',done);", self.run)
        self.assertIn("await waitReconnect(delay);", self.run)

    def test_status_check_failure_offers_retry(self):
        # 接続確認の失敗時はクリック／Enter／Spaceで再試行できる。
        self.assertIn("接続エラー（クリックで再試行）", self.history)
        self.assertIn("$('status').onclick=()=>check();", self.history)
        self.assertIn("ev.key==='Enter'||ev.key===' '", self.history)
        # 成功時は再試行導線を外し、通常表示へ戻す。
        self.assertIn("$('status').onclick=null;", self.history)
        self.assertIn("statusCheckFailed=false;", self.history)
        # 接続復帰時は失敗していた接続確認だけ自動でやり直す。
        self.assertIn("addEventListener('online',()=>{if(statusCheckFailed)"
                      "check()});", self.history)


if __name__ == "__main__":
    unittest.main()
