"""Reconstruct a checkpoint-specific workspace and publish it after the child is durable."""

import shutil
from pathlib import Path
from uuid import uuid4

from runtime_context import _session_root_dir, session_files_dir, workflow_step_dir
from tool_receipts import read_tool_receipts
from workspace_transaction import begin_step_transaction, publish_version
from workspace_versions import (
    WorkspaceChanged,
    _artifact_hashes,
    _copy_tree_contents,
    _ensure_internal,
    _reset_dir,
    write_json,
)


def _run_root(user_id: str, session_id: str, run_id: str) -> Path:
    return workflow_step_dir(
        user_id, session_id, run_id, "root", create=False
    ).parent.parent


def discard_unpublished_fork(user_id: str, session_id: str, child_run: str) -> None:
    branch = _run_root(user_id, session_id, child_run)
    shutil.rmtree(_ensure_internal(branch, branch.parent))


def publish_fork(state: dict) -> None:
    """Only publish after the independent checkpoint and run index are durable."""
    user, session, child = state["user_id"], state["session_id"], state["run_id"]
    last = state.get("last_committed_step_id")
    expected = None
    if last:
        baseline = (
            workflow_step_dir(user, session, child, last, create=False) / "committed"
        )
        receipt = state["effect_receipts"][f"{child}:{last}:workspace_commit"]
        expected = receipt.get("artifact_sha256")
    else:
        baseline = _run_root(user, session, child) / "fork_base"
    if not baseline.is_dir():
        raise WorkspaceChanged("分叉的起始版本不可用。")
    publish_version(_session_root_dir(user, session), baseline, uuid4().hex, expected)


def fork_workspace(
    source: dict,
    latest: dict,
    child_run: str,
    next_nodes: tuple[str, ...],
) -> dict:
    """Copy only the versions visible at this checkpoint into a fresh run.

    Never clone the parent's later transaction or side-effect ledger into an
    earlier point in time. If a draft has already been superseded, refuse to
    represent its replacement as the original draft.
    """
    user, session, parent = source["user_id"], source["session_id"], source["run_id"]
    origin = _run_root(user, session, parent)
    branch = _run_root(user, session, child_run)
    last = source.get("last_committed_step_id")
    current = source.get("current_step_id")
    attempts = (source.get("attempts") or {}).get(current, 0)
    draft = (
        current
        and current != last
        and ("begin_step_transaction" not in next_nodes or attempts > 0)
    )
    if (
        draft
        and attempts
        and attempts != (latest.get("attempts") or {}).get(current, 0)
    ):
        raise WorkspaceChanged(
            "这个草稿已被后续尝试替换，请从该步骤执行前的检查点分叉。"
        )

    def child_key(key):
        return key.replace(f"{parent}:", f"{child_run}:", 1)

    receipts = {
        child_key(key): {**receipt, "operation_key": child_key(key)}
        for key, receipt in (source.get("effect_receipts") or {}).items()
    }
    branch.mkdir(parents=True, exist_ok=False)
    try:
        for step_id, step in (source.get("steps") or {}).items():
            if step["status"] != "done":
                continue
            old = workflow_step_dir(user, session, parent, step_id, create=False)
            new = workflow_step_dir(user, session, child_run, step_id)
            for version in ("snapshot", "committed"):
                shutil.copytree(old / version, new / version)
            receipt = receipts[f"{child_run}:{step_id}:workspace_commit"]
            expected = receipt.get("artifact_sha256")
            if expected is not None and _artifact_hashes(new / "committed") != expected:
                raise WorkspaceChanged("历史交付文件与提交回执不一致。")
            write_json(
                new / "transaction.json",
                {
                    "run_id": child_run,
                    "step_id": step_id,
                    "status": "committed",
                    "snapshot_id": receipt.get("snapshot_id"),
                    "receipt": receipt,
                },
            )
        if not last:
            # Even before the plan existed, its first step's input snapshot
            # is the historical baseline. Never read the latest session later.
            first = (source.get("step_order") or latest.get("step_order") or [None])[0]
            original = origin / "fork_base"
            if first and not original.exists():
                original = (
                    workflow_step_dir(user, session, parent, first, create=False)
                    / "snapshot"
                )
            if not original.is_dir():
                if latest.get("last_committed_step_id"):
                    raise WorkspaceChanged("原始工作区快照不可用。")
                original = session_files_dir(user, session)
            baseline = branch / "fork_base"
            _copy_tree_contents(original, baseline, skip_reserved=True)

        snapshot_id = source.get("workspace_snapshot_id")
        if draft:
            tx = begin_step_transaction(
                user, session, child_run, current, previous_step_id=last
            )
            snapshot_id = tx["snapshot_id"]
            if attempts:
                old = workflow_step_dir(user, session, parent, current, create=False)
                new = workflow_step_dir(user, session, child_run, current)
                _reset_dir(new / "staging", new)
                shutil.copytree(old / "staging", new / "staging", dirs_exist_ok=True)
                journal = read_tool_receipts(old / "tool_receipts.json")
                write_json(
                    new / "tool_receipts.json",
                    {child_key(k): v for k, v in journal.items()},
                )
    except Exception:
        discard_unpublished_fork(user, session, child_run)
        raise
    return {"workspace_snapshot_id": snapshot_id, "effect_receipts": receipts}
