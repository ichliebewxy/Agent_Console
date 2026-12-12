"""Check checkpoint compatibility, control human recovery and close finished runs."""

from __future__ import annotations

import asyncio

from langgraph.types import interrupt
from tool_receipts import allow_reconciled_retry
from workflow_effects import current_step
from workflow_state import FLOW_VERSION, WorkflowState, utc_now


async def init_run(state: WorkflowState) -> dict:
    if int(state.get("flow_version", FLOW_VERSION)) != FLOW_VERSION:
        raise RuntimeError("Unsupported workflow checkpoint version.")
    return {
        "flow_version": FLOW_VERSION,
        "run_status": "planning",
        "updated_at": utc_now(),
    }


async def recovery_gate(state: WorkflowState) -> dict:
    choice = interrupt(
        {
            "run_id": state.get("run_id"),
            "step_id": state.get("current_step_id"),
            "error": state.get("last_error"),
            "actions": recovery_actions(state),
        }
    )
    payload = choice if isinstance(choice, dict) else {"action": str(choice or "")}
    action = str(payload.get("action") or "retry").lower()
    if action not in recovery_actions(state):
        raise ValueError("当前恢复操作不可用。")
    step_id = state.get("current_step_id")
    if action == "retry" and (state.get("last_error") or {}).get("unknown_effect"):
        if not payload.get("checkpoint_id"):
            raise ValueError("请在核对外部状态后使用当前检查点确认重试。")
        await asyncio.to_thread(
            allow_reconciled_retry,
            state["user_id"],
            state["session_id"],
            state["run_id"],
            step_id,
            payload["checkpoint_id"],
        )
    steps = dict(state.get("steps") or {})
    if step_id and step_id in steps:
        step = dict(steps[step_id])
        if action == "skip":
            step["status"] = "skipped"
        elif action in {"retry", "modify"}:
            step["status"] = "pending"
            if action == "modify":
                if payload.get("title"):
                    step["title"] = str(payload["title"])
                if payload.get("detail"):
                    step["detail"] = str(payload["detail"])
        steps[step_id] = step
    return {
        "steps": steps,
        "recovery_action": action,
        "run_status": "failed" if action == "abort" else "running",
        "last_error": state.get("last_error") if action == "abort" else None,
        "current_step_id": None if action == "skip" else step_id,
        "updated_at": utc_now(),
    }


def recovery_actions(state: WorkflowState) -> list[str]:
    if (state.get("last_error") or {}).get("unknown_effect"):
        return ["retry", "abort"]
    actions = ["retry", "modify", "abort"]
    if not current_step(state).get("acceptance_checks"):
        actions.insert(2, "skip")
    return actions


async def finalize_success(state: WorkflowState) -> dict:
    response = state.get("final_response", "").strip() or "任务已完成。"
    return {
        "run_status": "completed",
        "current_step_id": None,
        "last_error": None,
        "final_response": response,
        "updated_at": utc_now(),
    }


async def finalize_failed(state: WorkflowState) -> dict:
    response = state.get("final_response", "").strip()
    reason = (
        (state.get("last_error") or {}).get("message")
        or state.get("reflection_reason")
        or "任务已终止。"
    )
    if reason and reason not in response:
        response = f"{response}\n\n任务未完成：{reason}".strip()
    return {
        "run_status": "failed",
        "current_step_id": None,
        "final_response": response,
        "updated_at": utc_now(),
    }
