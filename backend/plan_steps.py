"""Plan data and edits to pending steps, independent of model calls and the state graph."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4


@dataclass
class PlanStep:
    id: str
    title: str
    detail: str = ""
    status: str = "pending"  # pending | in_progress | done | failed | skipped
    result: str = ""
    acceptance_checks: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "detail": self.detail,
            "status": self.status,
            "result": self.result,
            "acceptance_checks": self.acceptance_checks,
        }


@dataclass
class Plan:
    objective: str
    steps: list

    def to_dict(self) -> dict:
        return {
            "objective": self.objective,
            "steps": [s.to_dict() for s in self.steps],
        }


@dataclass
class Reflection:
    decision: str = "continue"  # continue | complete | stop
    adjustments: list = field(default_factory=list)
    reason: str = ""


def _resolve_pending_index(plan: Plan, target, title: str):
    if isinstance(target, int) and not isinstance(target, bool):
        if 1 <= target <= len(plan.steps) and plan.steps[target - 1].status in {
            "pending",
            "in_progress",
        }:
            return target - 1
        return None
    if isinstance(target, str) and target.isdigit():
        n = int(target)
        if 1 <= n <= len(plan.steps) and plan.steps[n - 1].status in {
            "pending",
            "in_progress",
        }:
            return n - 1
        return None
    hay = title or str(target or "")
    if hay:
        for idx, s in enumerate(plan.steps):
            if s.status in {"pending", "in_progress"} and (
                hay in s.title or s.title in hay
            ):
                return idx
    return None


def apply_reflection(plan: Plan, reflection: Reflection) -> list:
    """Mutate only still-pending steps and report human-readable change notes."""
    notes: list = []
    for adj in reflection.adjustments or []:
        if not isinstance(adj, dict):
            continue
        action = str(adj.get("action") or "").strip().lower()
        title = str(adj.get("title") or "").strip()
        detail = str(adj.get("detail") or adj.get("description") or "").strip()
        target = adj.get("target_index", adj.get("index", adj.get("step_id")))

        if action == "add":
            new_step = PlanStep(
                id=str(uuid4()),
                title=title or "新增步骤",
                detail=detail,
            )
            plan.steps.append(new_step)
            notes.append("新增子任务：" + new_step.title)
            continue

        idx = _resolve_pending_index(plan, target, title)
        if idx is None:
            continue
        step = plan.steps[idx]
        if action in {"modify", "update", "change"}:
            if title:
                step.title = title
            if detail:
                step.detail = detail
            notes.append("调整子任务：" + step.title)
        elif action in {"remove", "delete", "drop"} and not step.acceptance_checks:
            plan.steps.pop(idx)
            notes.append("移除子任务：" + step.title)
    return notes
