"""Plan, select and run a step in its bound session, then reflect on the result."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import plan_execute
from acceptance import check_instructions
from agent_state import (
    consume_tool_events,
    merge_rag_traces,
    reset_tool_call_guards,
    set_conversation_history,
)
from goal_mode import AgentCircuitOpen
from runtime_context import bind_runtime_context
from settings import PLAN_EXECUTE_MAX_STEPS
from workflow_state import WorkflowState, utc_now

StepExecutor = Callable[[str], Awaitable[dict]]


def plan_from_state(state: WorkflowState) -> plan_execute.Plan:
    steps = state.get("steps") or {}
    return plan_execute.Plan(
        objective=state.get("objective") or state.get("request") or "",
        steps=[
            # A checkpoint patch can reuse a public step, including its display-only results.
            plan_execute.PlanStep(
                **{
                    key: value
                    for key, value in steps[step_id].items()
                    if key != "check_results"
                }
            )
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


async def plan_task(state: WorkflowState) -> dict:
    from resource_context import build_resource_context

    with bind_runtime_context(state["user_id"], state["session_id"]):
        resources = await build_resource_context(
            [], state.get("request") or "", state["user_id"], state["session_id"]
        )
    plan = await plan_execute.generate_plan(
        (state.get("request") or "")
        + check_instructions(state.get("acceptance_checks") or []),
        max_steps=PLAN_EXECUTE_MAX_STEPS,
        history=[
            {"type": "system", "content": str(message.content)} for message in resources
        ]
        + (state.get("history") or []),
    )
    for check in state.get("acceptance_checks") or []:
        target = check.get("path") or check["command"]
        owner = next(
            (
                s
                for s in reversed(plan.steps)
                if target in s.title or target in s.detail
            ),
            plan.steps[-1],
        )
        if check not in owner.acceptance_checks:
            owner.acceptance_checks.append(check)
    return {
        **_plan_update(plan),
        "run_status": "running",
        "last_error": None,
    }


async def select_step(state: WorkflowState) -> dict:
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


def checkpoint_cycle_limit(execute_step: StepExecutor) -> StepExecutor:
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


async def execute_attempt(
    state: WorkflowState,
    execute_step: StepExecutor,
    instruction: Callable[[WorkflowState], str],
) -> dict:
    """Run one attempt and preserve tool evidence even if the executor fails."""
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
            execution = await execute_step(instruction(state))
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
        "rag_trace": merge_rag_traces(
            state.get("rag_trace"), execution.get("rag_trace")
        ),
        "updated_at": utc_now(),
    }


async def reflect(state: WorkflowState) -> dict:
    plan = plan_from_state(state)
    last = str(
        (state.get("results") or {}).get(state["current_step_id"], {}).get("output")
        or ""
    )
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
