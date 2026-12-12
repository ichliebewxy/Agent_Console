"""Isolated FastAPI app, session and SSE assertions shared by the delivery tests."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import routes_chat
import routes_runs
import routes_sessions
from conversation_storage import ConversationStorage


class DeliveryApiCase(unittest.IsolatedAsyncioTestCase):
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
