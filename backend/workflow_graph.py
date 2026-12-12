"""Durable LangGraph orchestration for plan-and-execute tasks."""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import Awaitable, Callable

import plan_execute
from acceptance import check_instructions, failed_checks, run_checks
from agent_state import (
    consume_tool_events,
    merge_rag_traces,
    reset_tool_call_guards,
    set_conversation_history,
)
from goal_mode import AgentCircuitOpen
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from runtime_context import bind_runtime_context
from settings import PLAN_EXECUTE_MAX_STEPS, WORKFLOW_MAX_RETRIES
from tool_result import contains_error_result
from workflow_state import FLOW_VERSION, WorkflowState, utc_now
from workspace_transaction import (
    WorkspaceChanged,
    allow_reconciled_retry,
    begin_step_transaction,
    commit_step_transaction,
    rollback_step_transaction,
    staged_artifact_hashes,
)

StepExecutor = Callable[[str], Awaitable[dict]]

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
_RETRY_BACKOFF_SECONDS = (1.0, 2.0, 4.0, 8.0)
_RETRY_JITTER_RATIO = 0.25


def _is_transient_error(error_text: str) -> bool:
    lowered = error_text.lower()
    return any(marker in lowered for marker in _TRANSIENT_MARKERS) or bool(
        _TRANSIENT_HTTP_STATUS.search(lowered)
    )


def _retry_delay_seconds(attempts: int) -> float:
    """Return 1/2/4/8 second backoff plus up to 25% positive jitter."""
    index = max(0, min(attempts - 1, len(_RETRY_BACKOFF_SECONDS) - 1))
    base = _RETRY_BACKOFF_SECONDS[index]
    return base + random.uniform(0.0, base * _RETRY_JITTER_RATIO)


async def _sleep_retry(delay: float) -> None:
    await asyncio.sleep(delay)


def _plan_from_state(state: WorkflowState) -> plan_execute.Plan:
    steps = state.get("steps") or {}
    return plan_execute.Plan(
        objective=state.get("objective") or state.get("request") or "",
        steps=[
            # A checkpoint patch can reuse a public step, including its display-only results.
            plan_execute.PlanStep(**{key: value for key, value in steps[step_id].items() if key != "check_results"})
            for step_id in state.get("step_order") or []
            if step_id in steps
        ],
    )


def _plan_update(plan: plan_execute.Plan) -> dict:
    return {
        "objective": plan.objective,
        "steps": {step.id: step.to_dict() for step in plan.steps},
        "step_order": [step.id for step in plan.steps],
        "updated_at": utc_now(),
    }


def _current_step(state: WorkflowState) -> dict:
    step_id = state.get("current_step_id")
    step = (state.get("steps") or {}).get(step_id or "")
    if not step_id or not step:
        raise RuntimeError("Workflow has no current step.")
    return step


async def _init_run(state: WorkflowState) -> dict:
    if int(state.get("flow_version", FLOW_VERSION)) != FLOW_VERSION:
        raise RuntimeError("Unsupported workflow checkpoint version.")
    return {
        "flow_version": FLOW_VERSION,
        "run_status": "planning",
        "updated_at": utc_now(),
    }


async def _plan(state: WorkflowState) -> dict:
    from resource_context import build_resource_context

    with bind_runtime_context(state["user_id"], state["session_id"]):
        resources = await build_resource_context(
            [], state.get("request") or "", state["user_id"], state["session_id"]
        )
    plan = await plan_execute.generate_plan(
        (state.get("request") or "") + check_instructions(state.get("acceptance_checks") or []),
        max_steps=PLAN_EXECUTE_MAX_STEPS,
        history=[
            {"type": "system", "content": str(message.content)} for message in resources
        ] + (state.get("history") or []),
    )
    for check in state.get("acceptance_checks") or []:
        target = check.get("path") or check["command"]
        owner = next(
            (s for s in reversed(plan.steps) if target in s.title or target in s.detail),
            plan.steps[-1],
        )
        if check not in owner.acceptance_checks:
            owner.acceptance_checks.append(check)
    return {
        **_plan_update(plan),
        "run_status": "running",
        "last_error": None,
    }


async def _select_step(state: WorkflowState) -> dict:
    steps = state.get("steps") or {}
    current = next(
        (
            step_id
            for step_id in state.get("step_order") or []
            if steps.get(step_id, {}).get("status") == "pending"
        ),
        None,
    )
    return {
        "current_step_id": current,
        "run_status": "running" if current else state.get("run_status", "running"),
        "updated_at": utc_now(),
    }


def _after_select(state: WorkflowState) -> str:
    return "begin_step_transaction" if state.get("current_step_id") else "finalize_success"


async def _begin_step(state: WorkflowState) -> dict:
    step = dict(_current_step(state))
    step_id = step["id"]
    transaction = await asyncio.to_thread(
        begin_step_transaction,
        state["user_id"],
        state["session_id"],
        state["run_id"],
        step_id,
        previous_step_id=state.get("last_committed_step_id"),
    )
    step["status"] = "in_progress"
    steps = dict(state.get("steps") or {})
    steps[step_id] = step
    return {
        "steps": steps,
        "workspace_snapshot_id": transaction.get("snapshot_id"),
        "validation_status": "",
        "recovery_action": "",
        "updated_at": utc_now(),
    }


def _build_instruction(state: WorkflowState) -> str:
    plan = _plan_from_state(state)
    step_id = state["current_step_id"]
    index = state.get("step_order", []).index(step_id)
    step = next(item for item in plan.steps if item.id == step_id)
    instruction = plan_execute.build_step_instruction(plan, step, index + 1, len(plan.steps))
    previous = (state.get("results") or {}).get(step_id, {}).get("check_results") or []
    gaps = failed_checks(previous)
    return instruction + (f"\n\n上次验收需要修复\n{gaps}" if gaps else "")


def _checkpoint_cycle_limit(execute_step: StepExecutor) -> StepExecutor:
    """End the whole agent call before recording the budget stop in the graph."""
    async def execute(instruction: str) -> dict:
        try:
            return await execute_step(instruction)
        except AgentCircuitOpen as exc:
            # Let the recovery gate handle the stop. A propagated exception alone
            # leaves the task listed as running and drops this attempt's usage.
            return {
                "cycle_limit": str(exc),
                "tool_events": consume_tool_events(),
            }

    return execute


def _make_execute_node(execute_step: StepExecutor):
    async def _execute(state: WorkflowState) -> dict:
        step_id = state["current_step_id"]
        attempts = dict(state.get("attempts") or {})
        attempts[step_id] = int(attempts.get(step_id, 0)) + 1
        with bind_runtime_context(
            state["user_id"],
            state["session_id"],
            state["run_id"],
            step_id,
        ):
            # 把本轮之前积累的会话历史注入到步骤执行器里，否则每一步都以
            # 空白上下文执行，跨轮次的地点/选择等信息会全部丢失。
            set_conversation_history(state.get("history") or [])
            reset_tool_call_guards()
            try:
                execution = await execute_step(_build_instruction(state))
            except AgentCircuitOpen:
                raise
            except Exception as exc:  # noqa: BLE001 - normalize executor failures for retry classification
                # Infrastructure failures may surface as exceptions instead of
                # serializable tool results. Convert them into normal workflow
                # evidence so the transient-error policy can classify/retry them.
                message = str(exc) or type(exc).__name__
                execution = {
                    "response": f"TOOL_ERROR: {message}",
                    "tool_events": [
                        *consume_tool_events(),
                        {"phase": "error", "result": message},
                    ],
                    "rag_trace": None,
                }
        results = dict(state.get("results") or {})
        results[step_id] = {
            "step_id": step_id,
            "output": str(execution.get("response") or ""),
            "status": "executed",
            "tool_events": list(execution.get("tool_events") or []),
            "rag_trace": execution.get("rag_trace"),
        }
        if execution.get("cycle_limit"):
            results[step_id]["cycle_limit"] = execution["cycle_limit"]
        return {
            "attempts": attempts,
            "results": results,
            "rag_trace": merge_rag_traces(state.get("rag_trace"), execution.get("rag_trace")),
            "updated_at": utc_now(),
        }

    return _execute


async def _validate_step(state: WorkflowState) -> dict:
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
    has_error = (
        not output
        or bool(failed_events)
        or contains_error_result(error_text)
    )
    gaps = ""
    if not has_error:
        # Later changes must preserve earlier deliverables before publishing a new version.
        applicable = [
            check for step in (state.get("steps") or {}).values()
            if step["id"] == step_id or step.get("status") == "done"
            for check in step.get("acceptance_checks") or []
        ]
        checks = [check for check in state.get("acceptance_checks") or [] if check in applicable]
        with bind_runtime_context(state["user_id"], state["session_id"], state["run_id"], step_id):
            result["check_results"] = await run_checks(checks)
        gaps = failed_checks(result["check_results"])
        if not gaps:
            try:
                result["artifact_sha256"] = await asyncio.to_thread(
                    staged_artifact_hashes, state["user_id"], state["session_id"], state["run_id"], step_id
                )
            except (WorkspaceChanged, OSError) as exc:
                gaps = f"无法确认交付文件版本：{exc}"
        if gaps:
            has_error = True
            error_text = gaps
    if not has_error:
        result["validation"] = "success"
        results = dict(state.get("results") or {})
        results[step_id] = result
        return {
            "results": results,
            "validation_status": "success",
            "last_error": None,
            "updated_at": utc_now(),
        }

    unknown = not gaps and "UNKNOWN_EFFECT:" in error_text
    retryable = not limit and not gaps and not unknown and _is_transient_error(error_text)
    kind = "transient" if retryable else "step_failed"
    if gaps:
        kind = "acceptance_failed"
    elif unknown:
        kind = "unknown_effect"
        error_text = f"外部操作结果未知。请先核对外部状态，确认尚未执行后再重试。\n{error_text}"
    elif limit:
        kind = "cycle_limit"
    attempts = int((state.get("attempts") or {}).get(step_id, 0))
    validation = "retry" if retryable and attempts <= WORKFLOW_MAX_RETRIES else "recover"
    result["validation"] = validation
    result["status"] = "failed"
    results = dict(state.get("results") or {})
    results[step_id] = result
    return {
        "results": results,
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


def _after_validate(state: WorkflowState) -> str:
    return {
        "success": "commit_step",
        "retry": "retry_step",
    }.get(state.get("validation_status", ""), "compensate")


async def _retry_step(state: WorkflowState) -> dict:
    step_id = state["current_step_id"]
    attempts = int((state.get("attempts") or {}).get(step_id, 1))
    await _sleep_retry(_retry_delay_seconds(attempts))
    return {
        "run_status": "running",
        "validation_status": "",
        "updated_at": utc_now(),
    }


async def _commit_step(state: WorkflowState) -> dict:
    step_id = state["current_step_id"]
    result = dict((state.get("results") or {}).get(step_id) or {})
    try:
        receipt = await asyncio.to_thread(
            commit_step_transaction,
            state["user_id"],
            state["session_id"],
            state["run_id"],
            step_id,
            expected=result.get("artifact_sha256"),
        )
    except WorkspaceChanged as exc:
        result.update(status="failed", validation="recover")
        result["check_results"] = [
            *result.get("check_results", []),
            {"kind": "artifact_integrity", "label": "发布文件与验收版本一致",
             "passed": False, "detail": str(exc)},
        ]
        return {
            "results": {**state["results"], step_id: result},
            "validation_status": "recover",
            "last_error": {
                "kind": "artifact_mismatch", "message": str(exc),
                "step_id": step_id, "retryable": False,
            },
            "updated_at": utc_now(),
        }
    steps = dict(state.get("steps") or {})
    step = dict(steps[step_id])
    step["status"] = "done"
    step["result"] = str(result.get("output") or "")
    steps[step_id] = step
    result.update({"status": "committed", "completed_at": utc_now()})
    results = dict(state.get("results") or {})
    results[step_id] = result
    receipts = dict(state.get("effect_receipts") or {})
    receipts[receipt["operation_key"]] = receipt
    prior = state.get("final_response", "").rstrip()
    block = f"### {step['title']}\n{step['result']}".strip()
    return {
        "steps": steps,
        "results": results,
        "effect_receipts": receipts,
        "last_committed_step_id": step_id,
        "final_response": f"{prior}\n\n{block}".strip(),
        "updated_at": utc_now(),
    }


async def _reflect(state: WorkflowState) -> dict:
    plan = _plan_from_state(state)
    last = str((state.get("results") or {}).get(state["current_step_id"], {}).get("output") or "")
    try:
        reflection = await plan_execute.reflect(plan, last)
        notes = plan_execute.apply_reflection(plan, reflection)
        if reflection.decision == "complete" and any(
            step.acceptance_checks and step.status == "pending" for step in plan.steps
        ):
            reflection.decision = "continue"
            reflection.reason = "仍有待执行的验收条件。"
        return {
            **_plan_update(plan),
            "reflection_decision": reflection.decision,
            "reflection_reason": reflection.reason,
            "reflection_notes": notes,
            "current_step_id": None,
        }
    except Exception as exc:  # noqa: BLE001 - reflection failure must not stop the workflow
        return {
            "reflection_decision": "continue",
            "reflection_reason": f"反省失败，沿用原计划：{exc}",
            "reflection_notes": [],
            "current_step_id": None,
            "updated_at": utc_now(),
        }


def _after_reflect(state: WorkflowState) -> str:
    decision = state.get("reflection_decision", "continue")
    if decision == "complete":
        return "finalize_success"
    if decision == "stop":
        return "finalize_failed"
    return "select_step"


async def _compensate(state: WorkflowState) -> dict:
    step_id = state["current_step_id"]
    receipt = await asyncio.to_thread(
        rollback_step_transaction,
        state["user_id"],
        state["session_id"],
        state["run_id"],
        step_id,
    )
    steps = dict(state.get("steps") or {})
    step = dict(steps[step_id])
    step["status"] = "failed"
    step["result"] = (state.get("last_error") or {}).get("message", "")
    steps[step_id] = step
    receipts = dict(state.get("effect_receipts") or {})
    receipts[receipt["operation_key"]] = receipt
    return {
        "steps": steps,
        "effect_receipts": receipts,
        "run_status": "waiting_user",
        "updated_at": utc_now(),
    }


async def _recovery_gate(state: WorkflowState) -> dict:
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
            state["user_id"], state["session_id"], state["run_id"], step_id, payload["checkpoint_id"],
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
    if not _current_step(state).get("acceptance_checks"):
        actions.insert(2, "skip")
    return actions


def _after_recovery(state: WorkflowState) -> str:
    action = state.get("recovery_action", "retry")
    if action == "abort":
        return "finalize_failed"
    if action == "skip":
        return "select_step"
    return "begin_step_transaction"


async def _finalize_success(state: WorkflowState) -> dict:
    response = state.get("final_response", "").strip() or "任务已完成。"
    return {
        "run_status": "completed",
        "current_step_id": None,
        "last_error": None,
        "final_response": response,
        "updated_at": utc_now(),
    }


async def _finalize_failed(state: WorkflowState) -> dict:
    response = state.get("final_response", "").strip()
    reason = (state.get("last_error") or {}).get("message") or state.get("reflection_reason") or "任务已终止。"
    if reason and reason not in response:
        response = f"{response}\n\n任务未完成：{reason}".strip()
    return {
        "run_status": "failed",
        "current_step_id": None,
        "final_response": response,
        "updated_at": utc_now(),
    }


def build_workflow_graph(checkpointer, execute_step: StepExecutor):
    from run_metrics import measured_node

    builder = StateGraph(WorkflowState)
    for name, node in (
        ("init_run", _init_run), ("plan", _plan), ("select_step", _select_step),
        ("begin_step_transaction", _begin_step),
        ("execute_agent", _make_execute_node(_checkpoint_cycle_limit(execute_step))),
        ("validate_step", _validate_step), ("retry_step", _retry_step),
        ("commit_step", _commit_step), ("reflect", _reflect), ("compensate", _compensate),
        ("recovery_gate", _recovery_gate), ("finalize_success", _finalize_success),
        ("finalize_failed", _finalize_failed),
    ):
        builder.add_node(name, measured_node(name, node))

    builder.add_edge(START, "init_run")
    builder.add_edge("init_run", "plan")
    builder.add_edge("plan", "select_step")
    builder.add_conditional_edges("select_step", _after_select)
    builder.add_edge("begin_step_transaction", "execute_agent")
    builder.add_edge("execute_agent", "validate_step")
    builder.add_conditional_edges("validate_step", _after_validate)
    builder.add_edge("retry_step", "execute_agent")
    builder.add_conditional_edges(
        "commit_step",
        lambda state: "compensate" if state["validation_status"] == "recover" else "reflect",
    )
    builder.add_conditional_edges("reflect", _after_reflect)
    builder.add_edge("compensate", "recovery_gate")
    builder.add_conditional_edges("recovery_gate", _after_recovery)
    builder.add_edge("finalize_success", END)
    builder.add_edge("finalize_failed", END)
    return builder.compile(checkpointer=checkpointer)
