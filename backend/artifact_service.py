"""List and safely resolve downloadable files created in a chat session."""
import base64
import hashlib
import hmac
import mimetypes
import os
import secrets
import stat as stat_module
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

from runtime_context import workflow_step_dir, workspace_directory
from settings import ARTIFACT_SIGNING_KEY, BACKEND_TMP_DIR

_INTERNAL_DIRS = {".cache", ".npm-cache", ".pycache", "__pycache__"}

# Only files inside this per-session subdirectory are delivered to the user.
# Intermediate scripts, caches, extracted assets, logs, and previews stay
# elsewhere in the session workspace and are excluded from artifact listing.
DELIVERABLES_DIR = "deliverables"


def _artifact_root(user_id: str, session_id: str) -> Path:
    workspace = workspace_directory(user_id, session_id, create=False)
    return deliverables_root(workspace)


def deliverables_root(workspace: Path) -> Path:
    root = workspace / DELIVERABLES_DIR
    if root.is_symlink() or not root.resolve().is_relative_to(workspace):
        raise ValueError("Artifact directory escapes the working folder.")
    return root.resolve()


@lru_cache(maxsize=1)
def _signing_key() -> bytes:
    """Load the configured capability key or create one local persistent key."""
    if ARTIFACT_SIGNING_KEY:
        return ARTIFACT_SIGNING_KEY.encode("utf-8")
    key_path = BACKEND_TMP_DIR / ".artifact_signing_key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        value = key_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        value = secrets.token_urlsafe(48)
        try:
            with key_path.open("x", encoding="utf-8") as handle:
                handle.write(value)
        except FileExistsError:
            value = key_path.read_text(encoding="utf-8").strip()
    if not value:
        raise RuntimeError("Artifact signing key is empty.")
    return value.encode("utf-8")


def artifact_access_token(user_id: str, session_id: str) -> str:
    from session_resources import SESSION_RESOURCES

    # Preserve folderless-session links across workspace version commits.
    # Selected-folder links are scoped to that folder, including when switching.
    selected = SESSION_RESOURCES.get(user_id, session_id).workspace_dir
    identity = f"{user_id}\0{session_id}"
    if selected:
        identity += f"\0{Path(selected).resolve()}"
    payload = identity.encode("utf-8")
    digest = hmac.new(_signing_key(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def verify_artifact_access(user_id: str, session_id: str, token: str) -> bool:
    if not token:
        return False
    return hmac.compare_digest(artifact_access_token(user_id, session_id), token)


def _safe_artifact_path(user_id: str, session_id: str, relative_path: str) -> Path:
    root = _artifact_root(user_id, session_id)
    target = (root / relative_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Artifact path escapes the deliverables directory.")
    return target


def _safe_artifact_open_path(root: Path, relative_path: str) -> Path:
    relative = Path(relative_path)
    if PureWindowsPath(relative_path).anchor or not relative.parts or ".." in relative.parts:
        raise ValueError("Artifact path escapes the deliverables directory.")
    if any(part in _INTERNAL_DIRS for part in relative.parts[:-1]):
        raise ValueError("请将交付文件移出缓存目录。")
    target = root
    for part in relative.parts:
        target = target / part
        if target.is_symlink() or target.is_junction() or not target.resolve().is_relative_to(root):
            raise ValueError("Artifact path escapes the deliverables directory.")
    return target


def list_session_artifacts(user_id: str, session_id: str, limit: int = 200) -> list[dict]:
    root = _artifact_root(user_id, session_id)
    if not root.exists():
        return []
    token = artifact_access_token(user_id, session_id)
    prefix = f"/sessions/{quote(user_id, safe='')}/{quote(session_id, safe='')}/artifacts"
    return artifact_listing(root, prefix, token, limit)


def artifact_listing(root: Path, prefix: str, token: str | Callable[[str], str], limit: int, *,
                     baseline: Path | None = None, accepted: set[str] | None = None) -> list[dict]:
    """List regular deliverables, optionally limited to changes since a run's first snapshot."""
    artifacts = []
    stack = [root]
    while stack and len(artifacts) < limit:
        directory = stack.pop()
        try:
            entries = os.scandir(directory)
        except OSError:
            continue
        with entries:
            for entry in entries:
                if len(artifacts) >= limit:
                    break
                try:
                    if entry.is_symlink() or Path(entry.path).is_junction():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name in _INTERNAL_DIRS:
                            continue
                        stack.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    path = Path(entry.path)
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                relative = path.relative_to(root).as_posix()
                if baseline is not None and relative not in (accepted or ()):
                    try:
                        previous = _safe_artifact_open_path(baseline, relative).stat()
                        if (previous.st_size, previous.st_mtime_ns) == (stat.st_size, stat.st_mtime_ns):
                            continue
                    except (OSError, ValueError):
                        pass
                encoded_path = quote(relative, safe="/")
                mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                artifacts.append(
                    {
                        "path": relative,
                        "name": path.name,
                        "size": stat.st_size,
                        "updated_at": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        "mime_type": mime_type,
                        "download_url": (
                            f"{prefix}/"
                            f"{encoded_path}?token={quote(token(relative) if callable(token) else token, safe='')}"
                        ),
                    }
                )
    artifacts.sort(key=lambda item: item["path"])
    return artifacts


def _run_artifact_token(state: dict, step_id: str, path: str) -> str:
    identity = ("run-artifact", state["user_id"], state["session_id"], state["run_id"], step_id, path)
    return hmac.new(_signing_key(), "\0".join(identity).encode("utf-8"), hashlib.sha256).hexdigest()


def _step_artifacts_root(state: dict, step_id: str, version: str) -> Path:
    directory = workflow_step_dir(state["user_id"], state["session_id"], state["run_id"], step_id, create=False)
    return deliverables_root(directory / version)


def list_run_artifacts(state: dict) -> list[dict]:
    step_id = state.get("last_committed_step_id")
    first = next((s["id"] for s in state.get("steps", []) if s.get("status") == "done"), None)
    if not step_id or not first:
        return []
    root = _step_artifacts_root(state, step_id, "committed")
    baseline = _step_artifacts_root(state, first, "snapshot")
    prefix = f"/runs/{quote(state['run_id'], safe='')}/artifacts/{quote(step_id, safe='')}"
    accepted = {c["path"] for s in state["steps"] if s["status"] == "done"
                for c in s.get("check_results", []) if c.get("passed") and c.get("path")}
    return artifact_listing(root, prefix, lambda path: _run_artifact_token(state, step_id, path), 200,
                            baseline=baseline, accepted=accepted)


def open_run_artifact(state: dict, step_id: str, path: str, token: str):
    if not token.isascii() or not hmac.compare_digest(_run_artifact_token(state, step_id, path), token):
        raise FileNotFoundError(path)
    return open_artifact(_step_artifacts_root(state, step_id, "committed"), path)


def resolve_session_artifact(user_id: str, session_id: str, relative_path: str) -> Path:
    target = _safe_artifact_path(user_id, session_id, relative_path)
    if not target.is_file():
        raise FileNotFoundError(relative_path)
    return target


def open_session_artifact(user_id: str, session_id: str, relative_path: str):
    return open_artifact(_artifact_root(user_id, session_id), relative_path)


def open_artifact(root: Path, relative_path: str):
    """Atomically open a regular artifact without following a final symlink."""
    target = _safe_artifact_open_path(root, relative_path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(target, flags)
    try:
        stat = os.fstat(descriptor)
        if not stat_module.S_ISREG(stat.st_mode):
            raise FileNotFoundError(relative_path)
        return os.fdopen(descriptor, "rb"), target, stat
    except Exception:
        os.close(descriptor)
        raise
