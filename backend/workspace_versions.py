"""File copies, artifact integrity and atomic metadata writes for managed workspaces."""

import hashlib
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from runtime_context import workflow_step_dir

_RESERVED_SESSION_DIRS = {"runs", ".versions", ".active_version.json"}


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
                hashes[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    return hashes


def staged_artifact_hashes(
    user_id: str, session_id: str, run_id: str, step_id: str
) -> dict[str, str]:
    root = workflow_step_dir(user_id, session_id, run_id, step_id, create=False)
    return _artifact_hashes(root / "staging")


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _ensure_internal(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    allowed = root.resolve()
    if resolved == allowed or not resolved.is_relative_to(allowed):
        raise RuntimeError(
            "Refusing to mutate a path outside the workflow transaction root."
        )
    return resolved


def _reset_dir(path: Path, allowed_root: Path) -> None:
    target = _ensure_internal(path, allowed_root)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)


def _copy_tree_contents(
    source: Path, destination: Path, *, skip_reserved: bool
) -> None:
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


def write_json(path: Path, value: dict) -> None:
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
