"""Convert LangGraph snapshots into public API representations and guard fork edits."""

from typing import Any

from workflow_state import public_workflow_state


def checkpoint_id_of(config: dict | None) -> str | None:
    return ((config or {}).get("configurable") or {}).get("checkpoint_id")


def serialize_snapshot(snapshot) -> dict[str, Any]:
    values = dict(snapshot.values or {})
    interrupts = []
    task_errors = []
    for task in snapshot.tasks or ():
        interrupts.extend(
            getattr(item, "value", item)
            for item in (getattr(task, "interrupts", None) or ())
        )
        if getattr(task, "error", None):
            task_errors.append(str(task.error))
    public = public_workflow_state(values)
    public.update(
        {
            "checkpoint_id": checkpoint_id_of(snapshot.config),
            "parent_checkpoint_id": checkpoint_id_of(snapshot.parent_config),
            "created_at": snapshot.created_at or public.get("created_at", ""),
            "next": list(snapshot.next or ()),
            "interrupts": interrupts,
            "task_errors": task_errors,
            "metadata": dict(snapshot.metadata or {}),
        }
    )
    if interrupts and public.get("run_status") != "completed":
        public["run_status"] = "waiting_user"
    return public


def compact_snapshot(state: dict) -> dict:
    """History lists need only navigation fields and the current step title."""
    step_id = state["current_step_id"] or state["last_committed_step_id"]
    step = next((s for s in state["steps"] if s["id"] == step_id), {})
    return {
        **{
            key: state[key]
            for key in ("checkpoint_id", "created_at", "next", "run_status")
        },
        "step_title": step.get("title", ""),
        "sequence": state["metadata"].get("step"),
    }


def validate_fork_patch(source: dict, patch: dict) -> dict:
    # Allow editing the task, never the server's evidence of a committed write.
    updates = {
        key: patch[key] for key in ("objective", "final_response") if key in patch
    }
    if any(not isinstance(value, str) for value in updates.values()):
        raise ValueError("目标和回复必须为文本。")
    if "steps" in patch:
        if not isinstance(patch["steps"], dict):
            raise ValueError("步骤更新需要按步骤 ID 提交。")
        steps = dict(source.get("steps") or {})
        for step_id, change in patch["steps"].items():
            if not isinstance(change, dict) or step_id not in steps:
                raise ValueError("无效的步骤更新。")
            edits = {key: change[key] for key in ("title", "detail") if key in change}
            if any(not isinstance(value, str) for value in edits.values()):
                raise ValueError("步骤标题与详情必须为文本。")
            if steps[step_id]["status"] != "done":
                steps[step_id] = {**steps[step_id], **edits}
        updates["steps"] = steps
    return updates
