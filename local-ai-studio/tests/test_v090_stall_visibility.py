"""モデル無通信とタイムアウト原因の可視化を検証する。"""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from studio07.inference import MODEL_IDLE_TIMEOUT_SECONDS, ModelIdleTimeout
from studio07.jobs import Jobs
from studio07.storage import open_db


class TestStallVisibility(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.db = lambda: open_db(self.base)
        self.jobs = Jobs(self.db, self.base, {"development": {}}, None)
        self.now = 1000.0

    def tearDown(self):
        self.temporary.cleanup()

    def seed_job(self, job_id, events, status="running", step_created=900.0, error=None):
        with closing(self.db()) as connection:
            connection.execute(
                "INSERT INTO dev_jobs VALUES (?,?,?,?,?,?,?,?)",
                (
                    job_id,
                    status,
                    "code",
                    json.dumps({"goal": "stall visibility test"}),
                    None,
                    error,
                    self.now - 200.0,
                    self.now,
                ),
            )
            if status == "running":
                connection.execute(
                    "INSERT INTO agent_steps(job_id,role,status,elapsed,created) VALUES (?,?,?,?,?)",
                    (job_id, "code", "running", 0.0, step_created),
                )
            for kind, created, payload in events:
                connection.execute(
                    "INSERT INTO dev_events(job_id,kind,payload,created) VALUES (?,?,?,?)",
                    (job_id, kind, json.dumps(payload), created),
                )
            connection.commit()

    def get_job(self, job_id):
        with patch("studio07.jobs.time.time", return_value=self.now):
            return self.jobs.get(job_id)

    def test_no_output_uses_current_plan_as_idle_baseline(self):
        self.seed_job("no-output", [("context_plan", self.now - 89.0, {})])
        result = self.get_job("no-output")
        self.assertEqual(result["current_model_state"], "loading_or_prefill")
        self.assertEqual(result["current_model_idle_seconds"], 89.0)
        self.assertEqual(result["current_model_idle_timeout_seconds"], 90)

    def test_idle_timeout_state_uses_existing_ninety_second_limit(self):
        self.seed_job("idle-timeout", [("context_plan", self.now - 91.0, {})])
        result = self.get_job("idle-timeout")
        self.assertEqual(result["current_model_state"], "model_idle_timeout")
        self.assertGreaterEqual(result["current_model_idle_seconds"], 90.0)
        self.assertIn("90秒", result["next_action"])

    def test_generation_idle_uses_last_model_frame(self):
        self.seed_job(
            "generating",
            [
                ("context_plan", self.now - 100.0, {}),
                ("model_output", self.now - 12.0, {"last_model_activity": self.now - 12.0}),
            ],
        )
        result = self.get_job("generating")
        self.assertEqual(result["current_model_state"], "generating")
        self.assertEqual(result["current_model_idle_seconds"], 12.0)

    def test_new_plan_resets_idle_baseline_after_previous_attempt(self):
        self.seed_job(
            "retry-plan",
            [
                ("context_plan", self.now - 150.0, {}),
                ("model_output", self.now - 140.0, {"last_model_activity": self.now - 140.0}),
                ("context_plan", self.now - 10.0, {}),
            ],
        )
        result = self.get_job("retry-plan")
        self.assertEqual(result["current_model_state"], "loading_or_prefill")
        self.assertEqual(result["current_model_idle_seconds"], 10.0)

    def test_gpu_wait_is_not_misclassified_as_model_idle(self):
        self.seed_job("gpu-wait", [("waiting_gpu", self.now - 150.0, {})], step_created=self.now - 200.0)
        result = self.get_job("gpu-wait")
        self.assertEqual(result["current_model_state"], "waiting_gpu")
        self.assertIsNone(result["current_model_idle_seconds"])

    def test_failed_jobs_distinguish_timeout_causes(self):
        cases = (
            ("model-idle", "Ollama stream idle timeout: no frame for 90 seconds", "model_idle_timeout", "90秒"),
            ("step-timeout", "code timeout after 360 seconds", "step_timeout", "役割別"),
            ("job-timeout", "Job time budget exhausted", "job_timeout", "全体"),
        )
        for job_id, error, expected, guidance in cases:
            with self.subTest(job_id=job_id):
                self.seed_job(job_id, [], status="failed", error=error)
                result = self.get_job(job_id)
                self.assertEqual(result["failure_kind"], expected)
                self.assertIn(guidance, result["next_action"])

    def test_transport_idle_timeout_constant_and_exception(self):
        self.assertEqual(MODEL_IDLE_TIMEOUT_SECONDS, 90)
        self.assertTrue(issubclass(ModelIdleTimeout, RuntimeError))

    def test_development_ui_exposes_idle_state_and_failure_reason(self):
        source = (Path(__file__).resolve().parents[1] / "static" / "dev.html").read_text(encoding="utf-8")
        self.assertIn("model_idle_timeout", source)
        self.assertIn("最終活動から", source)
        self.assertIn("failureLabels", source)
        self.assertIn("モデル無応答", source)


if __name__ == "__main__":
    unittest.main()
