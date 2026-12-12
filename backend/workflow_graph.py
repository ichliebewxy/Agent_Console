"""Wire LangGraph transitions, transaction boundaries and the retry schedule.

Node names are part of the checkpoint and streaming contract. Execution and
validation use the current runtime configuration when each step is invoked.
"""

from __future__ import annotations

import asyncio
import random

import plan_execute
from acceptance import failed_checks
from langgraph.graph import END, START, StateGraph
from settings import WORKFLOW_MAX_RETRIES
from workflow_effects import (
    commit_rejected,
    current_step,
    step_committed,
    step_compensated,
    step_started,
)
from workflow_execution import (
    StepExecutor,
    checkpoint_cycle_limit,
    execute_attempt,
    plan_from_state,
    plan_task,
    reflect,
    select_step,
)
from workflow_recovery import (
    finalize_failed,
    finalize_success,
    init_run,
    recovery_actions,
    recovery_gate,
)
from workflow_state import WorkflowState, utc_now
from workflow_validation import is_transient_error as _is_transient_error
from workflow_validation import validate_step
from workspace_transaction import (
    begin_step_transaction,
    commit_step_transaction,
    rollback_step_transaction,
)
from workspace_versions import WorkspaceChanged

__all__ = [
    "StepExecutor",
    "_is_transient_error",
    "build_workflow_graph",
    "recovery_actions",
]

_RETRY_BACKOFF_SECONDS = (1.0, 2.0, 4.0, 8.0)
_RETRY_JITTER_RATIO = 0.25


def _retry_delay_seconds(attempts: int) -> float:
    """Return 1/2/4/8 second backoff plus up to 25% positive jitter."""
    index = max(0, min(attempts - 1, len(_RETRY_BACKOFF_SECONDS) - 1))
    base = _RETRY_BACKOFF_SECONDS[index]
    return base + random.uniform(0.0, base * _RETRY_JITTER_RATIO)


async def _sleep_retry(delay: float) -> None:
    await asyncio.sleep(delay)


def _after_select(state: WorkflowState) -> str:
    return (
        "begin_step_transaction" if state.get("current_step_id") else "finalize_success"
    )


async def _begin_step(state: WorkflowState) -> dict:
    step = current_step(state)
    step_id = step["id"]
    transaction = await asyncio.to_thread(
        begin_step_transaction,
        state["user_id"],
        state["session_id"],
        state["run_id"],
        step_id,
        previous_step_id=state.get("last_committed_step_id"),
    )
    return step_started(state, step, transaction)


def _build_instruction(state: WorkflowState) -> str:
    plan = plan_from_state(state)
    step_id = state["current_step_id"]
    index = state.get("step_order", []).index(step_id)
    step = next(item for item in plan.steps if item.id == step_id)
    instruction = plan_execute.build_step_instruction(
        plan, step, index + 1, len(plan.steps)
    )
    previous = (state.get("results") or {}).get(step_id, {}).get("check_results") or []
    gaps = failed_checks(previous)
    return instruction + (f"\n\n上次验收需要修复\n{gaps}" if gaps else "")


def _make_execute_node(execute_step: StepExecutor):
    async def execute(state: WorkflowState) -> dict:
        return await execute_attempt(state, execute_step, _build_instruction)

    return execute


async def _validate_step(state: WorkflowState) -> dict:
    return await validate_step(state, max_retries=WORKFLOW_MAX_RETRIES)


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
    result = (state.get("results") or {}).get(step_id) or {}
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
        return commit_rejected(state, str(exc))
    return step_committed(state, receipt)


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
    return step_compensated(state, receipt)


def _after_recovery(state: WorkflowState) -> str:
    action = state.get("recovery_action", "retry")
    if action == "abort":
        return "finalize_failed"
    if action == "skip":
        return "select_step"
    return "begin_step_transaction"


def build_workflow_graph(checkpointer, execute_step: StepExecutor):
    from run_metrics import measured_node

    builder = StateGraph(WorkflowState)
    for name, node in (
        ("init_run", init_run),
        ("plan", plan_task),
        ("select_step", select_step),
        ("begin_step_transaction", _begin_step),
        ("execute_agent", _make_execute_node(checkpoint_cycle_limit(execute_step))),
        ("validate_step", _validate_step),
        ("retry_step", _retry_step),
        ("commit_step", _commit_step),
        ("reflect", reflect),
        ("compensate", _compensate),
        ("recovery_gate", recovery_gate),
        ("finalize_success", finalize_success),
        ("finalize_failed", finalize_failed),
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
        lambda state: (
            "compensate" if state["validation_status"] == "recover" else "reflect"
        ),
    )
    builder.add_conditional_edges("reflect", _after_reflect)
    builder.add_edge("compensate", "recovery_gate")
    builder.add_conditional_edges("recovery_gate", _after_recovery)
    builder.add_edge("finalize_success", END)
    builder.add_edge("finalize_failed", END)
    return builder.compile(checkpointer=checkpointer)
