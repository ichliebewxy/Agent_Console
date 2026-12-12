"""Parse goal commands and store the per-session condition, checks and progress."""

from dataclasses import dataclass, field
from uuid import uuid4

from acceptance import check_instructions, request_checks

MAX_GOAL_LENGTH = 4_000
_CLEAR_COMMANDS = {"clear", "stop", "off", "reset", "none", "cancel"}


@dataclass(frozen=True)
class GoalDirective:
    action: str
    prompt: str
    condition: str = ""
    response: str = ""
    checks: list[dict] = field(default_factory=list)


def prepare_goal_request(
    text: str,
    storage,
    user_id: str,
    session_id: str,
    acceptance_checks: list[dict] | None = None,
) -> GoalDirective:
    stripped = text.strip()
    if stripped.lower() == "/goal":
        state = storage.load_goal_state(user_id, session_id)
        if not state:
            return GoalDirective("status", "", response="当前会话没有 Goal。")
        return GoalDirective(
            "status",
            "",
            response=(
                f"Goal：{state['condition']}\n"
                f"状态：{state.get('status', 'active')}\n"
                f"已判断：{state.get('iterations', 0)} 次\n"
                f"最近原因：{state.get('last_reason') or '无'}"
            ),
        )
    state = storage.load_goal_state(user_id, session_id)
    retry = stripped.lower().split()
    if retry[:2] == ["/goal", "retry"] and len(retry) <= 3:
        if (
            not state
            or state.get("status") != "waiting_user"
            or (len(retry) == 3 and retry[2] != state.get("goal_id"))
        ):
            return GoalDirective(
                "status", "", response="该 Goal 已更新，当前没有可重做的这次验收。"
            )
        checks = state.get("acceptance_checks") or []
        prompt = (
            f"{state['condition']}\n上次验收需要修复\n{state.get('last_reason', '')}"
        )
        return GoalDirective(
            "run",
            prompt + check_instructions(checks),
            state["condition"],
            checks=checks,
        )
    if stripped.lower().startswith("/goal "):
        condition = stripped[6:].strip()
        if condition.lower() in _CLEAR_COMMANDS:
            storage.save_goal_state(user_id, session_id, None)
            return GoalDirective("clear", "", response="已清除当前会话的 Goal。")
        if not condition or len(condition) > MAX_GOAL_LENGTH:
            return GoalDirective(
                "invalid", "", response=f"Goal 条件须为 1–{MAX_GOAL_LENGTH} 个字符。"
            )
        checks = request_checks(condition, acceptance_checks)
        storage.save_goal_state(
            user_id,
            session_id,
            {
                "condition": condition,
                "goal_id": uuid4().hex,
                "acceptance_checks": checks,
                "status": "active",
                "iterations": 0,
                "last_reason": "",
            },
        )
        return GoalDirective(
            "run", condition + check_instructions(checks), condition, checks=checks
        )
    if state and state.get("status") in {"active", "waiting_user"}:
        condition = str(state.get("condition") or "")
        checks = list(state.get("acceptance_checks") or [])
        for check in request_checks(text, acceptance_checks):
            if check not in checks:
                checks.append(check)
        if checks and (
            not state.get("goal_id") or checks != (state.get("acceptance_checks") or [])
        ):
            storage.save_goal_state(
                user_id,
                session_id,
                {
                    **state,
                    "goal_id": state.get("goal_id") or uuid4().hex,
                    "acceptance_checks": checks,
                },
            )
        prompt = f"{text}\n\n当前 Goal 完成条件：{condition}" + check_instructions(
            checks
        )
        return GoalDirective("run", prompt, condition, checks=checks)
    checks = request_checks(text, acceptance_checks)
    return GoalDirective("normal", text + check_instructions(checks), checks=checks)


def update_goal(
    storage,
    user_id: str,
    session_id: str,
    *,
    status: str,
    reason: str,
    increment: bool = False,
    check_results: list[dict] | None = None,
) -> dict | None:
    state = storage.load_goal_state(user_id, session_id)
    if not state:
        return None
    updated = {
        **state,
        "status": status,
        "last_reason": reason[:2_000],
        "iterations": int(state.get("iterations", 0)) + int(increment),
    }
    if check_results is not None:
        updated["check_results"] = check_results
    storage.save_goal_state(user_id, session_id, updated)
    return updated
