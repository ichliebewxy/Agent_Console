"""Begin, commit, recover and roll back one managed workflow step."""

import shutil
from pathlib import Path
from uuid import uuid4

import runtime_context
from runtime_context import _session_root_dir, session_files_dir, workflow_step_dir
from tool_receipts import allow_reconciled_retry, load_tool_receipt, save_tool_receipt
from workspace_versions import (
    WorkspaceChanged,
    _artifact_hashes,
    _copy_tree_contents,
    _ensure_internal,
    _read_json,
    _reset_dir,
    staged_artifact_hashes,
    utc_now,
)
from workspace_versions import (
    write_json as _write_json,
)

__all__ = [
    "WorkspaceChanged",
    "allow_reconciled_retry",
    "begin_step_transaction",
    "commit_step_transaction",
    "load_tool_receipt",
    "recover_workspace_transactions",
    "restore_step_version",
    "rollback_step_transaction",
    "save_tool_receipt",
    "staged_artifact_hashes",
]


def _active_version(session_root: Path) -> str | None:
    return _read_json(session_root / ".active_version.json").get("version")


def publish_version(
    session_root: Path,
    source: Path,
    version: str,
    expected: dict[str, str] | None = None,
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
    if (
        not isinstance(version, str)
        or len(version) != 32
        or any(c not in "0123456789abcdef" for c in version)
    ):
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
    user_id: str,
    session_id: str,
    run_id: str,
    step_id: str,
    *,
    previous_step_id: str | None = None,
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
    if (
        existing.get("status") in {"begun", "committed", "rolled_back"}
        and (step_root / "staging").exists()
    ):
        return existing

    staging = step_root / "staging"
    snapshot = step_root / "snapshot"
    # A paused child may resume after another run changed this session. Its
    # input is the child branch's last commit, or the frozen fork baseline.
    if previous_step_id:
        previous = workflow_step_dir(
            user_id, session_id, run_id, previous_step_id, create=False
        )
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
        "started_at": utc_now(),
        "run_id": run_id,
        "step_id": step_id,
    }
    _write_json(metadata_path, metadata)
    return metadata


def commit_step_transaction(
    user_id: str,
    session_id: str,
    run_id: str,
    step_id: str,
    *,
    expected: dict[str, str] | None = None,
) -> dict:
    session_root = _session_root_dir(user_id, session_id, create=True)
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    metadata_path = step_root / "transaction.json"
    metadata = _recover_incomplete_commit(session_root, step_root)
    if metadata.get("status") == "committed":
        if (
            expected is not None
            and _artifact_hashes(step_root / "committed") != expected
        ):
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
        "committed_at": utc_now(),
        "snapshot_id": metadata.get("snapshot_id"),
        "artifact_sha256": expected,
    }
    metadata.update(
        {
            "status": "committing",
            "candidate_version": version,
            "pending_receipt": receipt,
        }
    )
    _write_json(metadata_path, metadata)
    try:
        committed = step_root / "committed"
        _reset_dir(committed, step_root)
        _copy_tree_contents(staging, committed, skip_reserved=False)
        if _artifact_hashes(committed) != expected:
            raise WorkspaceChanged("验收后交付文件发生变化，请重做该步骤。")
        publish_version(session_root, committed, version, expected)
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


def rollback_step_transaction(
    user_id: str, session_id: str, run_id: str, step_id: str
) -> dict:
    session_root = _session_root_dir(user_id, session_id, create=True)
    step_root = workflow_step_dir(user_id, session_id, run_id, step_id, create=True)
    metadata_path = step_root / "transaction.json"
    metadata = _recover_incomplete_commit(session_root, step_root)
    if metadata.get("status") == "committed":
        snapshot = step_root / "snapshot"
        publish_version(session_root, snapshot, uuid4().hex)
    metadata.update({"status": "rolled_back", "rolled_back_at": utc_now()})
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
    publish_version(session_root, source, uuid4().hex)
