"""Session goal gate and a hard per-request agent-cycle circuit breaker."""

import json
import threading
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar

from acceptance import failed_checks, run_checks
from goal_commands import (
    MAX_GOAL_LENGTH,
    GoalDirective,
    prepare_goal_request,
    update_goal,
)
from goal_evaluation import GoalEvaluation, evaluate_goal, final_response
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import HumanMessage, SystemMessage

__all__ = [
    "MAX_AGENT_CYCLES",
    "MAX_GOAL_LENGTH",
    "AgentCircuitOpen",
    "AgentCycleLimitMiddleware",
    "GoalDirective",
    "GoalEvaluation",
    "agent_cycle_budget",
    "cycles_used",
    "evaluate_goal",
    "prepare_goal_request",
    "run_goal_loop",
    "update_goal",
]

MAX_AGENT_CYCLES = 100


class AgentCircuitOpen(RuntimeError):
    """The current request exhausted its model-call budget."""

    def __init__(self):
        super().__init__(
            f"AGENT_CIRCUIT_OPEN: Agent 已达到 {MAX_AGENT_CYCLES} 轮上限，已熔断。"
        )


class _CycleBudget:
    def __init__(self):
        self.count = 0
        self.lock = threading.Lock()

    def reserve(self) -> int:
        with self.lock:
            if self.count >= MAX_AGENT_CYCLES:
                raise AgentCircuitOpen()
            self.count += 1
            return self.count


_BUDGET: ContextVar[_CycleBudget | None] = ContextVar(
    "agent_cycle_budget", default=None
)


@contextmanager
def agent_cycle_budget():
    token = _BUDGET.set(_CycleBudget())
    try:
        yield
    finally:
        _BUDGET.reset(token)


def cycles_used() -> int:
    budget = _BUDGET.get()
    return budget.count if budget else 0


class AgentCycleLimitMiddleware(AgentMiddleware):
    """Stop before model call 101, including calls inside a delegated agent."""

    def _reserve(self) -> None:
        budget = _BUDGET.get()
        if budget is None:
            budget = _CycleBudget()
            _BUDGET.set(budget)
        budget.reserve()

    def wrap_model_call(self, request, handler):
        self._reserve()
        return handler(request)

    async def awrap_model_call(self, request, handler):
        self._reserve()
        return await handler(request)


async def run_goal_loop(
    worker,
    evaluator_model,
    condition: str,
    messages: list,
    storage,
    user_id: str,
    session_id: str,
    *,
    recursion_limit: int,
    context,
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    """Run, judge, and continue one active goal under the shared 100-cycle cap."""
    current = messages
    rounds = 0
    goal = storage.load_goal_state(user_id, session_id) or {}
    checks = goal.get("acceptance_checks") or []

    def fuse() -> str:
        reason = str(AgentCircuitOpen())
        update_goal(storage, user_id, session_id, status="fused", reason=reason)
        return reason

    while True:
        if rounds >= MAX_AGENT_CYCLES:
            return fuse()
        rounds += 1
        try:
            result = await worker.ainvoke(
                {"messages": current},
                config={"recursion_limit": recursion_limit},
                context=context,
            )
        except AgentCircuitOpen:
            return fuse()

        response = final_response(result)
        evidence = result.get("messages", []) if isinstance(result, dict) else []
        if checks:
            results = await run_checks(checks)
            gaps = failed_checks(results)
            if gaps:
                update_goal(
                    storage,
                    user_id,
                    session_id,
                    status="waiting_user",
                    reason=gaps,
                    increment=True,
                    check_results=results,
                )
                return f"Goal 等待重做。\n{gaps}"
            update_goal(
                storage,
                user_id,
                session_id,
                status="active",
                reason="交付验收通过",
                check_results=results,
            )
            evidence = [
                *evidence,
                SystemMessage(
                    content="服务端验收结果\n" + json.dumps(results, ensure_ascii=False)
                ),
            ]
        try:
            verdict = await evaluate_goal(evaluator_model, condition, evidence)
        except Exception as exc:  # noqa: BLE001 - halt continuation if judgement fails
            reason = f"Goal 判断失败：{exc}。已停止本次自动续轮。"
            update_goal(storage, user_id, session_id, status="active", reason=reason)
            return f"{response}\n\n{reason}"

        if verdict.ok:
            update_goal(
                storage,
                user_id,
                session_id,
                status="completed",
                reason=verdict.reason,
                increment=True,
            )
            return response
        if verdict.impossible:
            update_goal(
                storage,
                user_id,
                session_id,
                status="impossible",
                reason=verdict.reason,
                increment=True,
            )
            return f"{response}\n\nGoal 无法完成：{verdict.reason}"

        reason = verdict.reason[:2_000]
        update_goal(
            storage,
            user_id,
            session_id,
            status="active",
            reason=reason,
            increment=True,
        )
        if max(cycles_used(), rounds) >= MAX_AGENT_CYCLES:
            return f"{response}\n\n{fuse()}"
        if on_progress is not None:
            await on_progress(reason)
        history = (
            result.get("messages", current) if isinstance(result, dict) else current
        )
        current = [
            *history,
            HumanMessage(
                content=(
                    "Goal 尚未满足。请根据以下缺口继续执行并提供可核验结果：" + reason
                )
            ),
        ]
