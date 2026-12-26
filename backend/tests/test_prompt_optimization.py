"""Exercise optimization lifecycle and publication without models or user data."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import grade_rules
import routes_optimization as routes

ROOT = "/prompt-optimization"
WINNER = "Keep passages containing a concrete answer."


def optimize(seed, rounds, before_call):
    before_call()
    return {
        "candidates": [
            {"prompt": seed, "validation_score": 0.5, "parent": None},
            {"prompt": WINNER, "validation_score": 0.75, "parent": 0},
        ],
        "best_index": 1,
        "baseline_test_score": 0.75,
        "best_test_score": 0.75,
    }


class OptimizationTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = tmp / "grade_rule.txt"
        self.enterContext(patch.object(grade_rules, "RULE_PATH", self.path))
        self.enterContext(patch.object(routes, "_job", None))
        self.reason = self.enterContext(
            patch.object(routes, "_unavailable_reason", return_value="")
        )
        self.optimize = self.enterContext(
            patch.object(routes, "_optimize", side_effect=optimize)
        )
        app = FastAPI()
        app.include_router(routes.router)
        self.client = self.enterContext(TestClient(app))

    def post(self, path, *, error=None, **body):
        response = self.client.post(ROOT + path, json=body)
        if error:
            self.assertEqual(response.status_code, error, response.text)
        else:
            self.assertTrue(response.is_success, response.text)
        return response.json()

    def state(self):
        return self.client.get(ROOT).raise_for_status().json()

    def start(self):
        return "/runs/" + self.post("/runs", rounds=3)["job"]["id"]

    def wait_for(self, status):
        deadline = time.monotonic() + 5
        job = self.state()["job"]
        while (
            job["status"] in ("running", "cancelling") and time.monotonic() < deadline
        ):
            time.sleep(0.01)
            job = self.state()["job"]
        self.assertEqual(job["status"], status, job)
        return job

    def test_invalid_rounds_and_unavailable_model_do_not_start_jobs(self):
        for rounds in (0, 11):
            self.post("/runs", error=422, rounds=rounds)
        self.reason.return_value = "Missing model"
        self.assertFalse(self.state()["available"])
        self.post("/runs", error=503, rounds=1)
        self.assertIsNone(self.state()["job"])
        self.optimize.assert_not_called()

    def test_cancel_prevents_the_next_call_and_concurrent_runs(self):
        started, release = Event(), Event()

        def blocked(seed, rounds, before_call):
            before_call()
            started.set()
            release.wait(5)
            return optimize(seed, rounds, before_call)

        self.optimize.side_effect = blocked
        try:
            path = self.start()
            self.assertTrue(started.wait(5))
            job = self.state()["job"]
            self.assertEqual((job["calls"], job["max_calls"]), (1, 75))
            self.post("/runs", error=409, rounds=1)
            self.post(path + "/apply", error=409)
            self.post("/runs/stale/cancel", error=409)
            self.assertEqual(self.post(path + "/cancel")["job"]["status"], "cancelling")
            self.post("/runs", error=409, rounds=1)
        finally:
            release.set()
        cancelled = self.wait_for("cancelled")
        self.assertEqual(cancelled["calls"], 1)
        self.assertIsNone(cancelled["result"])
        self.post(path + "/apply", error=409)

    def test_budget_limits_started_calls(self):
        def overrun(seed, rounds, before_call):
            for _ in range(76):
                before_call()

        self.optimize.side_effect = overrun
        self.start()
        self.assertEqual(self.wait_for("failed")["calls"], 75)

    def test_provider_failure_hides_private_details(self):
        self.optimize.side_effect = RuntimeError("private-provider-payload")
        path = self.start()
        self.assertTrue(self.wait_for("failed")["error"])
        self.assertNotIn("private-provider-payload", str(self.state()))
        self.post(path + "/apply", error=409)

    def test_apply_is_explicit_persists_and_resets(self):
        path = self.start()
        self.wait_for("completed")
        self.assertTrue(self.state()["is_default"])
        self.assertFalse(self.path.exists())
        self.post("/runs/stale/apply", error=409)
        self.post(path + "/apply")
        self.assertEqual(self.path.read_text(encoding="utf-8"), WINNER)
        self.assertEqual(self.state()["active_prompt"], WINNER)
        self.post(path + "/apply", error=409)
        self.post("/reset")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.state()["active_prompt"], grade_rules.DEFAULT_GRADE_RULE)

    def test_equal_validation_or_worse_holdout_blocks_publication(self):
        for validation, holdout in ((0.5, 0.75), (0.75, 0.5)):
            with self.subTest(validation=validation, holdout=holdout):
                result = optimize(grade_rules.DEFAULT_GRADE_RULE, 3, lambda: None)
                result["candidates"][1]["validation_score"] = validation
                result["best_test_score"] = holdout
                self.optimize.side_effect = None
                self.optimize.return_value = result
                path = self.start()
                self.wait_for("completed")
                self.post(path + "/apply", error=409)
                self.assertFalse(self.path.exists())

    def test_changed_baseline_blocks_publication(self):
        path = self.start()
        self.wait_for("completed")
        grade_rules.save_rule("A different rule.")
        self.post(path + "/apply", error=409)
        self.assertEqual(grade_rules.active_rule(), "A different rule.")

    def test_rule_round_trip_and_interrupted_replacement(self):
        rule = "Keep useful passages.\r\nReject unrelated ones.\n允许部分证据。"
        grade_rules.save_rule(rule)
        self.assertEqual(self.path.read_bytes(), rule.encode())
        self.assertEqual(grade_rules.active_rule(), rule)
        with (
            patch.object(Path, "replace", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            grade_rules.save_rule("A replacement")
        self.assertEqual(grade_rules.active_rule(), rule)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.path.write_bytes(b"\xff")
        self.assertEqual(grade_rules.active_rule(), grade_rules.DEFAULT_GRADE_RULE)
