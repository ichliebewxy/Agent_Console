"""Recovery after missing artifacts, cycle limits and disconnected streams."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import checkpoint_service
import goal_mode
import plan_execute
from delivery_fixture import DeliveryApiCase
from runtime_context import (
    active_workspace_dir,
    current_runtime_context,
    session_files_dir,
)


class DeliveryRecoveryTests(DeliveryApiCase):
    async def test_cycle_limit_waits_for_human_and_keeps_usage_before_retry(self):
        from run_metrics import track_tool_event

        plan = plan_execute.Plan(
            "report", [plan_execute.PlanStep("write", "生成 report.md")]
        )
        self.enterContext(
            patch("plan_execute.generate_plan", AsyncMock(return_value=plan))
        )
        self.enterContext(
            patch(
                "plan_execute.reflect",
                AsyncMock(return_value=plan_execute.Reflection("complete")),
            )
        )
        self.enterContext(patch("goal_mode.MAX_AGENT_CYCLES", 1))
        middleware = goal_mode.AgentCycleLimitMiddleware()
        seen = set()

        async def execute(_):
            session = current_runtime_context().session_id
            middleware.wrap_model_call(None, lambda _: None)
            folder = active_workspace_dir() / "deliverables"
            folder.mkdir(exist_ok=True)
            (folder / "report.md").write_text("# Report", encoding="utf-8")
            if session not in seen:
                seen.add(session)
                track_tool_event(
                    {"phase": "start", "call_id": "w", "tool_name": "write_file"}
                )
                track_tool_event({"phase": "result", "call_id": "w"})
                middleware.wrap_model_call(
                    None, lambda _: self.fail("Must stop before the next model")
                )
            return {"response": "done"}

        await checkpoint_service.initialize_checkpoint_service(execute)
        self.addAsyncCleanup(checkpoint_service.close_checkpoint_service)
        for session in ("cycle-sync", "cycle-stream"):
            if session == "cycle-sync":
                reply = await self.client.post(
                    "/chat",
                    json={
                        "user_id": "u",
                        "session_id": session,
                        "message": "生成 report.md",
                    },
                )
                initial = reply.raise_for_status().json()
                run = initial["workflow"]
                usage = initial["metrics"]
            else:
                events = await self.stream("生成 report.md", session=session)
                run = [e for e in events if e["type"] == "workflow"][-1]
                usage = next(e["metrics"] for e in events if e["type"] == "metrics")
            url = "/runs/" + run["run_id"]
            state = (await self.client.get(url)).raise_for_status().json()["state"]
            self.assertEqual(state["run_status"], "waiting_user")
            self.assertEqual(state["last_error"]["kind"], "cycle_limit")
            self.assertFalse(state["last_error"]["retryable"])
            self.assertEqual(state["attempts"], {"write": 1})
            self.assertEqual(state["artifacts"], [])
            self.assertEqual(usage["tool_calls"], 1)
            self.assertEqual(usage, state["metrics"])
            self.assertIn("cycle_limit", [n.get("error_kind") for n in usage["nodes"]])
            retry = await self.client.post(
                url + "/resume",
                json={"action": "retry", "checkpoint_id": state["checkpoint_id"]},
            )
            after = retry.raise_for_status().json()["state"]
            self.assertEqual(after["run_status"], "completed")
            self.assertEqual(after["attempts"], {"write": 2})
            self.assertEqual(len(after["artifacts"]), 1)

    async def test_missing_report_recovery_through_stream_and_task_center_routes(self):
        calls = []

        async def execute(_instruction):
            step = current_runtime_context().step_id
            calls.append(step)
            if calls.count("write") == 2:
                delivery = active_workspace_dir() / "deliverables"
                delivery.mkdir(exist_ok=True)
                (delivery / "report.md").write_text("# Report", encoding="utf-8")
            return {"response": "已生成"}

        plan = plan_execute.Plan(
            "准备并交付报告",
            [
                plan_execute.PlanStep("prep", "准备材料"),
                plan_execute.PlanStep("write", "生成 report.md"),
            ],
        )
        self.enterContext(
            patch("plan_execute.generate_plan", AsyncMock(return_value=plan))
        )
        self.enterContext(
            patch(
                "plan_execute.reflect",
                AsyncMock(
                    return_value=plan_execute.Reflection(
                        "complete", [{"action": "remove", "target_index": 2}], "已完成"
                    )
                ),
            )
        )
        await checkpoint_service.initialize_checkpoint_service(execute)
        self.addAsyncCleanup(checkpoint_service.close_checkpoint_service)
        events = await self.stream("请分步生成 report.md")
        last = [e for e in events if e["type"] == "workflow"][-1]
        self.assertEqual(last["status"], "waiting_user")
        self.assertEqual(
            next(e["artifacts"] for e in events if e["type"] == "artifacts"), []
        )
        url = "/runs/" + last["run_id"]
        detail = (await self.client.get(url)).json()["state"]
        self.assertEqual(detail["current_step_id"], "write")
        self.assertEqual(detail["artifacts"], [])
        self.assertFalse(detail["steps"][1]["check_results"][0]["passed"])
        self.assertEqual(detail["last_error"]["kind"], "acceptance_failed")
        self.assertTrue(detail["resumable"])
        denied = await self.client.post(url + "/resume", json={"action": "skip"})
        self.assertEqual(denied.status_code, 409)
        checkpoints = (await self.client.get(url + "/checkpoints?compact=true")).json()[
            "checkpoints"
        ]
        self.assertEqual(checkpoints[0]["checkpoint_id"], last["checkpoint_id"])
        self.assertEqual(checkpoints[0]["step_title"], "生成 report.md")
        await checkpoint_service.register_run(
            {
                "run_id": "other",
                "user_id": "u",
                "session_id": "other",
                "run_status": "completed",
            }
        )
        rows = (await self.client.get("/runs?user_id=u")).json()["runs"]
        self.assertEqual([r["session_id"] for r in rows], ["s", "other"])
        self.assertEqual(
            (await self.client.get("/runs?user_id=someone")).json()["runs"], []
        )
        payload = {"action": "retry", "checkpoint_id": last["checkpoint_id"]}
        stale = await self.client.post(
            url + "/resume",
            json={**payload, "checkpoint_id": checkpoints[1]["checkpoint_id"]},
        )
        self.assertEqual(stale.status_code, 409)
        result = await self.client.post(url + "/resume", json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        state = result.json()["state"]
        self.assertEqual(state["run_status"], "completed")
        self.assertEqual(calls, ["prep", "write", "write"])
        self.assertTrue(state["steps"][1]["check_results"][0]["passed"])
        self.assertEqual([f["path"] for f in state["artifacts"]], ["report.md"])
        link = state["artifacts"][0]["download_url"]
        # Other runs in the same session can replace a file with the same name.
        (session_files_dir("u", "s") / "deliverables" / "report.md").write_text(
            "later", encoding="utf-8"
        )
        self.assertEqual((await self.client.get(link)).text, "# Report")
        self.assertEqual((await self.client.get(link.split("?")[0])).status_code, 404)
        history = (await self.client.get("/sessions/u/s")).json()["messages"]
        self.assertEqual(history[-1]["artifacts"], state["artifacts"])
        self.assertTrue(history[-1]["plan"]["steps"][1]["check_results"][0]["passed"])
        self.assertEqual(
            (await self.client.post(url + "/resume", json=payload)).status_code, 409
        )

    async def test_running_then_disconnected_stream_resumes_from_its_durable_step(self):
        entered = asyncio.Event()

        async def execute(_):
            if not entered.is_set():
                entered.set()
                await asyncio.Future()
            folder = active_workspace_dir() / "deliverables"
            folder.mkdir(exist_ok=True)
            (folder / "report.md").write_text("resumed", encoding="utf-8")
            return {"response": "完成"}

        plan = plan_execute.Plan(
            "生成报告", [plan_execute.PlanStep("write", "生成 report.md")]
        )
        self.enterContext(
            patch("plan_execute.generate_plan", AsyncMock(return_value=plan))
        )
        self.enterContext(
            patch(
                "plan_execute.reflect",
                AsyncMock(return_value=plan_execute.Reflection("complete")),
            )
        )
        await checkpoint_service.initialize_checkpoint_service(execute)
        self.addAsyncCleanup(checkpoint_service.close_checkpoint_service)
        pending = asyncio.create_task(self.stream("生成 report.md"))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            (row,) = (await self.client.get("/runs?user_id=u")).json()["runs"]
            self.assertEqual(row["run_status"], "running")
            self.assertFalse(row["resumable"])
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        (row,) = (await self.client.get("/runs?user_id=u")).json()["runs"]
        self.assertTrue(row["resumable"])
        url = f"/runs/{row['run_id']}/resume"
        res = await self.client.post(
            url, json={"action": "retry", "checkpoint_id": row["checkpoint_id"]}
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["state"]["run_status"], "completed")
        messages = (await self.client.get("/sessions/u/s")).json()["messages"]
        self.assertEqual([m["type"] for m in messages], ["human", "ai"])
        self.assertEqual(messages[1]["workflow"]["run_id"], row["run_id"])
