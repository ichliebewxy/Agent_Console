"""Step-scoped workspace staging, commit, rollback, and tool receipts."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import runtime_context
from runtime_context import _session_root_dir, session_files_dir, workflow_step_dir

_RESERVED_SESSION_DIRS = {"runs", ".versions", ".active_version.json"}
_RECEIPT_LOCK = threading.Lock()


class WorkspaceChanged(ValueError):
    """A staged deliverable no longer matches the version that passed validation."""


def _artifact_hashes(tree: Path) -> dict[str, str]:
    root = tree / "deliverables"
    if root.is_symlink():
        raise WorkspaceChanged("交付目录不能是符号链接。")
    hashes = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise WorkspaceChanged("交付目录内不能包含符号链接。")
        if path.is_file():
            with path.open("rb") as stream:
                hashes[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def staged_artifact_hashes(user_id: str, session_id: str, run_id: str, step_id: str) -> dict[str, str]:
    root = workflow_step_dir(user_id, session_id, run_id, step_id, create=False)
    return _artifact_hashes(root / "staging")


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _ensure_internal(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    allowed = root.resolve()
    if resolved == allowed or not resolved.is_relative_to(allowed):
        raise RuntimeError("Refusing to mutate a path outside the workflow transaction root.")
    return resolved


def _reset_dir(path: Path, allowed_root: Path) -> None:
    target = _ensure_internal(path, allowed_root)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)


def _copy_tree_contents(source: Path, destination: Path, *, skip_reserved: bool) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        return
    for child in source.iterdir():
        if skip_reserved and child.name in _RESERVED_SESSION_DIRS:
            continue
        target = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target, dirs_exist_ok=True)
        elif child.is_file():
            shutil.copy2(child, target)


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _active_version(session_root: Path) -> str | None:
    return _read_json(session_root / ".active_version.json").get("version")


def _publish_version(
    session_root: Path, source: Path, version: str, expected: dict[str, str] | None = None,
) -> None:
    """Build an invisible version, then atomically select it by one manifest replace."""
    versions = session_root / ".versions"
    if versions.is_symlink():
        raise RuntimeError("Refusing to use a linked workspace version directory.")
    versions.mkdir(parents=True, exist_ok=True)
    candidate = versions / version
    _reset_dir(candidate, versions)
    _copy_tree_contents(source, candidate, skip_reserved=False)
    if expected is not None and _artifact_hashes(candidate) != expected:
        raise WorkspaceChanged("发布的交付文件与验收版本不一致，请重做该步骤。")
    _write_json(session_root / ".active_version.json", {"version": version})


def _recover_incomplete_commit(session_root: Path, step_root: Path) -> dict:
    metadata_path = step_root / "transaction.json"
    metadata = _read_json(metadata_path)
    if metadata.get("status") != "committing":
        return metadata
    version = metadata.get("candidate_version")
    if not isinstance(version, str) or len(version) != 32 or any(c not in "0123456789abcdef" for c in version):
        raise RuntimeError("Invalid pending workspace version.")
    if _active_version(session_root) == version:
        # Manifest replacement was the commit point; a crash after it must be
        # finalized, never silently rolled back to a partially changed tree.
        metadata["status"] = "committed"
        metadata["receipt"] = metadata["pending_receipt"]
    else:
        candidate = session_root / ".versions" / version
        if candidate.exists():
            shutil.rmtree(_ensure_internal(candidate, session_root / ".versions"))
        committed = step_root / "committed"
        if committed.exists():
            shutil.rmtree(_ensure_internal(committed, step_root))
        metadata["status"] = "begun"
    metadata.pop("candidate_version", None)
    metadata.pop("pending_receipt", None)
    _write_json(metadata_path, metadata)
    return metadata


def recover_workspace_transactions() -> None:
    """Resolve interrupted commits before the API begins serving workspaces."""
    base = runtime_context.BACKEND_TMP_DIR
    if not base.exists():
        return
    for session_root in base.iterdir():
        if not session_root.is_dir() or session_root.is_symlink():
            continue
        runs = session_root / "runs"
        if not runs.is_dir():
            continue
        for metadata_path in runs.glob("*/steps/*/transaction.json"):
            step_root = metadata_path.parent
            if not step_root.resolve().is_relative_to(runs.resolve()):
                continue
            if _read_json(metadata_path).get("status") == "committing":
                _recover_incomplete_commit(session_root, step_root)


def begin_step_transaction(
    user_id: str, session_id: str, run_id: str, step_id: str,
    *, previous_step_id: str | None = None,
) -> dict:
    session_root = session_files_dir(user_id, session_id, create=True)
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    metadata_path = step_root / "transaction.json"
    existing = _recover_incomplete_commit(
        _session_root_dir(user_id, session_id), step_root
    )
    # A compensated, uncommitted step keeps its private staging tree. Reusing
    # it on recovery keeps persisted tool receipts consistent with the files
    # they describe and avoids replaying already-completed side effects.
    if existing.get("status") in {"begun", "committed", "rolled_back"} and (step_root / "staging").exists():
        return existing

    staging = step_root / "staging"
    snapshot = step_root / "snapshot"
    # A paused child may resume after another run changed this session. Its
    # input is the child branch's last commit, or the frozen fork baseline.
    if previous_step_id:
        previous = workflow_step_dir(user_id, session_id, run_id, previous_step_id, create=False)
        session_root = previous / "committed"
    elif (step_root.parent.parent / "fork_base").is_dir():
        session_root = step_root.parent.parent / "fork_base"
    if not session_root.is_dir():
        raise WorkspaceChanged("找不到工作流上一步已提交的版本。")
    _reset_dir(staging, step_root)
    _reset_dir(snapshot, step_root)
    _copy_tree_contents(session_root, staging, skip_reserved=True)
    _copy_tree_contents(session_root, snapshot, skip_reserved=True)
    metadata = {
        "snapshot_id": uuid4().hex,
        "status": "begun",
        "started_at": _utc_now(),
        "run_id": run_id,
        "step_id": step_id,
    }
    _write_json(metadata_path, metadata)
    return metadata


def commit_step_transaction(
    user_id: str, session_id: str, run_id: str, step_id: str,
    *, expected: dict[str, str] | None = None,
) -> dict:
    session_root = _session_root_dir(user_id, session_id, create=True)
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    metadata_path = step_root / "transaction.json"
    metadata = _recover_incomplete_commit(session_root, step_root)
    if metadata.get("status") == "committed":
        if expected is not None and _artifact_hashes(step_root / "committed") != expected:
            raise WorkspaceChanged("已提交的交付文件与验收版本不一致。")
        return metadata.get("receipt") or {}

    staging = step_root / "staging"
    if not staging.exists():
        raise RuntimeError("Workflow staging directory is missing.")
    if expected is None:  # Older checkpoints did not store a validation manifest.
        expected = _artifact_hashes(staging)
    version = uuid4().hex
    receipt = {
        "operation_key": f"{run_id}:{step_id}:workspace_commit",
        "kind": "workspace_commit",
        "status": "committed",
        "committed_at": _utc_now(),
        "snapshot_id": metadata.get("snapshot_id"),
        "artifact_sha256": expected,
    }
    metadata.update({"status": "committing", "candidate_version": version, "pending_receipt": receipt})
    _write_json(metadata_path, metadata)
    try:
        committed = step_root / "committed"
        _reset_dir(committed, step_root)
        _copy_tree_contents(staging, committed, skip_reserved=False)
        if _artifact_hashes(committed) != expected:
            raise WorkspaceChanged("验收后交付文件发生变化，请重做该步骤。")
        _publish_version(session_root, committed, version, expected)
    except Exception:
        _recover_incomplete_commit(session_root, step_root)
        raise
    metadata.update({"status": "committed", "receipt": receipt})
    metadata.pop("candidate_version", None)
    metadata.pop("pending_receipt", None)
    try:
        _write_json(metadata_path, metadata)
    except OSError:
        # The manifest already selected the complete version. Finish the
        # journal from its durable committing record before returning.
        _recover_incomplete_commit(session_root, step_root)
    return receipt


def rollback_step_transaction(user_id: str, session_id: str, run_id: str, step_id: str) -> dict:
    session_root = _session_root_dir(user_id, session_id, create=True)
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    metadata_path = step_root / "transaction.json"
    metadata = _recover_incomplete_commit(session_root, step_root)
    if metadata.get("status") == "committed":
        snapshot = step_root / "snapshot"
        _publish_version(session_root, snapshot, uuid4().hex)
    metadata.update({"status": "rolled_back", "rolled_back_at": _utc_now()})
    _write_json(metadata_path, metadata)
    return {
        "operation_key": f"{run_id}:{step_id}:workspace_rollback",
        "kind": "workspace_rollback",
        "status": "rolled_back",
        "rolled_back_at": metadata["rolled_back_at"],
    }


def restore_step_version(
    user_id: str,
    session_id: str,
    run_id: str,
    step_id: str,
    *,
    committed: bool,
) -> None:
    session_root = _session_root_dir(user_id, session_id, create=True)
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=False)
    source = step_root / ("committed" if committed else "snapshot")
    if not source.exists():
        raise FileNotFoundError(f"Workspace version is unavailable for step {step_id}.")
    _publish_version(session_root, source, uuid4().hex)


def _run_root(user_id: str, session_id: str, run_id: str) -> Path:
    return workflow_step_dir(user_id, session_id, run_id, "root", create=False).parent.parent


def discard_unpublished_fork(user_id: str, session_id: str, child_run: str) -> None:
    branch = _run_root(user_id, session_id, child_run)
    shutil.rmtree(_ensure_internal(branch, branch.parent))


def publish_fork(state: dict) -> None:
    """Only publish after the independent checkpoint and run index are durable."""
    user, session, child = state["user_id"], state["session_id"], state["run_id"]
    last = state.get("last_committed_step_id")
    expected = None
    if last:
        baseline = workflow_step_dir(user, session, child, last, create=False) / "committed"
        receipt = state["effect_receipts"][f"{child}:{last}:workspace_commit"]
        expected = receipt.get("artifact_sha256")
    else:
        baseline = _run_root(user, session, child) / "fork_base"
    if not baseline.is_dir():
        raise WorkspaceChanged("分叉的起始版本不可用。")
    _publish_version(_session_root_dir(user, session), baseline, uuid4().hex, expected)


def fork_workspace(
    source: dict, latest: dict, child_run: str, next_nodes: tuple[str, ...],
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
    draft = current and current != last and (
        "begin_step_transaction" not in next_nodes or attempts > 0
    )
    if draft and attempts and attempts != (latest.get("attempts") or {}).get(current, 0):
        raise WorkspaceChanged("这个草稿已被后续尝试替换，请从该步骤执行前的检查点分叉。")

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
            _write_json(new / "transaction.json", {
                "run_id": child_run, "step_id": step_id, "status": "committed",
                "snapshot_id": receipt.get("snapshot_id"), "receipt": receipt,
            })
        if not last:
            # Even before the plan existed, its first step's input snapshot
            # is the historical baseline. Never read the latest session later.
            first = (source.get("step_order") or latest.get("step_order") or [None])[0]
            original = origin / "fork_base"
            if first and not original.exists():
                original = workflow_step_dir(user, session, parent, first, create=False) / "snapshot"
            if not original.is_dir():
                if latest.get("last_committed_step_id"):
                    raise WorkspaceChanged("原始工作区快照不可用。")
                original = session_files_dir(user, session)
            baseline = branch / "fork_base"
            _copy_tree_contents(original, baseline, skip_reserved=True)

        snapshot_id = source.get("workspace_snapshot_id")
        if draft:
            tx = begin_step_transaction(user, session, child_run, current, previous_step_id=last)
            snapshot_id = tx["snapshot_id"]
            if attempts:
                old = workflow_step_dir(user, session, parent, current, create=False)
                new = workflow_step_dir(user, session, child_run, current)
                _reset_dir(new / "staging", new)
                shutil.copytree(old / "staging", new / "staging", dirs_exist_ok=True)
                journal = _tool_receipts(old / "tool_receipts.json")
                _write_json(new / "tool_receipts.json", {child_key(k): v for k, v in journal.items()})
    except Exception:
        discard_unpublished_fork(user, session, child_run)
        raise
    return {"workspace_snapshot_id": snapshot_id, "effect_receipts": receipts}


def _tool_receipts(path: Path) -> dict:
    # A damaged receipt journal must never turn a previous write into a new one.
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as exc:
        raise RuntimeError("UNKNOWN_EFFECT: 工具回执无法读取，请核对上次操作。") from exc
    if not isinstance(entries, dict) or not all(isinstance(v, dict) for v in entries.values()):
        raise RuntimeError("UNKNOWN_EFFECT: 工具回执格式错误，请核对上次操作。")
    return entries


def load_tool_receipt(user_id: str, session_id: str, run_id: str, step_id: str, operation_key: str) -> dict | None:
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    entries = _tool_receipts(step_root / "tool_receipts.json")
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


def allow_reconciled_retry(user_id: str, session_id: str, run_id: str, step_id: str, checkpoint_id: str) -> None:
    """Only the recovery interrupt can authorize another attempt after uncertainty."""
    path = workflow_step_dir(user_id, session_id, run_id, step_id) / "tool_receipts.json"
    with _RECEIPT_LOCK:
        receipts = _tool_receipts(path)
        for receipt in receipts.values():
            if receipt.get("status") in {"started", "unknown"}:
                receipt.update(status="retry_approved", checkpoint_id=checkpoint_id, updated_at=_utc_now())
        _write_json(path, receipts)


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
        receipts = _tool_receipts(path)
        receipts[operation_key] = {**receipt, "updated_at": _utc_now()}
        _write_json(path, receipts)
