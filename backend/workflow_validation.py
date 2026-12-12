"""Classify step failures and check deliverables against the staged workspace."""

from __future__ import annotations

import asyncio
import re

from acceptance import failed_checks, run_checks
from runtime_context import bind_runtime_context
from tool_result import contains_error_result
from workflow_state import WorkflowState, utc_now
from workspace_versions import WorkspaceChanged, staged_artifact_hashes

_TRANSIENT_MARKERS = (
    "timeout",
    "timed out",
    "429",
    "rate limit",
    "temporarily unavailable",
    "connection error",
    "connection failed",
    "connection refused",
    "connection reset",
    "connection aborted",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "upstream error",
    "连接超时",
    "连接失败",
    "连接拒绝",
    "网络错误",
    "限流",
    "暂时不可用",
)
_TRANSIENT_HTTP_STATUS = re.compile(r"(?:^|\D)(?:500|502|503|504)(?:\D|$)")


def is_transient_error(error_text: str) -> bool:
    lowered = error_text.lower()
    return any(marker in lowered for marker in _TRANSIENT_MARKERS) or bool(
        _TRANSIENT_HTTP_STATUS.search(lowered)
    )


def _checks_for_step(state: WorkflowState) -> list[dict]:
    """Re-check earlier deliveries before publishing the current step."""
    applicable = [
        check
        for step in (state.get("steps") or {}).values()
        if step["id"] == state["current_step_id"] or step.get("status") == "done"
        for check in step.get("acceptance_checks") or []
    ]
    return [
        check for check in state.get("acceptance_checks") or [] if check in applicable
    ]


async def _check_staged_delivery(state: WorkflowState, result: dict) -> str:
    """Attach acceptance evidence and a hash for a later commit-time comparison."""
    step_id = state["current_step_id"]
    with bind_runtime_context(
        state["user_id"], state["session_id"], state["run_id"], step_id
    ):
        result["check_results"] = await run_checks(_checks_for_step(state))
    if gaps := failed_checks(result["check_results"]):
        return gaps
    try:
        result["artifact_sha256"] = await asyncio.to_thread(
            staged_artifact_hashes,
            state["user_id"],
            state["session_id"],
            state["run_id"],
            step_id,
        )
    except (WorkspaceChanged, OSError) as exc:
        return f"无法确认交付文件版本：{exc}"
    return ""


async def validate_step(state: WorkflowState, *, max_retries: int) -> dict:
    step_id = state["current_step_id"]
    result = dict((state.get("results") or {}).get(step_id) or {})
    output = str(result.get("output") or "").strip()
    tool_events = result.get("tool_events") or []
    failed_events = [
        event for event in tool_events if event.get("phase") in {"error", "limit"}
    ]
    limit = result.get("cycle_limit")
    error_text = " ".join(
        [limit or output, *[str(event.get("result") or "") for event in failed_events]]
    )
    gaps = ""
    if output and not failed_events and not contains_error_result(error_text):
        gaps = await _check_staged_delivery(state, result)
        if not gaps:
            result["validation"] = "success"
            return {
                "results": {**(state.get("results") or {}), step_id: result},
                "validation_status": "success",
                "last_error": None,
                "updated_at": utc_now(),
            }
        error_text = gaps

    unknown = not gaps and "UNKNOWN_EFFECT:" in error_text
    retryable = (
        not limit and not gaps and not unknown and is_transient_error(error_text)
    )
    kind = "transient" if retryable else "step_failed"
    if gaps:
        kind = "acceptance_failed"
    elif unknown:
        kind = "unknown_effect"
        error_text = (
            f"外部操作结果未知。请先核对外部状态，确认尚未执行后再重试。\n{error_text}"
        )
    elif limit:
        kind = "cycle_limit"
    attempts = int((state.get("attempts") or {}).get(step_id, 0))
    validation = "retry" if retryable and attempts <= max_retries else "recover"
    result["validation"] = validation
    result["status"] = "failed"
    return {
        "results": {**(state.get("results") or {}), step_id: result},
        "validation_status": validation,
        "last_error": {
            "kind": kind,
            "message": error_text[:2000] or "步骤未产生可验证结果。",
            "step_id": step_id,
            "retryable": retryable,
            "unknown_effect": unknown,
        },
        "updated_at": utc_now(),
    }
