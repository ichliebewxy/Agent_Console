"""Call planner and reflector models and normalize their structured responses.

The graph and existing clients import the planning API here. Routing, prompt
rendering and plan edits can also be used independently of the model clients.
"""

from __future__ import annotations

import asyncio
import json
import re
from uuid import uuid4

from chat_models import build_chat_model
from plan_prompts import (
    PLAN_PROMPT,
    REFLECT_PROMPT,
    build_step_instruction,
    prior_results_text,
)
from plan_prompts import format_history as _format_history
from plan_routing import is_multi_step_task
from plan_steps import Plan, PlanStep, Reflection, apply_reflection
from settings import PLAN_EXECUTE_MAX_STEPS, PLAN_EXECUTE_RESULT_MAX_CHARS

__all__ = [
    "Plan",
    "PlanStep",
    "Reflection",
    "apply_reflection",
    "build_step_instruction",
    "capability_hint",
    "generate_plan",
    "is_multi_step_task",
    "prior_results_text",
    "reflect",
    "set_runtime_tools",
]

_MARKDOWN_FENCE = "```"
_PLANNER = None
_REFLECTOR = None
_RUNTIME_TOOLS: tuple[str, ...] = ()


def set_runtime_tools(tools) -> None:
    """Expose the registered names, never untrusted server instructions or secrets."""
    global _RUNTIME_TOOLS
    _RUNTIME_TOOLS = tuple(
        sorted({tool.name for tool in tools if re.fullmatch(r"[\w.-]+", tool.name)})
    )


def capability_hint() -> str:
    names = _RUNTIME_TOOLS
    if not names:
        return ""
    shown = ", ".join(names[:80])
    tail = "（仅列前 80 个）" if len(names) > 80 else ""
    return (
        f"执行器已注册的工具{tail}：{shown}。工具注册不代表用户授权或服务可用。"
        "按会话权限与可见技能规划，不假设未列出的服务可用。缺少依赖时说明替代方案或需确认的信息。"
    )


def _get_planner():
    global _PLANNER
    if _PLANNER is None:
        _PLANNER = build_chat_model(temperature=0.2)
    return _PLANNER


def _get_reflector():
    global _REFLECTOR
    if _REFLECTOR is None:
        _REFLECTOR = build_chat_model(temperature=0.0)
    return _REFLECTOR


def _call_model(model, prompt: str) -> str:
    message = model.invoke(prompt)
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content or "")


def _extract_json_object(text: str):
    """Parse the first JSON object/array found in free-form model output."""
    if not text:
        return {}
    cleaned = text.strip()
    cleaned = cleaned.replace(_MARKDOWN_FENCE + "json", "").replace(_MARKDOWN_FENCE, "")
    try:
        return json.loads(cleaned)
    except (ValueError, RecursionError):
        pass

    starts = [i for i in (cleaned.find("{"), cleaned.find("[")) if i != -1]
    if not starts:
        return {}
    start = min(starts)
    for end in range(len(cleaned), start, -1):
        candidate = cleaned[start:end]
        try:
            return json.loads(candidate)
        except (ValueError, RecursionError):
            continue
    return {}


def _normalize_decision(value: str) -> str:
    if value in {"done", "finish", "finished", "end", "success", "succeed"}:
        return "complete"
    if value in {"blocked", "block", "halt", "fail", "failed", "abort"}:
        return "stop"
    return "continue"


async def generate_plan(
    task: str,
    max_steps: int | None = None,
    history: list | None = None,
) -> Plan:
    """Ask the planner model once to split the task into ordered sub-tasks."""
    limit = max_steps or PLAN_EXECUTE_MAX_STEPS
    planner = _get_planner()
    prompt = PLAN_PROMPT.format(
        task=task,
        max_steps=limit,
        history=_format_history(history),
    )
    if hint := capability_hint():
        prompt = hint + "\n\n" + prompt
    raw = await asyncio.to_thread(_call_model, planner, prompt)
    data = _extract_json_object(raw)

    if isinstance(data, list):
        objective = task
        items = data
    elif isinstance(data, dict):
        objective = str(data.get("objective") or data.get("goal") or "").strip() or task
        steps_raw = data.get("steps")
        if isinstance(steps_raw, list):
            items = steps_raw
        elif isinstance(steps_raw, dict):
            items = steps_raw.get("steps") or []
        elif data.get("title") or data.get("detail"):
            items = [data]
        else:
            items = []
    else:
        items = []

    steps: list[PlanStep] = []
    for item in items[:limit]:
        if isinstance(item, str):
            title, detail = item.strip(), ""
        elif isinstance(item, dict):
            title = str(item.get("title") or item.get("name") or "").strip()
            detail = str(
                item.get("detail") or item.get("description") or item.get("do") or ""
            ).strip()
        else:
            continue
        if not title:
            continue
        steps.append(PlanStep(id=str(uuid4()), title=title, detail=detail))

    if not steps:
        steps = [PlanStep(id=str(uuid4()), title="完成用户任务", detail=task)]
    return Plan(objective=objective, steps=steps)


async def reflect(plan: Plan, last_result: str) -> Reflection:
    """Ask the reflector to decide next action and possibly adjust the plan."""
    reflector = _get_reflector()
    plan_payload = json.dumps(plan.to_dict(), ensure_ascii=False)
    prompt = REFLECT_PROMPT.format(
        objective=plan.objective,
        plan=plan_payload,
        last_result=(last_result or "")[:PLAN_EXECUTE_RESULT_MAX_CHARS],
    )
    raw = await asyncio.to_thread(_call_model, reflector, prompt)
    data = _extract_json_object(raw)
    if not isinstance(data, dict):
        data = {}

    decision = str(data.get("decision") or "continue").strip().lower()
    if decision not in {"continue", "complete", "stop"}:
        decision = _normalize_decision(decision)

    adjustments = data.get("adjustments") or []
    if isinstance(adjustments, dict):
        adjustments = [adjustments]
    if not isinstance(adjustments, list):
        adjustments = []

    reason = str(data.get("reason") or "").strip()
    return Reflection(decision=decision, adjustments=adjustments, reason=reason)
