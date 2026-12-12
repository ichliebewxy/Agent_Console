import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from langchain_core.messages import AIMessage
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import checkpoint_service
import goal_mode
import plan_execute
import routes_chat
import routes_runs
import routes_sessions
from acceptance import request_checks, run_checks
from conversation_storage import ConversationStorage
from runtime_context import (
    active_workspace_dir,
    bind_runtime_context,
    current_runtime_context,
    session_files_dir,
)


class DeliveryAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.storage = ConversationStorage(str(self.root / "history.json"))
        for target, value in (
            ("runtime_context.BACKEND_TMP_DIR", self.root / "workspaces"),
            ("checkpoint_service._RUN_INDEX_PATH", self.root / "runs.json"),
            (
                "checkpoint_service.WORKFLOW_CHECKPOINT_PATH",
                self.root / "checkpoints.sqlite",
            ),
            ("agent.storage", self.storage),
            ("routes_sessions.storage", self.storage),
            ("routes_runs.storage", self.storage),
            ("agent.agent", object()),
            ("agent.memory_service.is_enabled", lambda: False),
            ("bash_tool.record_bash_audit", lambda **kwargs: None),
            ("local_runtime_service.record_tool_failure", lambda *args: None),
            ("artifact_service._signing_key", lambda: b"test-key"),
        ):
            self.enterContext(patch(target, value))
        app = FastAPI()
        for router in (routes_chat.router, routes_runs.router, routes_sessions.router):
            app.include_router(router)
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )
        )

    async def stream(self, message, session="s", **kwargs):
        res = await self.client.post(
            "/chat/stream",
            json={"message": message, "user_id": "u", "session_id": session, **kwargs},
        )
        self.assertEqual(res.status_code, 200, res.text)
        chunks = [
            line[6:] for line in res.text.splitlines() if line.startswith("data: ")
        ]
        self.assertEqual(chunks.pop(), "[DONE]")
        events = [json.loads(chunk) for chunk in chunks]
        self.assertFalse(any(e["type"] == "error" for e in events), events)
        return events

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

    async def test_goal_cannot_accept_missing_columns_or_nonzero_tests(self):
        attempts = 0

        async def worker(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            root = active_workspace_dir()
            folder = root / "deliverables"
            folder.mkdir(exist_ok=True)
            (folder / "results.csv").write_text(
                "name\n" if attempts == 1 else "name,total\n", encoding="utf-8-sig"
            )
            (root / "test_delivery.py").write_text(
                "import unittest\nclass Delivery(unittest.TestCase):\n"
                f"    def test_result(self): self.assertEqual({attempts}, 2)\n",
                encoding="utf-8",
            )
            return {"messages": [AIMessage(content="已生成")]}

        fake = AsyncMock()
        fake.ainvoke.side_effect = worker
        judge = AsyncMock(return_value=goal_mode.GoalEvaluation(True, "完成"))
        self.enterContext(patch.object(agent, "agent", fake))
        self.enterContext(patch.object(goal_mode, "evaluate_goal", judge))
        checks = [
            {
                "kind": "table_columns",
                "path": "results.csv",
                "columns": ["name", "total"],
            },
            {"kind": "test_exit_code", "command": "python -m unittest test_delivery"},
        ]
        res = await self.client.post(
            "/chat",
            json={
                "message": "/goal 交付结果",
                "user_id": "u",
                "session_id": "s",
                "acceptance_checks": checks,
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        card = res.json()["acceptance"]
        self.assertEqual(card["status"], "waiting_user")
        self.assertIn("total", card["check_results"][0]["detail"])
        self.assertEqual(card["check_results"][1]["exit_code"], 1)
        judge.assert_not_awaited()
        events = await self.stream("/goal retry " + card["goal_id"])
        checked = next(e["acceptance"] for e in events if e["type"] == "acceptance")
        self.assertEqual(checked["status"], "completed")
        self.assertEqual(checked["check_results"][1]["exit_code"], 0)
        self.assertTrue(all(c["passed"] for c in checked["check_results"]))
        self.assertEqual(judge.await_count, 1)
        history = (await self.client.get("/sessions/u/s")).json()["messages"]
        self.assertEqual(history[-1]["acceptance"], checked)
        await self.stream("/goal retry " + card["goal_id"])
        self.assertEqual(attempts, 2)

    async def test_table_formats_and_invalid_contracts(self):
        with bind_runtime_context("u", "formats"):
            output = active_workspace_dir() / "deliverables"
            output.mkdir()
            (output / "table.tsv").write_text("地区\t金额\n", encoding="utf-8-sig")
            book = Workbook()
            book.active.append(["地区", "金额"])
            book.save(output / "table.xlsx")
            (output / "broken.xlsx").write_bytes(b"broken")
            results = await run_checks(
                [
                    {"kind": "table_columns", "path": name, "columns": ["金额"]}
                    for name in ("table.tsv", "table.xlsx", "broken.xlsx")
                ]
            )
            self.assertEqual([r["passed"] for r in results], [True, True, False])
        for check in (
            {"kind": "file_exists", "path": "../outside.md"},
            {"kind": "table_columns", "path": "result.csv", "columns": []},
            {"kind": "unknown"},
        ):
            res = await self.client.post(
                "/chat/stream", json={"message": "验收", "acceptance_checks": [check]}
            )
            self.assertEqual(res.status_code, 422)
        self.assertEqual(
            request_checks("分析 input.csv，然后生成 report.md", None),
            [{"kind": "file_exists", "path": "report.md"}],
        )
        self.assertEqual(request_checks("如何生成 report.md？", None), [])
        self.assertEqual(request_checks("生成 report.md", []), [])

    async def test_stronger_checks_are_optional_and_validate_content(self):
        with bind_runtime_context("u", "strict"):
            output = active_workspace_dir() / "deliverables"
            output.mkdir()
            (output / "empty.txt").write_bytes(b"")
            (output / "data.csv").write_text("id,value\n", encoding="utf-8-sig")
            strong = {"kind": "table_data", "path": "data.csv", "columns": ["value"],
                      "unique_by": "id", "min_rows": 2}
            results = await run_checks([
                {"kind": "file_exists", "path": "empty.txt"},
                {"kind": "file_nonempty", "path": "empty.txt"},
                {"kind": "table_columns", "path": "data.csv", "columns": ["value"]},
                strong,
            ])
            self.assertEqual([r["passed"] for r in results], [True, False, True, False])
            for rows, passed in [
                ("id,value\n1,0\n2,3", True),
                ("id,value\n1,0\n,\n", False),
                ("id,value\n1,0\n 1 ,3", False),
                ("id,value\n1,0\n2, ", False),
                ("id,value,value\n1,0,1\n2,3,4", False),
                ("id,value\n1,0\n2", False),
            ]:
                (output / "data.csv").write_text(rows, encoding="utf-8")
                self.assertEqual((await run_checks([strong]))[0]["passed"], passed, rows)
            book = Workbook()
            for row in (["id","value"],[1,0],[2,False]):
                book.active.append(row)
            book.save(output / "data.xlsx")
            self.assertTrue((await run_checks([{**strong, "path": "data.xlsx"}]))[0]["passed"])
        for minimum in (0, True, 1.2, 100001):
            response = await self.client.post("/chat", json={
                "message": "check", "acceptance_checks": [{**strong, "min_rows": minimum}]
            })
            self.assertEqual(response.status_code, 422)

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

    async def test_existing_goal_adopts_checks_and_direct_mode_uses_same_verifier(self):
        fake = AsyncMock()
        fake.ainvoke.return_value = {"messages": [AIMessage(content="已生成")]}
        self.enterContext(patch.object(agent, "agent", fake))
        self.enterContext(patch.object(agent, "PLAN_EXECUTE_ENABLED", False))
        self.storage.save_goal_state(
            "u", "s", {"condition": "交付报告", "status": "active", "iterations": 1}
        )
        events = await self.stream("生成 report.md")
        goal = next(e["acceptance"] for e in events if e["type"] == "acceptance")
        self.assertTrue(goal["goal_id"])
        self.assertEqual(goal["status"], "waiting_user")
        direct = await self.stream("生成 report.md", session="direct")
        card = next(e["acceptance"] for e in direct if e["type"] == "acceptance")
        self.assertEqual(card["kind"], "turn")
        self.assertFalse(card["check_results"][0]["passed"])
