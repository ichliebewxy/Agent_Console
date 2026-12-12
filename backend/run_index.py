"""Atomically maintain the on-disk run directory used by the task center."""

import asyncio
import json
from pathlib import Path

from workflow_state import utc_now
from workspace_versions import write_json

_INDEX_LOCK = asyncio.Lock()


class RunIndex:
    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise RuntimeError("Cannot decode the workflow run index.") from exc
        # Never replace an unreadable index with just the newest run.
        if not isinstance(value, dict):
            raise TypeError("Expected a JSON object in the workflow run index.")
        return value

    async def _publish(self, value: dict) -> None:
        # Cancelling to_thread cannot stop a pending file replacement. Keep
        # the index lock until it finishes, even on a repeated cancellation.
        writer = asyncio.create_task(asyncio.to_thread(write_json, self.path, value))
        cancelled = None
        while not writer.done():
            try:
                await asyncio.shield(writer)
            except asyncio.CancelledError as exc:
                cancelled = exc
        writer.result()
        if cancelled is not None:
            raise cancelled

    async def register(self, state: dict) -> None:
        run_id = state.get("run_id")
        if not run_id:
            return
        async with _INDEX_LOCK:
            index = await asyncio.to_thread(self._read)
            previous = index.get(run_id) if isinstance(index.get(run_id), dict) else {}
            index[run_id] = {
                **previous,
                "run_id": run_id,
                "user_id": state.get("user_id", previous.get("user_id", "")),
                "session_id": state.get("session_id", previous.get("session_id", "")),
                "request": state.get("request", previous.get("request", "")),
                "run_status": state.get(
                    "run_status", previous.get("run_status", "planning")
                ),
                "updated_at": state.get("updated_at") or utc_now(),
                "created_at": previous.get("created_at")
                or state.get("created_at")
                or utc_now(),
            }
            if state.get("parent_run_id"):
                index[run_id]["parent_run_id"] = state["parent_run_id"]
                index[run_id]["fork_checkpoint_id"] = state["fork_checkpoint_id"]
            if state.get("checkpoint_id"):
                index[run_id]["checkpoint_id"] = state["checkpoint_id"]
            await self._publish(index)

    async def list_rows(
        self, user_id: str | None, session_id: str | None
    ) -> list[dict]:
        async with _INDEX_LOCK:
            index = await asyncio.to_thread(self._read)
        return [
            row
            for row in index.values()
            if isinstance(row, dict)
            and (user_id is None or row.get("user_id") == user_id)
            and (session_id is None or row.get("session_id") == session_id)
        ]

    async def remove(self, run_id: str) -> None:
        async with _INDEX_LOCK:
            index = await asyncio.to_thread(self._read)
            if run_id in index:
                del index[run_id]
                await self._publish(index)

    async def delete_session(
        self, user_id: str, session_id: str, get_checkpointer
    ) -> None:
        """Remove a session's run index entries and durable workflow state."""
        async with _INDEX_LOCK:
            index = await asyncio.to_thread(self._read)
            run_ids = [
                run_id
                for run_id, row in index.items()
                if isinstance(row, dict)
                and row.get("user_id") == user_id
                and row.get("session_id") == session_id
            ]
            if not run_ids:
                return
            checkpointer = get_checkpointer()
            for run_id in run_ids:
                await checkpointer.adelete_thread(run_id)
                index.pop(run_id)
            await self._publish(index)
