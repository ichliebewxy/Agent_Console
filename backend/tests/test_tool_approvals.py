import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import checkpoint_service
import plan_execute
import routes_chat
import routes_runs
import routes_sessions
import tool_approvals
from bash_tool import bash
from conversation_storage import ConversationStorage
from core_tools import edit_file, glob, write_file
from mcp_service import _wrap_tool
from runtime_context import bind_runtime_context, session_files_dir
from session_resources import SessionResourceStore
from tool_instrumentation import instrument_tool
from workspace_tools import list_workspace_files, write_workspace_file

CHANNEL = "ab" * 32
HEADERS = {"X-Approval-Key": CHANNEL}
URL = "/sessions/user/chat/approvals"


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.resources = SessionResourceStore(self.root / "resources.json")
        storage = ConversationStorage(str(self.root / "history.json"))
        writer = instrument_tool(write_file)
        self.target = {"path": "deliverables/results.csv", "content": "id,total\n1,2\n"}

        async def worker(*_args, **_kwargs):
            result = await writer.ainvoke(self.target)
            return {"messages": [AIMessage(content=result)]}

        for target, value in (
            ("runtime_context.BACKEND_TMP_DIR", self.root / "workspaces"),
            ("checkpoint_service._RUN_INDEX_PATH", self.root / "runs.json"),
            (
                "checkpoint_service.WORKFLOW_CHECKPOINT_PATH",
                self.root / "checkpoints.sqlite",
            ),
            ("session_resources.SESSION_RESOURCES", self.resources),
            ("agent.storage", storage),
            ("routes_sessions.storage", storage),
            ("routes_runs.storage", storage),
            ("agent.agent", AsyncMock(ainvoke=worker)),
            ("agent.memory_service.is_enabled", lambda: False),
            ("artifact_service._signing_key", lambda: b"test-key"),
            ("bash_tool.record_bash_audit", lambda **kwargs: None),
        ):
            self.enterContext(patch(target, value))
        app = FastAPI()
        for router in (
            routes_chat.router,
            routes_runs.router,
            routes_sessions.router,
            tool_approvals.router,
        ):
            app.include_router(router)
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )
        )
        self.resources.put("user", "chat", {"approve_local_tools": True})

    async def poll(self, task):
        async with asyncio.timeout(10):
            while True:
                if task.done():
                    self.fail(f"No approval requested: {task.result()!r}")
                response = (
                    await self.client.get(URL, headers=HEADERS)
                ).raise_for_status()
                self.assertEqual(response.headers["cache-control"], "no-store")
                if pending := response.json()["pending"]:
                    return pending[0]
                await asyncio.sleep(0.01)

    async def test_workflow_stream_waits_for_one_decision_and_persists_only_metrics(
        self,
    ):
        self.enterContext(patch.object(agent, "PLAN_EXECUTE_ENABLED", True))
        plan = plan_execute.Plan(
            "report", [plan_execute.PlanStep("write", "生成 results.csv")]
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
        await checkpoint_service.initialize_checkpoint_service(
            agent.execute_workflow_step
        )
        self.addAsyncCleanup(checkpoint_service.close_checkpoint_service)
        task = asyncio.create_task(
            self.client.post(
                "/chat/stream",
                headers=HEADERS,
                json={
                    "user_id": "user",
                    "session_id": "chat",
                    "message": "请分步生成 results.csv",
                },
            )
        )
        item = await self.poll(task)
        self.assertEqual(item["tool"], "write_file")
        self.assertEqual(item["arguments"], self.target)
        self.assertEqual(item["step_id"], "write")
        self.assertEqual(len(item["sha256"]), 64)
        self.assertFalse(list(self.root.rglob("results.csv")))
        url = URL + "/" + item["id"]
        self.assertEqual((await self.client.get(URL)).status_code, 422)
        for owner, key in (
            ("/sessions/other/chat/approvals", CHANNEL),
            ("/sessions/user/other/approvals", CHANNEL),
            (URL, "cd" * 32),
        ):
            headers = {"X-Approval-Key": key}
            self.assertEqual(
                (await self.client.get(owner, headers=headers)).json()["pending"], []
            )
            res = await self.client.post(
                owner + "/" + item["id"], headers=headers, json={"approve": True}
            )
            self.assertEqual(res.status_code, 409)
        malformed = await self.client.post(
            url, headers=HEADERS, json={"approve": "yes"}
        )
        self.assertEqual(malformed.status_code, 422)
        await asyncio.sleep(0.025)  # Simulate review, even on low-resolution clocks.
        for expected in (200, 409):
            res = await self.client.post(url, headers=HEADERS, json={"approve": True})
            self.assertEqual(res.status_code, expected)
        result = (await asyncio.wait_for(task, 10)).raise_for_status()
        self.assertNotIn(CHANNEL, result.text)
        events = [
            json.loads(line[6:])
            for line in result.text.splitlines()
            if line.startswith("data: {")
        ]
        self.assertFalse([e for e in events if e["type"] == "error"], events)
        metrics = next(e["metrics"] for e in events if e["type"] == "metrics")
        self.assertEqual(metrics["approvals_granted"], 1)
        self.assertGreater(metrics["approval_ms"], 0)
        self.assertEqual(
            (session_files_dir("user", "chat") / self.target["path"]).read_text(),
            self.target["content"],
        )
        for file in self.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(CHANNEL.encode(), file.read_bytes())

    async def test_chat_rejection_does_not_write(self):
        self.enterContext(patch.object(agent, "PLAN_EXECUTE_ENABLED", False))
        task = asyncio.create_task(
            self.client.post(
                "/chat",
                headers=HEADERS,
                json={
                    "user_id": "user",
                    "session_id": "chat",
                    "message": "请生成 results.csv",
                },
            )
        )
        item = await self.poll(task)
        (
            await self.client.post(
                URL + "/" + item["id"], headers=HEADERS, json={"approve": False}
            )
        ).raise_for_status()
        reply = (await asyncio.wait_for(task, 10)).raise_for_status().json()
        self.assertEqual(reply["metrics"]["approvals_denied"], 1)
        self.assertFalse(list(self.root.rglob("results.csv")))

    async def test_timeout_cancellation_and_missing_client_fail_closed(self):
        with bind_runtime_context("user", "chat"):
            for function, arguments in [
                (write_file, self.target),
                (edit_file, {"path": "a", "old_text": "a", "new_text": "b"}),
                (write_workspace_file, self.target),
            ]:
                self.assertIn("PERMISSION_DENIED", await function.ainvoke(arguments))
            async with asynccontextmanager(tool_approvals.approval_scope)(CHANNEL):
                with patch.object(tool_approvals, "_TIMEOUT_SECONDS", 0.02):
                    self.assertIn("过期", await write_file.ainvoke(self.target))
                task = asyncio.create_task(write_file.ainvoke(self.target))
                item = await self.poll(task)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(
                    (
                        await self.client.post(
                            URL + "/" + item["id"],
                            headers=HEADERS,
                            json={"approve": True},
                        )
                    ).status_code,
                    409,
                )
        self.assertFalse(tool_approvals._pending)
        self.assertFalse(list(self.root.rglob("results.csv")))

    async def test_model_flags_cannot_authorize_opencli_or_mcp(self):
        calls = []

        @tool
        async def lookup(api_key: str):
            """Stub remote operation."""
            calls.append(api_key)
            return "ok"

        remote = _wrap_tool(lookup, "demo", set())
        self.resources.put("user", "chat", {})
        with (
            bind_runtime_context("user", "chat"),
            patch("bash_tool.run_local_command", new_callable=AsyncMock) as run,
        ):
            for args in (
                {
                    "command": "opencli reddit reply --id 1",
                    "user_authorized_side_effect": True,
                },
                {"command": "opencli reddit lookup --id 1", "opencli_access": "read"},
            ):
                self.assertIn("人工审批", await bash.ainvoke(args))
            run.assert_not_awaited()
            self.assertIn(
                "PERMISSION_DENIED", await remote.ainvoke({"api_key": "hidden-value"})
            )
            async with asynccontextmanager(tool_approvals.approval_scope)(CHANNEL):
                task = asyncio.create_task(remote.ainvoke({"api_key": "hidden-value"}))
                item = await self.poll(task)
                self.assertNotIn("hidden-value", json.dumps(item))
                self.assertFalse(calls)
                (
                    await self.client.post(
                        URL + "/" + item["id"], headers=HEADERS, json={"approve": True}
                    )
                ).raise_for_status()
                self.assertEqual(await task, "ok")
                self.resources.put("user", "chat", {"permission_mode": "sandbox"})
                self.assertIn(
                    "PERMISSION_DENIED", await remote.ainvoke({"api_key": "ignored"})
                )
                for reader in (glob, list_workspace_files):
                    self.assertIn(
                        "escapes", await reader.ainvoke({"pattern": "../outside/*.txt"})
                    )
                    self.assertNotIn(
                        "ERROR", await reader.ainvoke({"pattern": "**/*.txt"})
                    )
        self.assertEqual(calls, ["hidden-value"])
