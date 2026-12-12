"""Lifecycle and API helpers for durable workflow checkpoints."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")

from langgraph.checkpoint.base import copy_checkpoint, create_checkpoint
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from settings import (
    PLAN_EXECUTE_MAX_STEPS,
    PROJECT_ROOT,
    WORKFLOW_CHECKPOINT_PATH,
    WORKFLOW_MAX_RETRIES,
)
from workflow_graph import build_workflow_graph, recovery_actions
from workflow_state import public_workflow_state, utc_now
from workspace_transaction import discard_unpublished_fork, fork_workspace, publish_fork

_SAVER_CONTEXT = None
_CHECKPOINTER = None
_WORKFLOW = None
_RUN_INDEX_PATH = PROJECT_ROOT / "data" / "workflow_runs.json"
_RUN_INDEX_LOCK = asyncio.Lock()
_EXECUTING: set[str] = set()


@contextmanager
def executing_run(run_id: str):
    _EXECUTING.add(run_id)
    try:
        yield
    finally:
        _EXECUTING.discard(run_id)


def workflow_config(run_id: str, checkpoint_id: str | None = None) -> dict:
    # LangGraph can infer the root namespace for invoke(), but update_state()
    # requires it to be explicit when restoring a historical snapshot.
    configurable = {"thread_id": run_id, "checkpoint_ns": ""}
    if checkpoint_id:
        configurable["checkpoint_id"] = checkpoint_id
    return {"configurable": configurable, "recursion_limit": max(100, (PLAN_EXECUTE_MAX_STEPS + 1) * (8 + 3 * WORKFLOW_MAX_RETRIES))}


async def initialize_checkpoint_service(execute_step) -> None:
    global _SAVER_CONTEXT, _CHECKPOINTER, _WORKFLOW
    if _WORKFLOW is not None:
        return
    WORKFLOW_CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    _SAVER_CONTEXT = AsyncSqliteSaver.from_conn_string(str(WORKFLOW_CHECKPOINT_PATH))
    _CHECKPOINTER = await _SAVER_CONTEXT.__aenter__()
    await _CHECKPOINTER.setup()
    _WORKFLOW = build_workflow_graph(_CHECKPOINTER, execute_step)


async def close_checkpoint_service() -> None:
    global _SAVER_CONTEXT, _CHECKPOINTER, _WORKFLOW
    context = _SAVER_CONTEXT
    _WORKFLOW = None
    _CHECKPOINTER = None
    _SAVER_CONTEXT = None
    if context is not None:
        await context.__aexit__(None, None, None)


def get_workflow():
    if _WORKFLOW is None:
        raise RuntimeError("Workflow checkpoint service is not initialized.")
    return _WORKFLOW


def get_checkpointer():
    if _CHECKPOINTER is None:
        raise RuntimeError("Workflow checkpoint service is not initialized.")
    return _CHECKPOINTER


def _read_run_index() -> dict:
    try:
        value = json.loads(_RUN_INDEX_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_run_index(value: dict) -> None:
    _RUN_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = _RUN_INDEX_PATH.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    os.replace(temporary, _RUN_INDEX_PATH)


async def register_run(state: dict) -> None:
    run_id = state.get("run_id")
    if not run_id:
        return
    async with _RUN_INDEX_LOCK:
        index = await asyncio.to_thread(_read_run_index)
        previous = index.get(run_id) if isinstance(index.get(run_id), dict) else {}
        index[run_id] = {
            **previous,
            "run_id": run_id,
            "user_id": state.get("user_id", previous.get("user_id", "")),
            "session_id": state.get("session_id", previous.get("session_id", "")),
            "request": state.get("request", previous.get("request", "")),
            "run_status": state.get("run_status", previous.get("run_status", "planning")),
            "updated_at": state.get("updated_at") or utc_now(),
            "created_at": previous.get("created_at") or state.get("created_at") or utc_now(),
        }
        if state.get("parent_run_id"):
            index[run_id]["parent_run_id"] = state["parent_run_id"]
            index[run_id]["fork_checkpoint_id"] = state["fork_checkpoint_id"]
        if state.get("checkpoint_id"):
            index[run_id]["checkpoint_id"] = state["checkpoint_id"]
        await asyncio.to_thread(_write_run_index, index)


async def list_runs(user_id: str | None = None, session_id: str | None = None) -> list[dict]:
    async with _RUN_INDEX_LOCK:
        index = await asyncio.to_thread(_read_run_index)
    rows = [value for value in index.values() if isinstance(value, dict)]
    if user_id is not None:
        rows = [row for row in rows if row.get("user_id") == user_id]
    if session_id is not None:
        rows = [row for row in rows if row.get("session_id") == session_id]
    for row in rows:
        if row.get("run_status") in {"completed", "failed"} and row["run_id"] not in _EXECUTING:
            continue
        try:
            state = await get_run_state(row["run_id"])
        except KeyError:  # The first durable checkpoint may still be pending.
            continue
        row.update({key: state[key] for key in ("run_status", "updated_at", "resumable", "checkpoint_id")})
        step = next((s for s in state["steps"] if s["id"] == state["current_step_id"]), {})
        row["current_step_title"] = step.get("title", "")
    rows.sort(key=lambda row: row.get("updated_at", ""), reverse=True)
    return sorted(rows, key=lambda row: not (row.get("resumable") or row.get("run_status") == "waiting_user"))


async def delete_session_runs(user_id: str, session_id: str) -> None:
    """Remove a session's run index entries and durable workflow state."""
    async with _RUN_INDEX_LOCK:
        index = await asyncio.to_thread(_read_run_index)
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
        await asyncio.to_thread(_write_run_index, index)


def _checkpoint_id(config: dict | None) -> str | None:
    return ((config or {}).get("configurable") or {}).get("checkpoint_id")


def serialize_snapshot(snapshot) -> dict[str, Any]:
    values = dict(snapshot.values or {})
    interrupts = []
    task_errors = []
    for task in snapshot.tasks or ():
        interrupts.extend(
            getattr(item, "value", item) for item in (getattr(task, "interrupts", None) or ())
        )
        if getattr(task, "error", None):
            task_errors.append(str(task.error))
    public = public_workflow_state(values)
    public.update(
        {
            "checkpoint_id": _checkpoint_id(snapshot.config),
            "parent_checkpoint_id": _checkpoint_id(snapshot.parent_config),
            "created_at": snapshot.created_at or public.get("created_at", ""),
            "next": list(snapshot.next or ()),
            "interrupts": interrupts,
            "task_errors": task_errors,
            "metadata": dict(snapshot.metadata or {}),
        }
    )
    if interrupts and public.get("run_status") != "completed":
        public["run_status"] = "waiting_user"
    return public


async def get_run_state(run_id: str) -> dict:
    snapshot = await get_workflow().aget_state(workflow_config(run_id))
    if not snapshot.values:
        raise KeyError(run_id)
    state = serialize_snapshot(snapshot)
    state["resumable"] = bool(snapshot.next) and state["run_status"] not in {"failed", "completed"} and run_id not in _EXECUTING
    return state


async def get_run_history(run_id: str, limit: int = 100, *, compact: bool = False) -> list[dict]:
    rows = []
    async for snapshot in get_workflow().aget_state_history(
        workflow_config(run_id),
        limit=max(1, min(limit, 500)),
    ):
        state = serialize_snapshot(snapshot)
        if compact:
            step_id = state["current_step_id"] or state["last_committed_step_id"]
            step = next((s for s in state["steps"] if s["id"] == step_id), {})
            state = {**{key: state[key] for key in ("checkpoint_id", "created_at", "next", "run_status")},
                     "step_title": step.get("title", ""), "sequence": state["metadata"].get("step")}
        rows.append(state)
    return rows


async def resume_run(run_id: str, payload: dict) -> dict:
    workflow = get_workflow()
    snapshot = await workflow.aget_state(workflow_config(run_id))
    if not snapshot.values:
        raise KeyError(run_id)
    has_interrupt = any(getattr(task, "interrupts", None) for task in snapshot.tasks or ())
    if payload.get("checkpoint_id") and payload["checkpoint_id"] != _checkpoint_id(snapshot.config):
        raise ValueError("恢复点已更新，请刷新任务后再操作。")
    if not snapshot.next or snapshot.values.get("run_status") in {"completed", "failed"}:
        raise ValueError("该工作流已经结束，无法继续恢复。")
    action = payload.get("action", "retry")
    if (
        has_interrupt
        and (snapshot.values.get("last_error") or {}).get("unknown_effect")
        and action != "abort"
        and (payload.get("action") != "retry" or not payload.get("checkpoint_id"))
    ):
        raise ValueError("外部操作结果未知，请核对后使用当前检查点确认重试或终止。")
    if has_interrupt and action not in recovery_actions(snapshot.values):
        raise ValueError("本步骤包含必需的验收条件，请重做或终止。")
    with executing_run(run_id):
        if not has_interrupt and action == "abort":
            await workflow.aupdate_state(
                snapshot.config,
                {"run_status": "failed", "last_error": {"kind": "aborted", "message": "用户终止任务。"}},
                as_node="finalize_failed",
            )
        else:
            if not has_interrupt and action != "retry":
                raise ValueError("该检查点仅支持继续执行或终止。")
            await workflow.ainvoke(Command(resume=payload) if has_interrupt else None,
                                   workflow_config(run_id), durability="sync")
    state = await get_run_state(run_id)
    await register_run(state)
    return state


def _state_patch(source: dict, patch: dict) -> dict:
    # Allow editing the task, never the server's evidence of a committed write.
    updates = {key: patch[key] for key in ("objective", "final_response") if key in patch}
    if any(not isinstance(value, str) for value in updates.values()):
        raise ValueError("目标和回复必须为文本。")
    if "steps" in patch:
        if not isinstance(patch["steps"], dict):
            raise ValueError("步骤更新需要按步骤 ID 提交。")
        steps = dict(source.get("steps") or {})
        for step_id, change in patch["steps"].items():
            if not isinstance(change, dict) or step_id not in steps:
                raise ValueError("无效的步骤更新。")
            edits = {key: change[key] for key in ("title", "detail") if key in change}
            if any(not isinstance(value, str) for value in edits.values()):
                raise ValueError("步骤标题与详情必须为文本。")
            if steps[step_id]["status"] != "done":
                steps[step_id] = {**steps[step_id], **edits}
        updates["steps"] = steps
    return updates


async def fork_run(
    run_id: str,
    checkpoint_id: str,
    patch: dict | None = None,
    *,
    continue_run: bool = False,
) -> dict:
    """Create an independent thread without rewriting the source's state or files."""
    workflow = get_workflow()
    saver = get_checkpointer()
    config = workflow_config(run_id, checkpoint_id)
    source = await workflow.aget_state(config)
    saved = await saver.aget_tuple(config)
    if not checkpoint_id or not saved or source.values.get("run_id") != run_id:
        raise KeyError(checkpoint_id)
    edits = _state_patch(source.values, patch or {})
    latest = await workflow.aget_state(workflow_config(run_id))
    if (latest.values.get("last_error") or {}).get("unknown_effect"):
        raise ValueError("外部操作结果未知，请先核对当前运行，再进行分叉。")
    child = str(uuid4())
    workspace = await asyncio.to_thread(
        fork_workspace, source.values, latest.values, child, source.next
    )
    # Keep the graph's precise next-node channels, but no pending writes from
    # the old thread. They belong to the execution *after* this checkpoint.
    step = saved.metadata["step"]
    checkpoint = create_checkpoint(copy_checkpoint(saved.checkpoint), None, step)
    now = utc_now()
    fields = {
        **edits, **workspace, "run_id": child, "parent_run_id": run_id,
        "fork_checkpoint_id": checkpoint_id, "created_at": now, "updated_at": now,
        "metrics": {},
    }
    checkpoint["channel_values"].update(fields)
    versions = checkpoint["channel_versions"]
    for key in fields:
        versions.setdefault(key, versions["run_id"])
    child_config = workflow_config(child)
    prepared = {**source.values, **fields, "checkpoint_id": checkpoint["id"]}
    try:
        await saver.aput(
            child_config, checkpoint, {"source": "fork", "step": step, "parents": {}}, versions
        )
        await register_run(prepared)
        await asyncio.to_thread(publish_fork, prepared)
    except Exception:
        async with _RUN_INDEX_LOCK:
            index = await asyncio.to_thread(_read_run_index)
            if child in index:
                del index[child]
                await asyncio.to_thread(_write_run_index, index)
        await saver.adelete_thread(child)
        await asyncio.to_thread(discard_unpublished_fork, prepared["user_id"], prepared["session_id"], child)
        raise
    # Recreate a recovery interrupt in the new thread so that a future resume
    # accepts a human decision, even for a fork left paused by the caller.
    if source.next and (continue_run or "recovery_gate" in source.next):
        with executing_run(child):
            await workflow.ainvoke(None, child_config, durability="sync")
    state = await get_run_state(child)
    await register_run(state)
    return state
