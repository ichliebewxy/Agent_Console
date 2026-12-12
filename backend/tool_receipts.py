"""Read and atomically update step-local effect journals, including legacy v1 keys."""

import json
import threading
from pathlib import Path

from runtime_context import workflow_step_dir
from workspace_versions import utc_now, write_json

_RECEIPT_LOCK = threading.Lock()


def read_tool_receipts(path: Path) -> dict:
    # A damaged receipt journal must never turn a previous write into a new one.
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as exc:
        raise RuntimeError(
            "UNKNOWN_EFFECT: 工具回执无法读取，请核对上次操作。"
        ) from exc
    if not isinstance(entries, dict) or not all(
        isinstance(v, dict) for v in entries.values()
    ):
        raise RuntimeError("UNKNOWN_EFFECT: 工具回执格式错误，请核对上次操作。")
    return entries


def load_tool_receipt(
    user_id: str, session_id: str, run_id: str, step_id: str, operation_key: str
) -> dict | None:
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    entries = read_tool_receipts(step_root / "tool_receipts.json")
    value = entries.get(operation_key)
    prefix = f"{run_id}:{step_id}:"
    if value is not None or not operation_key.startswith(prefix + "v2:"):
        return value
    # The model can propose a second action within the same attempt after a
    # timeout. A new ordinal does not count as human reconciliation.
    if any(entry.get("status") == "unknown" for entry in entries.values()):
        return {"status": "unknown"}
    # v1 used a global call index. For old checkpoints recover the ordinal
    # among matching signatures in the old execution order.
    signature, _, ordinal = operation_key.removeprefix(prefix + "v2:").rpartition(":")
    legacy = []
    for key, receipt in entries.items():
        index, _, suffix = key.removeprefix(prefix).partition(":")
        if index.isdigit() and suffix == signature:
            legacy.append((int(index), receipt))
    legacy.sort(key=lambda pair: pair[0])
    occurrence = int(ordinal)
    if 0 < occurrence <= len(legacy):
        return legacy[occurrence - 1][1]
    return None


def allow_reconciled_retry(
    user_id: str, session_id: str, run_id: str, step_id: str, checkpoint_id: str
) -> None:
    """Only the recovery interrupt can authorize another attempt after uncertainty."""
    path = (
        workflow_step_dir(user_id, session_id, run_id, step_id) / "tool_receipts.json"
    )
    with _RECEIPT_LOCK:
        receipts = read_tool_receipts(path)
        for receipt in receipts.values():
            if receipt.get("status") in {"started", "unknown"}:
                receipt.update(
                    status="retry_approved",
                    checkpoint_id=checkpoint_id,
                    updated_at=utc_now(),
                )
        write_json(path, receipts)


def save_tool_receipt(
    user_id: str,
    session_id: str,
    run_id: str,
    step_id: str,
    operation_key: str,
    receipt: dict,
) -> None:
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    path = step_root / "tool_receipts.json"
    with _RECEIPT_LOCK:
        receipts = read_tool_receipts(path)
        receipts[operation_key] = {**receipt, "updated_at": utc_now()}
        write_json(path, receipts)
