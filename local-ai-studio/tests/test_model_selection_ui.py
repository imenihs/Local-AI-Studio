"""モデル選択UX（担当AV）の回帰テスト。

モード選択のグループ化と思考対応明示、Mellum選択時の思考設定無効化と
選択保持・復元、VRAM要約表示を静的に固定する。認証後本番画面の
通し確認は未実施のため、既存の画面UXテストと同じ静的確認に留める。
"""
import unittest
from pathlib import Path
from tests.static_text import read_static

ROOT = Path(__file__).resolve().parents[1] / "static"


def read(name):
    return read_static(name)


class ModelSelectionUiTest(unittest.TestCase):
    def test_mode_options_grouped_with_thinking_support(self):
        html = read("index.html")
        for label in ("処理モード（モデルは自動で選ぶ）", "モデル直接（ローカル）",
                      "Qwen直接（思考対応）", "Gemma直接（思考対応）",
                      "Mellum直接（思考なし・高速）"):
            self.assertIn(label, html)
        # 送信値は従来どおり（サーバ側のmode契約を変えない）。
        for value in ("auto", "normal", "detail", "review", "code",
                      "qwen", "gemma", "mellum", "cloud"):
            self.assertIn(f'value="{value}"', html)

    def test_mellum_disables_effort_and_selection_is_restored(self):
        js = read_static('index.js')
        self.assertIn("function syncEffortAvailability()", js)
        self.assertIn("modeSelect.value==='mellum'", js)
        self.assertIn("effortSelect.disabled=noThinking", js)
        self.assertIn("Mellumは思考（thinking）非対応のため思考設定は使えません", js)
        # 選択の保存・復元。現在の選択肢に無い保存値は無視する。
        self.assertIn("localai_model_pref", js)
        self.assertIn("[...modeSelect.options].some(o=>o.value===pref.mode)", js)
        self.assertIn("[...effortSelect.options].some(o=>o.value===pref.effort)", js)
        self.assertIn("modeSelect.onchange=()=>{syncEffortAvailability();saveModelPref()}", js)

    def test_gpu_state_is_on_the_development_page_only(self):
        # 遅いときに管理者が見るもので、チャットを使う人には用が無い。
        self.assertNotIn('GPU計測', read_static('index.js'))
        self.assertNotIn('gpuInfo', read_static('index.html'))
        dev = read_static('dev.html')
        self.assertIn("function vramSummaryText(x)", dev)
        self.assertIn("VRAM使用: ", dev)
        # 層を減らして動かしているときは、速くする方法を出す（§116）。
        self.assertIn("GPUを使うアプリを閉じ、5分おいてから使うと速くなります", dev)
        self.assertIn("読込中モデル: 不明（取得失敗）", dev)
        # 生JSONは詳細として残し、要約だけにしない。
        self.assertIn("生データ（JSON）", dev)
        self.assertIn("showGpu(vramSummaryText(result),result)", dev)

    def test_gpu_probe_checks_the_reply_and_locks_while_measuring(self):
        dev = read_static('dev.html')
        self.assertIn("VRAMピーク: ", dev)
        probe = dev[dev.index("$('gpuProbe').onclick"):]
        # 測る条件は始めに固定し、終わるまで二重に押せない。
        for marker in ("const model=$('gpuModel').value,"
                       "ctx=Number($('gpuContext').value)",
                       "for(const b of controls)$(b).disabled=true;",
                       "typeof result.model!=='string'",
                       "測定だけ完了している可能性があるため",
                       "測定できませんでした: ",
                       "for(const b of controls)$(b).disabled=false;"):
            self.assertIn(marker, probe)
        self.assertLess(probe.index("測定の応答を読み取れませんでした"),
                        probe.index("benchmarkSummaryText(result)"))

if __name__ == "__main__":
    unittest.main()
