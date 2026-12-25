"""UI文言整合（担当AS）の回帰テスト。

用語統一（ユーザ→ユーザー）と英語残り（role/admin/thinking/needs_review、
工程表の状態生値）の日本語化を静的に固定する。認証後本番画面の
通し確認は未実施のため、既存の画面UXテストと同じ静的確認に留める。
"""
import unittest
from pathlib import Path
from tests.static_text import read_static

ROOT = Path(__file__).resolve().parents[1] / "static"


def read(name):
    return read_static(name)


class UiWordingTest(unittest.TestCase):
    def test_user_term_unified(self):
        # ログイン画面だけ「ユーザ」で他画面の「ユーザー」と揺れていた。
        for name in ("index.js", "remote.js"):
            text = read(name)
            for stale in ("ユーザ名", "ユーザログイン", "ユーザログアウト"):
                self.assertNotIn(stale, text, name)
        self.assertIn("ユーザー名（ユーザーログインの場合）", read_static('index.js'))
        self.assertIn("ユーザーログイン済み", read("remote.js"))

    def test_english_leftovers_japanized(self):
        dev = read("dev.html")
        remote = read("remote.html")
        for text in (dev, remote):
            self.assertNotIn("ログイン主体・role・セッション期限", text)
            self.assertIn("ログイン主体・ロール・セッション期限", text)
        self.assertNotIn("個別admin", remote)
        self.assertIn("個別管理者", remote)
        self.assertNotIn("needs_review 全件", dev)
        self.assertIn("完成した候補すべて", dev)
        self.assertNotIn("モデルの thinking", dev)
        self.assertIn("モデルの思考（thinking）", dev)
        self.assertIn("ロール（チャット利用者／開発者／管理者）", read_static('index.js'))

    def test_resource_grants_wording_matches_admin_gate(self):
        # 資源割当管理APIの実ゲートは個別adminセッションのみ
        # （中継申告含む、共有資格・中継キー不可）。旧文言へ戻さない。
        remote = read("remote.html")
        self.assertNotIn(
            "管理操作は個別管理者の直接ログイン＋許可ネットワーク直接アクセスのみです",
            remote)
        self.assertIn(
            "管理操作は個別管理者（adminロール）のログインのみです"
            "（中継経由の個別管理者ログインを含む）。"
            "共有資格・中継キーでは操作できません。",
            remote)

    def test_dev_empty_states_and_workflow_labels(self):
        # ジョブ・開発計画の空状態は条件有無と次アクションを示し、計画の
        # 状態・次アクション・中止確認を生値や英語のまま出さない（タスクL）。
        dev = read("dev.html")
        for marker in ("条件に合うジョブはありません",
                       "ジョブはまだありません。「＋ ジョブ」から投入できます",
                       "開発計画はまだありません",
                       "workflowStatusLabels", "workflowNextLabels",
                       "要対応（停止中）",
                       "次にやること: 失敗した子ジョブを確認し",
                       "実行中の子ジョブも中止され",
                       "実行中の処理は止まり、稼働版には反映されません"):
            self.assertIn(marker, dev)
        for stale in ("該当ジョブなし", "開発計画を中止する？",
                      "選択した候補ジョブを中止する？",
                      "r.title+' / '+r.status"):
            self.assertNotIn(stale, dev)

    def test_step_role_status_labels(self):
        dev = read("dev.html")
        self.assertIn("stepRoleLabels", dev)
        self.assertIn("stepStatusLabels", dev)
        for label in ("計画", "実装", "設計", "レビュー", "テスト設計",
                      "待機中", "実行中", "完了", "失敗", "中止", "中断"):
            self.assertIn(label, dev)
        # 生値のまま工程表へ出さない（未知値はフォールバックで生値）。
        self.assertNotIn("[s.role,s.status,", dev)


if __name__ == "__main__":
    unittest.main()
