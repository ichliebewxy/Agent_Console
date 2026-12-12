"""Side-effect replay contract, including pre-upgrade journals."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import checkpoint_service as checkpoints
import plan_execute
import routes_runs
import workflow_graph
from agent_state import consume_tool_events, reset_tool_call_guards
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from runtime_context import bind_runtime_context
from tool_instrumentation import instrument_tool
from workflow_state import initial_workflow_state
from workspace_transaction import save_tool_receipt


class ToolReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = root
        self.enterContext(patch("runtime_context.BACKEND_TMP_DIR", root))
        self.writes = []

        @tool("submit")
        def submit(value: str):
            """Write a value to an external store fixture."""
            self.writes.append(value)
            return f"ok-{len(self.writes)}"

        @tool("read_file")
        def read_file(value: str):
            """Read the current length."""
            return len(self.writes)

        self.submit = instrument_tool(submit)
        self.read = instrument_tool(read_file)
        reset_tool_call_guards()

    async def test_reorder_while_preserving_intentional_repeats(self):
        with bind_runtime_context("u", "s", "run", "step"):
            for item in ("A", "B", "A"):
                self.submit.invoke({"value": item})
            reset_tool_call_guards()
            self.assertEqual(await self.read.ainvoke({"value": "items"}), 3)
            replay = [await self.submit.ainvoke({"value": v}) for v in ("B", "A", "A")]
            self.assertEqual(replay, ["ok-2", "ok-1", "ok-3"])
            self.assertEqual(
                sum(e.get("replayed", False) for e in consume_tool_events()), 3
            )
            self.assertEqual(self.writes, ["A", "B", "A"])
            # A fourth action is new, even if its parameters match a previous one.
            self.assertEqual(self.submit.invoke({"value": "A"}), "ok-4")

    async def test_reads_are_live_across_retries(self):
        with bind_runtime_context("u", "s", "run", "step"):
            self.assertEqual(await self.read.ainvoke({"value": "A"}), 0)
            self.writes.append("changed")
            reset_tool_call_guards()
            self.assertEqual(await self.read.ainvoke({"value": "A"}), 1)
            self.assertFalse(
                any(event.get("replayed") for event in consume_tool_events())
            )

    async def test_legacy_receipts_in_index_order_and_unknown_effect(self):
        payload = {"value": "A"}
        digest = hashlib.sha256(json.dumps(payload).encode()).hexdigest()[:16]
        for number, receipt in [
            (11, {"status": "started"}),
            (3, {"status": "completed", "result": "old"}),
        ]:
            save_tool_receipt(
                "u", "s", "run", "step", f"run:step:{number}:submit:{digest}", receipt
            )
        with bind_runtime_context("u", "s", "run", "step"):
            await self.read.ainvoke({"value": "context"})
            self.assertEqual(await self.submit.ainvoke(payload), "old")
            self.assertTrue(
                (await self.submit.ainvoke(payload)).startswith("UNKNOWN_EFFECT:")
            )
            self.assertEqual(self.writes, [])

    async def test_unknown_writes_stop_even_when_timeout_is_transient(self):
        @tool("unstable")
        def unstable(value: str):
            """Send a request, then lose its reply."""
            self.writes.append(value)
            raise TimeoutError("request timeout")

        submit = instrument_tool(unstable)

        async def execute(_):
            result = await submit.ainvoke({"value": "A"})
            return {"response": result, "tool_events": consume_tool_events()}

        plan = plan_execute.Plan("submit", [plan_execute.PlanStep("step", "submit")])
        graph = workflow_graph.build_workflow_graph(InMemorySaver(), execute)
        with (
            patch(
                "resource_context.build_resource_context", AsyncMock(return_value=[])
            ),
            patch("plan_execute.generate_plan", AsyncMock(return_value=plan)),
            patch("workflow_graph._sleep_retry", AsyncMock()) as delay,
        ):
            result = await graph.ainvoke(
                initial_workflow_state("run", "u", "s", "submit"),
                {"configurable": {"thread_id": "run"}},
            )
            self.assertEqual(result["run_status"], "waiting_user")
            self.assertEqual(result["last_error"]["kind"], "unknown_effect")
            self.assertFalse(result["last_error"]["retryable"])
            self.assertEqual(result["attempts"]["step"], 1)
            delay.assert_not_awaited()
        with bind_runtime_context("u", "s", "run", "step"):
            reset_tool_call_guards()
            for _ in range(2):
                self.assertTrue(
                    (await submit.ainvoke({"value": "A"})).startswith("UNKNOWN_EFFECT:")
                )
            self.assertEqual(self.writes, ["A"])

    async def test_only_explicit_current_checkpoint_retry_releases_unknown_write(self):
        @tool("submit_once")
        def submit_once(value: str):
            """First request loses its reply, then an operator confirms no write."""
            self.writes.append(value)
            return "TOOL_ERROR: request timeout" if len(self.writes) == 1 else "ok"

        submit = instrument_tool(submit_once)

        async def execute(_):
            result = await submit.ainvoke({"value": "A"})
            return {"response": result, "tool_events": consume_tool_events()}

        plan = plan_execute.Plan("submit", [plan_execute.PlanStep("step", "submit")])
        for target, value in (
            ("checkpoint_service._RUN_INDEX_PATH", self.root / "runs.json"),
            (
                "checkpoint_service.WORKFLOW_CHECKPOINT_PATH",
                self.root / "checkpoints.sqlite",
            ),
            ("routes_runs._project_to_conversation", lambda _: None),
            ("resource_context.build_resource_context", AsyncMock(return_value=[])),
            ("plan_execute.generate_plan", AsyncMock(return_value=plan)),
            (
                "plan_execute.reflect",
                AsyncMock(return_value=plan_execute.Reflection("complete")),
            ),
        ):
            self.enterContext(patch(target, value))
        await checkpoints.initialize_checkpoint_service(execute)
        self.addAsyncCleanup(checkpoints.close_checkpoint_service)
        await checkpoints.get_workflow().ainvoke(
            initial_workflow_state("run", "u", "s", "submit"),
            checkpoints.workflow_config("run"),
            durability="sync",
        )
        app = FastAPI()
        app.include_router(routes_runs.router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            state = (await client.get("/runs/run")).json()["state"]
            self.assertEqual(state["interrupts"][0]["actions"], ["retry", "abort"])
            checkpoint = state["checkpoint_id"]
            url = "/runs/run/resume"
            self.assertEqual(
                (
                    await client.post(
                        "/runs/run/fork",
                        json={"checkpoint_id": checkpoint, "continue_run": True},
                    )
                ).status_code,
                409,
            )
            for invalid in [
                {"action": "retry"},
                {"checkpoint_id": checkpoint},
                {"action": "modify", "checkpoint_id": checkpoint},
                {"action": "retry", "checkpoint_id": "stale"},
            ]:
                self.assertEqual(
                    (await client.post(url, json=invalid)).status_code, 409
                )
            self.assertEqual(self.writes, ["A"])
            payload = {"action": "retry", "checkpoint_id": checkpoint}
            result = await client.post(url, json=payload)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["state"]["run_status"], "completed")
            self.assertEqual((await client.post(url, json=payload)).status_code, 409)
            self.assertEqual(self.writes, ["A", "A"])
