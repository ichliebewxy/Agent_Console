"""Exercise the actual recovery routes with isolated checkpoints and workspace."""

import hashlib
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
from conversation_storage import ConversationStorage
from runtime_context import (
    active_workspace_dir,
    current_runtime_context,
    session_files_dir,
)
from workflow_state import initial_workflow_state
from workflow_stream import stream_workflow_events
from workspace_transaction import WorkspaceChanged


class ForkTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        plan = plan_execute.Plan(
            "report",
            [
                plan_execute.PlanStep("prep", "prepare"),
                plan_execute.PlanStep("write", "write report.txt"),
            ],
        )
        for target, value in (
            ("runtime_context.BACKEND_TMP_DIR", root / "workspaces"),
            ("checkpoint_service._RUN_INDEX_PATH", root / "runs.json"),
            (
                "checkpoint_service.WORKFLOW_CHECKPOINT_PATH",
                root / "checkpoints.sqlite",
            ),
            ("routes_runs.storage", ConversationStorage(str(root / "history.json"))),
            ("artifact_service._signing_key", lambda: b"test-key"),
            ("plan_execute.generate_plan", AsyncMock(return_value=plan)),
            (
                "plan_execute.reflect",
                AsyncMock(return_value=plan_execute.Reflection("continue")),
            ),
            ("resource_context.build_resource_context", AsyncMock(return_value=[])),
        ):
            self.enterContext(patch(target, value))
        app = FastAPI()
        app.include_router(routes_runs.router)
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )
        )
        self.calls = []
        self.output = Path("deliverables") / "report.txt"

        async def execute(_):
            step = current_runtime_context().step_id
            self.calls.append(step)
            workspace = active_workspace_dir()
            marker = workspace / "marker.txt"
            if step == "prep":
                marker.write_text("initial")
                return {"response": "prepared"}
            self.assertEqual(marker.read_text(), "initial")
            value = f"write-{self.calls.count(step)}"
            target = workspace / self.output
            target.parent.mkdir(exist_ok=True)
            target.write_text(value)
            return {"response": value}

        await checkpoints.initialize_checkpoint_service(execute)
        self.addAsyncCleanup(checkpoints.close_checkpoint_service)
        await checkpoints.get_workflow().ainvoke(
            initial_workflow_state(
                "parent",
                "u",
                "s",
                "write",
                acceptance_checks=[{"kind": "file_exists", "path": "report.txt"}],
            ),
            checkpoints.workflow_config("parent"),
            durability="sync",
        )
        self.history = await checkpoints.get_run_history("parent")
        self.initial = (await self.client.get("/runs/parent")).json()["state"]

    async def fork(self, next_node, *, run=True):
        checkpoint = next(
            row
            for row in self.history
            if row["next"] == [next_node] and row["current_step_id"] == "write"
        )
        response = await self.client.post(
            "/runs/parent/fork",
            json={
                "checkpoint_id": checkpoint["checkpoint_id"],
                "continue_run": run,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["state"]
        self.assertNotEqual(state["run_id"], "parent")
        self.assertEqual(state["parent_run_id"], "parent")
        self.assertEqual(state["fork_checkpoint_id"], checkpoint["checkpoint_id"])
        return state

    async def test_fork_and_delayed_resume_keep_distinct_downloads(self):
        old_url = self.initial["artifacts"][0]["download_url"]
        child = await self.fork("begin_step_transaction", run=False)
        self.assertEqual(child["metrics"], {})
        # A different session turn can change the visible files before resume.
        (session_files_dir("u", "s") / "marker.txt").write_text("later")
        response = await self.client.post(
            f"/runs/{child['run_id']}/resume",
            json={"action": "retry", "checkpoint_id": child["checkpoint_id"]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["state"]
        self.assertEqual(state["run_status"], "completed")
        self.assertEqual(self.calls, ["prep", "write", "write"])
        new_url = state["artifacts"][0]["download_url"]
        self.assertNotEqual(new_url, old_url)
        self.assertEqual((await self.client.get(old_url)).text, "write-1")
        self.assertEqual((await self.client.get(new_url)).text, "write-2")
        self.assertEqual(
            (session_files_dir("u", "s") / self.output).read_text(), "write-2"
        )
        self.assertEqual(
            (await checkpoints.get_run_state("parent"))["checkpoint_id"],
            self.initial["checkpoint_id"],
        )
        receipt = state["effect_receipts"][f"{child['run_id']}:write:workspace_commit"]
        self.assertEqual(
            receipt["artifact_sha256"]["report.txt"],
            hashlib.sha256(b"write-2").hexdigest(),
        )

    async def test_fork_after_execution_does_not_execute_the_step_twice(self):
        for node in ["validate_step", "commit_step", "reflect"]:
            with self.subTest(next_node=node):
                child = await self.fork(node)
                self.assertEqual(child["run_status"], "completed")
                url = child["artifacts"][0]["download_url"]
                self.assertEqual((await self.client.get(url)).text, "write-1")
                self.assertEqual(self.calls, ["prep", "write"])

    async def test_failed_child_checkpoint_does_not_switch_visible_files(self):
        checkpoint = next(
            row for row in self.history if row["next"] == ["begin_step_transaction"]
        )
        visible = session_files_dir("u", "s")
        with (
            patch.object(
                checkpoints.get_checkpointer(), "aput", side_effect=OSError("disk full")
            ),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            await checkpoints.fork_run("parent", checkpoint["checkpoint_id"])
        self.assertEqual(session_files_dir("u", "s"), visible)
        self.assertEqual((visible / self.output).read_text(), "write-1")
        self.assertEqual(await checkpoints.list_runs("u", "s"), [])

    async def test_validated_draft_change_cannot_be_published(self):
        child = await self.fork("commit_step", run=False)
        from runtime_context import workflow_step_dir

        staging = workflow_step_dir("u", "s", child["run_id"], "write") / "staging"
        (staging / self.output).write_text("changed")
        state = await checkpoints.resume_run(child["run_id"], {"action": "retry"})
        self.assertEqual(state["run_status"], "waiting_user")
        self.assertEqual(state["last_error"]["kind"], "artifact_mismatch")
        self.assertFalse((session_files_dir("u", "s") / self.output).exists())
        self.assertEqual(
            (await self.client.get(self.initial["artifacts"][0]["download_url"])).text,
            "write-1",
        )

    async def test_stream_never_reports_done_for_a_failed_commit(self):
        with patch(
            "workflow_graph.commit_step_transaction",
            side_effect=WorkspaceChanged("fixture mismatch"),
        ):
            events = [
                event
                async for event in stream_workflow_events(
                    initial_workflow_state("mismatch", "u", "s", "write")
                )
            ]
        attempts = [e for e in events if e["type"] == "execute"]
        self.assertFalse(any(e["status"] == "done" for e in attempts))
        self.assertEqual(attempts[-1]["status"], "failed")
        self.assertEqual(attempts[-1]["result"], "fixture mismatch")
        self.assertEqual(events[-1]["status"], "waiting_user")
