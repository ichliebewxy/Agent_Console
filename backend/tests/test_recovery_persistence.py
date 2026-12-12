"""Failure injection at the run index and real SQLite recovery boundaries."""

import asyncio
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import checkpoint_service as checkpoints
import plan_execute
import run_index
from run_index import RunIndex
from runtime_context import active_workspace_dir

if __package__:
    from .delivery_fixture import DeliveryApiCase
else:
    from delivery_fixture import DeliveryApiCase


class RunIndexPersistenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "runs.json"
        self.index = RunIndex(self.path)
        self.enterContext(patch.object(run_index, "_INDEX_LOCK", asyncio.Lock()))

    async def test_invalid_existing_index_is_never_overwritten(self):
        for raw in (b'{"earlier":', b"[]", b"\xff"):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                with self.assertRaisesRegex(
                    (RuntimeError, TypeError), "workflow run index"
                ):
                    await self.index.register({"run_id": "next"})
                self.assertEqual(self.path.read_bytes(), raw)

    async def test_unreadable_index_preserves_other_runs_on_retry(self):
        await self.index.register({"run_id": "first"})
        with (
            patch.object(Path, "read_text", side_effect=PermissionError("busy")),
            self.assertRaises(PermissionError),
        ):
            await self.index.register({"run_id": "second"})
        await self.index.register({"run_id": "second"})
        rows = await self.index.list_rows(None, None)
        self.assertEqual({r["run_id"] for r in rows}, {"first", "second"})

    async def test_failed_replace_keeps_the_previous_checkpoint_and_no_partial_file(
        self,
    ):
        await self.index.register({"run_id": "a", "checkpoint_id": "old"})
        with (
            patch("os.replace", side_effect=OSError("disk full")),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            await self.index.register({"run_id": "a", "checkpoint_id": "new"})
        self.assertEqual(list(self.root.iterdir()), [self.path])
        (row,) = await self.index.list_rows(None, None)
        self.assertEqual(row["checkpoint_id"], "old")
        await self.index.register({"run_id": "a", "checkpoint_id": "new"})
        (row,) = await self.index.list_rows(None, None)
        self.assertEqual(row["checkpoint_id"], "new")

    async def test_cancel_cannot_release_lock_while_a_writer_is_still_replacing(self):
        import os

        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        replace = os.replace

        def paused_replace(source, target):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(timeout=5):
                raise TimeoutError("Test writer not released")
            replace(source, target)

        with patch("os.replace", side_effect=paused_replace):
            first = asyncio.create_task(self.index.register({"run_id": "first"}))
            await asyncio.wait_for(entered.wait(), timeout=5)
            second = asyncio.create_task(self.index.register({"run_id": "second"}))
            try:
                first.cancel()
                await asyncio.sleep(0)
                self.assertFalse(first.done(), "Cancelled before disk write finished")
                first.cancel()
                await asyncio.sleep(0)
                self.assertFalse(first.done(), "Repeated cancellation released lock")
            finally:
                release.set()
                results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertIsInstance(results[0], asyncio.CancelledError)
        self.assertIsNone(results[1])
        rows = await self.index.list_rows(None, None)
        self.assertEqual({r["run_id"] for r in rows}, {"first", "second"})


class DurableRecoveryTests(DeliveryApiCase):
    async def test_restart_and_two_clients_retrying_the_same_checkpoint(self):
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
        self.enterContext(patch.object(run_index, "_INDEX_LOCK", asyncio.Lock()))
        calls = 0

        async def execute(_):
            nonlocal calls
            calls += 1
            if calls > 1:
                folder = active_workspace_dir() / "deliverables"
                folder.mkdir(exist_ok=True)
                (folder / "report.md").write_text("recovered", encoding="utf-8")
            return {"response": "done"}

        await checkpoints.initialize_checkpoint_service(execute)
        self.addAsyncCleanup(checkpoints.close_checkpoint_service)
        events = await self.stream(
            "生成 report.md",
            acceptance_checks=[{"kind": "file_nonempty", "path": "report.md"}],
        )
        waiting = [e for e in events if e["type"] == "workflow"][-1]
        self.assertEqual(waiting["status"], "waiting_user")
        await checkpoints.close_checkpoint_service()
        await checkpoints.initialize_checkpoint_service(execute)

        run = "/runs/" + waiting["run_id"]
        payload = {"action": "retry", "checkpoint_id": waiting["checkpoint_id"]}
        responses = await asyncio.gather(
            *[self.client.post(run + "/resume", json=payload) for _ in range(2)]
        )
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409])
        self.assertEqual(calls, 2)
        state = (await self.client.get(run)).raise_for_status().json()["state"]
        self.assertEqual(state["run_status"], "completed")
        self.assertEqual(state["attempts"], {"write": 2})
        self.assertNotEqual(state["checkpoint_id"], payload["checkpoint_id"])
        link = state["artifacts"][0]["download_url"]
        self.assertEqual((await self.client.get(link)).text, "recovered")
        messages = (await self.client.get("/sessions/u/s")).json()["messages"]
        self.assertEqual([m["type"] for m in messages], ["human", "ai"])
        self.assertEqual(
            messages[-1]["workflow"]["checkpoint_id"], state["checkpoint_id"]
        )
