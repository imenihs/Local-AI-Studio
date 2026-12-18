# -*- coding: utf-8 -*-
"""担当AQ 通知・状態表示: ジョブ完了・失敗・承認待ちの画面通知。

状態遷移バナー（aria-live）、未読件数のタブタイトル表示と新着マーク、
タブ復帰時の即時更新を固定する。初回取得と表示集合の変化で既存ジョブを
新規遷移と誤認しないこと、ブラウザ通知の許可を勝手に要求しないことも含む。
"""
import pathlib
import unittest
from tests.static_text import read_static

ROOT = pathlib.Path(__file__).resolve().parents[1]


class JobNotificationUiTest(unittest.TestCase):
    def setUp(self):
        self.html = read_static("dev.html")

    def test_notify_region_is_live_and_initially_hidden(self):
        self.assertIn(
            '<div id="jobNotify" class="notice" role="status" '
            'aria-live="polite" hidden>', self.html)
        self.assertIn('id="jobNotifyText"', self.html)
        self.assertIn('id="jobNotifyClose"', self.html)

    def test_transition_labels_cover_review_failure_and_completion(self):
        for key, label in (
                ("awaiting_review", "承認待ちになりました"),
                ("integrated", "完了し統合済みになりました"),
                ("failed", "失敗しました"),
                ("cancelled", "中止されました"),
                ("interrupted", "中断しました")):
            self.assertIn(f"{key}:'{label}'", self.html)

    def test_first_load_and_set_changes_do_not_notify(self):
        # 初回取得（prevJobStates が null）では既存状態を通知しない。
        self.assertIn("prevJobStates=null", self.html)
        self.assertIn("if(prevJobStates){", self.html)
        # 前回表示に無かったジョブ（検索・ページ移動で現れた）は対象外。
        self.assertIn("const before=prevJobStates.get(r.id)", self.html)
        self.assertIn("if(before&&before!==after&&notifyLabels[after])",
                      self.html)
        # 通知は直近5件までで、古い通知で画面を埋めない。
        self.assertIn("notifyMessages=notifyMessages.slice(-5)", self.html)

    def test_unread_title_and_new_badge_clear_on_select(self):
        self.assertIn("document.title=(unreadJobs.size?'('+unreadJobs.size+') ':'')"
                      "+'Local AI Studio | 開発管理'", self.html)
        self.assertIn("badge('unread','新着')", self.html)
        # 選択中ジョブの遷移は未読にせず、選択操作で未読を解除する。
        self.assertIn("if(r.id!==selected)unreadJobs.add(r.id)", self.html)
        self.assertIn("if(unreadJobs.delete(id))renderJobNotify()",
                      self.html)
        # 閉じるボタンで通知と未読をまとめて消せる。
        self.assertIn("notifyMessages=[];unreadJobs.clear()",
                      self.html)

    def test_returning_to_tab_refreshes_only_when_auto_refresh_on(self):
        # 離席中の遷移を復帰直後に通知へつなぐ。自動更新OFFでは勝手に取得しない。
        self.assertIn(
            "if($('autoRefresh').checked)refresh()", self.html)
        self.assertIn("detectJobTransitions(rows)", self.html)

    def test_browser_notification_permission_is_not_requested(self):
        self.assertNotIn("Notification.requestPermission", self.html)
        self.assertNotIn("new Notification", self.html)


if __name__ == "__main__":
    unittest.main()
