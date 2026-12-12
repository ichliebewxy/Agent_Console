"""Durable workflow inspection, recovery, and time-travel routes."""

import asyncio

from agent import storage
from artifact_service import list_run_artifacts, open_run_artifact
from checkpoint_service import (
    fork_run,
    get_run_history,
    get_run_state,
    list_runs,
    resume_run,
)
from fastapi import APIRouter, Depends, HTTPException, Query
from goal_mode import agent_cycle_budget
from routes_artifacts import artifact_response
from runtime_context import session_async_lock
from schemas import (
    WorkflowActionRequest,
    WorkflowForkRequest,
    WorkflowHistoryResponse,
    WorkflowRunListResponse,
    WorkflowStateResponse,
)
from session_resources import SESSION_RESOURCES
from tool_approvals import approval_scope

router = APIRouter(prefix="/runs", tags=["workflow-runs"], dependencies=[Depends(approval_scope)])


def _require_managed_workspace(state: dict) -> None:
    if SESSION_RESOURCES.get(state["user_id"], state["session_id"]).workspace_dir:
        raise HTTPException(status_code=409, detail="本地文件夹模式直接执行任务。请先切回不选文件夹运行，再恢复或回滚原会话工作流。")


def _project_to_conversation(state: dict) -> None:
    storage.update_workflow_projection(
        state.get("user_id", ""),
        state.get("session_id", ""),
        state.get("run_id", ""),
        state,
    )


@router.get("", response_model=WorkflowRunListResponse)
async def get_runs(user_id: str | None = None, session_id: str | None = None):
    return WorkflowRunListResponse(runs=await list_runs(user_id, session_id))


@router.get("/{run_id}", response_model=WorkflowStateResponse)
async def get_run(run_id: str):
    try:
        state = await get_run_state(run_id)
        state["artifacts"] = await asyncio.to_thread(list_run_artifacts, state)
        return WorkflowStateResponse(state=state)
    except KeyError:
        raise HTTPException(status_code=404, detail="工作流运行不存在")


@router.get("/{run_id}/checkpoints", response_model=WorkflowHistoryResponse)
async def get_checkpoints(run_id: str, limit: int = Query(100, ge=1, le=500), compact: bool = False):
    checkpoints = await get_run_history(run_id, limit, compact=compact)
    if not checkpoints:
        raise HTTPException(status_code=404, detail="工作流运行不存在")
    return WorkflowHistoryResponse(checkpoints=checkpoints)


@router.get("/{run_id}/artifacts/{step_id}/{artifact_path:path}")
async def download_run_artifact(run_id: str, step_id: str, artifact_path: str, token: str = ""):
    try:
        state = await get_run_state(run_id)
        opened = await asyncio.to_thread(open_run_artifact, state, step_id, artifact_path, token)
        return artifact_response(*opened)
    except (KeyError, OSError, ValueError):
        raise HTTPException(status_code=404, detail="找不到该运行的产物")


@router.post("/{run_id}/resume", response_model=WorkflowStateResponse)
async def resume(run_id: str, request: WorkflowActionRequest):
    try:
        current = await get_run_state(run_id)
        async with session_async_lock(current["user_id"], current["session_id"]):
            _require_managed_workspace(current)
            payload = request.model_dump(exclude_none=True, exclude_unset=True)
            if not (current.get("last_error") or {}).get("unknown_effect"):
                payload.setdefault("checkpoint_id", current.get("checkpoint_id"))
            with agent_cycle_budget():
                state = await resume_run(run_id, payload)
            state["artifacts"] = await asyncio.to_thread(list_run_artifacts, state)
            _project_to_conversation(state)
        return WorkflowStateResponse(state=state)
    except KeyError:
        raise HTTPException(status_code=404, detail="工作流运行不存在")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/{run_id}/fork", response_model=WorkflowStateResponse)
async def fork(run_id: str, request: WorkflowForkRequest):
    try:
        current = await get_run_state(run_id)
        async with session_async_lock(current["user_id"], current["session_id"]):
            _require_managed_workspace(current)
            with agent_cycle_budget():
                state = await fork_run(
                    run_id, request.checkpoint_id, request.patch, continue_run=request.continue_run,
                )
            state["artifacts"] = await asyncio.to_thread(list_run_artifacts, state)
            _project_to_conversation(state)
        return WorkflowStateResponse(state=state)
    except KeyError:
        raise HTTPException(status_code=404, detail="运行或检查点不存在")
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/{run_id}/rollback", response_model=WorkflowStateResponse)
async def rollback(run_id: str, request: WorkflowForkRequest):
    """Alias for checkpoint fork/time travel with optional continued execution."""
    return await fork(run_id, request)
