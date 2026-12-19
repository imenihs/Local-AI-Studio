"""初回モデル出力と無出力時間の計測を検証する。"""
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.telemetry import Trace
from tests.static_text import read_static


class Clock:
    def __init__(self, value=10.0):
        self.value = value

    def __call__(self):
        return self.value


class EventSink:
    def __init__(self):
        self.rows = []

    def add(self, job_id, kind, **payload):
        self.rows.append({"job_id": job_id, "kind": kind, **payload})

    def text(self, value, cap=12000):
        return {
            "text": str(value)[:cap],
            "capture": "bounded_redacted",
            "chars": len(str(value)),
            "truncated": len(str(value)) > cap,
        }


class TestFirstOutputTiming(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.sink = EventSink()
        self.plan = {
            "input_estimate": 10,
            "options": {"num_ctx": 4096, "num_predict": 512},
            "ceiling": 4096,
            "think": False,
        }

    def start_trace(self):
        trace = Trace(self.sink, "job-1", "code")
        self.clock.value = 11.0
        trace.model_start("local", "model:tag", [], False)
        self.clock.value = 12.0
        trace.set_plan(self.plan, 0)
        return trace

    def latest_output(self):
        return [row for row in self.sink.rows if row["kind"] == "model_output"][-1]

    def test_no_output_timer_stops_at_first_content(self):
        with patch("studio.telemetry.time.monotonic", self.clock), \
             patch("studio.telemetry.time.time", return_value=100.0):
            trace = self.start_trace()
            self.clock.value = 14.0
            trace.flush(False)
            before = self.latest_output()
            self.assertEqual(before["no_output_seconds"], 2.0)
            self.assertIsNone(before["first_output_seconds"])

            self.clock.value = 15.0
            trace.frame({"message": {"content": "hello"}, "done": False})
            first = self.latest_output()
            self.assertEqual(first["first_output_seconds"], 3.0)
            self.assertEqual(first["first_output_kind"], "content")
            self.assertIsNone(first["no_output_seconds"])

            self.clock.value = 18.0
            trace.frame({"message": {"content": " world"}, "done": False})
            later = self.latest_output()
            self.assertEqual(later["first_output_seconds"], 3.0)
            self.assertEqual(later["first_output_kind"], "content")
            self.assertIsNone(later["no_output_seconds"])

    def test_final_flush_records_time_when_stream_never_outputs(self):
        with patch("studio.telemetry.time.monotonic", self.clock), \
             patch("studio.telemetry.time.time", return_value=100.0):
            trace = self.start_trace()
            self.clock.value = 16.0
            trace.flush(True)
            output = self.latest_output()
            self.assertEqual(output["no_output_seconds"], 4.0)
            self.assertIsNone(output["first_output_seconds"])
            self.assertIsNone(output["first_output_kind"])
            self.assertTrue(output["final"])

    def test_thinking_is_distinguished_as_first_output(self):
        with patch("studio.telemetry.time.monotonic", self.clock), \
             patch("studio.telemetry.time.time", return_value=100.0):
            trace = self.start_trace()
            self.clock.value = 13.5
            trace.frame({"message": {"thinking": "reason"}, "done": False})
            output = self.latest_output()
            self.assertEqual(output["first_output_seconds"], 1.5)
            self.assertEqual(output["first_output_kind"], "thinking")
            self.assertIsNone(output["no_output_seconds"])

    def test_same_frame_thinking_and_content_are_marked_together(self):
        with patch("studio.telemetry.time.monotonic", self.clock), \
             patch("studio.telemetry.time.time", return_value=100.0):
            trace = self.start_trace()
            self.clock.value = 13.0
            trace.frame({
                "message": {"thinking": "reason", "content": "answer"},
                "done": False,
            })
            output = self.latest_output()
            self.assertEqual(output["first_output_seconds"], 1.0)
            self.assertEqual(output["first_output_kind"], "both")

    def test_new_attempt_resets_first_output_measurement(self):
        with patch("studio.telemetry.time.monotonic", self.clock), \
             patch("studio.telemetry.time.time", return_value=100.0):
            trace = self.start_trace()
            self.clock.value = 13.0
            trace.frame({"message": {"content": "first"}, "done": False})
            self.clock.value = 20.0
            trace.set_plan(self.plan, 1)
            self.clock.value = 22.0
            trace.flush(False)
            output = self.latest_output()
            self.assertEqual(output["no_output_seconds"], 2.0)
            self.assertIsNone(output["first_output_seconds"])
            self.assertIsNone(output["first_output_kind"])

    def test_empty_frame_does_not_count_as_first_output(self):
        with patch("studio.telemetry.time.monotonic", self.clock), \
             patch("studio.telemetry.time.time", return_value=100.0):
            trace = self.start_trace()
            self.clock.value = 14.0
            trace.frame({"message": {"content": "", "thinking": ""}, "done": False})
            output = self.latest_output()
            self.assertIsNone(output["first_output_seconds"])
            self.assertEqual(output["no_output_seconds"], 2.0)


class TestFirstOutputUI(unittest.TestCase):
    def test_job_timeout_and_current_step_are_used_for_no_output_timer(self):
        # R-02分割後は処理がdev-jobs.js側にある。画面単位で連結して読む
        # 分割対応ヘルパーを使い、次の分割でも参照先がずれない形にする。
        source = read_static("dev.html")
        terminal = re.search(r"const terminalEvent=.*?;const live=", source)
        self.assertIsNotNone(terminal)
        self.assertIn("'job_timeout'", terminal.group(0))
        self.assertIn("sec(terminalEvent.created-planEvent.created)", source)
        self.assertIn("const planEvent=[...recent].reverse().find(e=>e.kind==='context_plan')", source)
        self.assertIn("events.filter(e=>e.id>=lastStep.id)", source)
        self.assertIn("!live&&planEvent&&terminalEvent", source)
        self.assertLess(
            source.index("!live&&planEvent&&terminalEvent"),
            source.index("out.no_output_seconds"),
        )


if __name__ == "__main__":
    unittest.main()
