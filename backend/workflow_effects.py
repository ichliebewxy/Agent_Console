"""Translate workspace transaction outcomes into checkpoint updates.

These functions only return patches. The graph performs the filesystem calls
and passes the receipts here after each operation has finished.
"""

from workflow_state import WorkflowState, utc_now


def current_step(state: WorkflowState) -> dict:
    step_id = state.get("current_step_id")
    step = (state.get("steps") or {}).get(step_id or "")
    if not step_id or not step:
        raise RuntimeError("Workflow has no current step.")
    return step


def step_started(state: WorkflowState, step: dict, transaction: dict) -> dict:
    step_id = step["id"]
    step = dict(step)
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


def commit_rejected(state: WorkflowState, reason: str) -> dict:
    step_id = state["current_step_id"]
    result = dict((state.get("results") or {}).get(step_id) or {})
    result.update(status="failed", validation="recover")
    result["check_results"] = [
        *result.get("check_results", []),
        {
            "kind": "artifact_integrity",
            "label": "发布文件与验收版本一致",
            "passed": False,
            "detail": reason,
        },
    ]
    return {
        "results": {**state["results"], step_id: result},
        "validation_status": "recover",
        "last_error": {
            "kind": "artifact_mismatch",
            "message": reason,
            "step_id": step_id,
            "retryable": False,
        },
        "updated_at": utc_now(),
    }


def step_committed(state: WorkflowState, receipt: dict) -> dict:
    step_id = state["current_step_id"]
    result = dict((state.get("results") or {}).get(step_id) or {})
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


def step_compensated(state: WorkflowState, receipt: dict) -> dict:
    step_id = state["current_step_id"]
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
