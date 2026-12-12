import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import checkpoint_service as checkpoints
import plan_execute
import routes_sessions
from conversation_storage import ConversationStorage
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from run_metrics import (
    UsageCallback,
    accumulate,
    measure,
    measured_node,
    track_tool_event,
)


class MetricsTests(unittest.IsolatedAsyncioTestCase):
    def test_overlapping_approvals_exclude_elapsed_time_once(self):
        with (
            patch("run_metrics.perf_counter", side_effect=(0.0, 10.0)),
            measure() as meter,
        ):
            meter.approval("rejected", 2.0, 4.0)
            meter.approval("approved", 1.0, 5.0)
            meter.approval("expired", 6.0, 7.5)
            snapshot = meter.snapshot()
        self.assertEqual(snapshot["approvals_granted"], 1)
        self.assertEqual(snapshot["approvals_denied"], 2)
        self.assertEqual(snapshot["approval_ms"], 5500)
        self.assertEqual(snapshot["elapsed_ms"], 4500)

    async def test_parallel_meters_capture_real_langchain_callbacks(self):
        async def run(count):
            response = AIMessage(
                content="not-logged",
                usage_metadata={
                    "input_tokens": count,
                    "output_tokens": 2,
                    "total_tokens": count + 2,
                },
            )
            model = FakeMessagesListChatModel(
                responses=[response], callbacks=[UsageCallback("test")]
            )
            with measure() as meter:
                await model.ainvoke("secret")
                await asyncio.to_thread(model.invoke, "secret")
                return meter.snapshot()

        with patch.dict(
            os.environ, MODEL_PRICES_PER_MILLION='{"test":{"input":1,"output":2}}'
        ):
            a, b = await asyncio.gather(run(11), run(7))
        self.assertEqual(a["input_tokens"], 22)
        self.assertEqual(b["input_tokens"], 14)
        self.assertEqual(a["output_tokens"], 4)
        self.assertEqual(a["estimated_cost"], 0.00003)
        self.assertEqual(a["reported_calls"], 2)
        self.assertNotIn("secret", json.dumps(a))
        self.assertNotIn("not-logged", json.dumps(a))

    async def test_missing_usage_and_failure_are_not_free(self):
        with measure() as meter:
            cb = UsageCallback("test")
            cb.on_llm_end(SimpleNamespace(generations=[], llm_output={}))
            cb.on_llm_error(RuntimeError("private"))
            track_tool_event({"phase": "result", "call_id": "x", "replayed": True})
            track_tool_event(
                {
                    "phase": "start",
                    "call_id": "y",
                    "tool_name": "write_file",
                    "detail": "private",
                }
            )
            track_tool_event({"phase": "error", "call_id": "y"})
            snap = meter.snapshot()
        self.assertEqual(snap["model_calls"], 2)
        self.assertEqual(snap["model_errors"], 1)
        self.assertEqual(snap["reported_calls"], 0)
        self.assertEqual(
            (snap["tool_calls"], snap["replayed"], snap["tool_errors"]), (1, 1, 1)
        )
        self.assertIsNone(snap["estimated_cost"])
        self.assertNotIn("private", json.dumps(snap))

    async def test_cumulative_checkpoints_and_retention(self):
        async def execute(state):
            track_tool_event({"phase": "start", "call_id": "x", "tool_name": "sample"})
            return {"attempts": {"s": 2}, "last_error": {"kind": "timeout"}}

        node = measured_node("execute_agent", execute)
        first = await node({"current_step_id": "s"})
        row = first["metrics"]["nodes"][0]
        self.assertEqual((row["attempt"], row["error_kind"]), (2, "timeout"))
        value = first["metrics"]
        for _ in range(130):
            value = accumulate(value, row)
        self.assertEqual(value["tool_calls"], 131)
        self.assertEqual(len(value["nodes"]), 128)
        self.assertEqual(len(first["metrics"]["nodes"]), 1)

    async def test_sync_stream_and_restored_history(self):
        def invoke():
            UsageCallback("mock").on_llm_end(
                SimpleNamespace(
                    generations=[],
                    llm_output={
                        "token_usage": {"prompt_tokens": 8, "completion_tokens": 1}
                    },
                )
            )

        async def reply(*args, **kwargs):
            invoke()
            return {"output": "ok"}

        async def stream(*args, **kwargs):
            from langchain_core.messages import AIMessageChunk

            invoke()
            yield AIMessageChunk(content="ok"), {"langgraph_node": "model"}

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = ConversationStorage(str(root / "history.json"))
        for target, value in (
            ("agent.agent", SimpleNamespace(ainvoke=reply, astream=stream)),
            ("agent.storage", store),
            ("routes_sessions.storage", store),
            ("agent.memory_service.is_enabled", lambda: False),
            ("runtime_context.BACKEND_TMP_DIR", root / "files"),
        ):
            self.enterContext(patch(target, value))
        result = await agent.chat_with_agent("hello", "observer", "case")
        self.assertEqual(result["metrics"]["input_tokens"], 8)
        events = [
            json.loads(e[6:])
            async for e in agent.chat_with_agent_stream("next", "observer", "case")
            if e.startswith("data: {")
        ]
        usage = next(e["metrics"] for e in events if e["type"] == "metrics")
        self.assertEqual(usage["reported_calls"], 1)
        restored = await routes_sessions.get_session_messages("observer", "case")
        self.assertEqual(restored.messages[1].metrics, result["metrics"])
        self.assertEqual(restored.messages[3].metrics, usage)

    async def test_workflow_counts_history_compression_once_in_both_apis(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = ConversationStorage(str(root / "history.json"))
        model = FakeMessagesListChatModel(
            responses=[
                AIMessage(
                    content="summary",
                    usage_metadata={
                        "input_tokens": 41,
                        "output_tokens": 3,
                        "total_tokens": 44,
                    },
                )
            ],
            callbacks=[UsageCallback("summary-model")],
        )
        plan = plan_execute.Plan("summary", [plan_execute.PlanStep("a", "respond")])
        for target, value in (
            ("agent.model", model),
            ("agent.agent", object()),
            ("agent.PLAN_EXECUTE_ENABLED", True),
            ("agent.storage", store),
            ("agent.memory_service.is_enabled", lambda: False),
            ("runtime_context.BACKEND_TMP_DIR", root / "files"),
            ("checkpoint_service._RUN_INDEX_PATH", root / "runs.json"),
            ("checkpoint_service.WORKFLOW_CHECKPOINT_PATH", root / "checks.sqlite"),
            ("plan_execute.is_multi_step_task", lambda _: True),
            ("plan_execute.generate_plan", AsyncMock(return_value=plan)),
            (
                "plan_execute.reflect",
                AsyncMock(return_value=plan_execute.Reflection("complete")),
            ),
        ):
            self.enterContext(patch(target, value))
        await checkpoints.initialize_checkpoint_service(
            AsyncMock(return_value={"response": "done"})
        )
        self.addAsyncCleanup(checkpoints.close_checkpoint_service)
        for session in ("sync", "stream"):
            store.save(
                "observer",
                session,
                [HumanMessage(content="x" * 51000), AIMessage(content="a")],
            )
            if session == "sync":
                result = await agent.chat_with_agent("continue", "observer", session)
                stats = result["metrics"]
                run_id = result["workflow"]["run_id"]
            else:
                events = [
                    json.loads(e[6:])
                    async for e in agent.chat_with_agent_stream(
                        "continue", "observer", session
                    )
                    if e.startswith("data: {")
                ]
                stats = next(e["metrics"] for e in events if e["type"] == "metrics")
                run_id = next(e["run_id"] for e in events if e["type"] == "workflow")
            self.assertEqual(
                stats, (await checkpoints.get_run_state(run_id))["metrics"]
            )
            self.assertEqual(stats["models"], {"summary-model": 1})
            self.assertEqual(stats["input_tokens"], 41)
            self.assertEqual(stats["nodes"][0]["node"], "prepare_context")

    def test_planner_tool_snapshot_replaces_previous_registration(self):
        with patch.object(plan_execute, "_RUNTIME_TOOLS", ()):
            plan_execute.set_runtime_tools(
                [SimpleNamespace(name="read_file"), SimpleNamespace(name="bad\nname")]
            )
            self.assertIn("read_file", plan_execute.capability_hint())
            self.assertNotIn("bad", plan_execute.capability_hint())
            plan_execute.set_runtime_tools([SimpleNamespace(name="write_file")])
            self.assertNotIn("read_file", plan_execute.capability_hint())
