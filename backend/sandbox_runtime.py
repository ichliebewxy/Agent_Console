"""Execute one reviewed argv against a disposable copy of a managed workspace."""

import asyncio
import io
import os
import re
import shlex
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path
from uuid import uuid4

import runtime_context
from settings import env

SANDBOX_IMAGE = env("AGENT_SANDBOX_IMAGE", "python:3.12-alpine")
_MAX_BYTES = 8 * 1024 * 1024
_MAX_ENTRIES = 512
_MAX_SECONDS = 120
_EXCLUDED = {
    "runs",
    "node_modules",
    "__pycache__",
    "credentials",
    "credentials.json",
    "secrets",
    "secrets.json",
    "id_rsa",
    "id_ed25519",
}
# Static bootstrap only. All user arguments go through "$@", never shell evaluation.
_BOOTSTRAP = 'tar -xf -; exec timeout -s KILL "$@" </dev/null'


class SandboxError(RuntimeError):
    """An isolation failure which must never fall back to the host runtime."""


def _managed_workspace() -> Path:
    from session_resources import SESSION_RESOURCES

    ctx = runtime_context.current_runtime_context()
    resources = SESSION_RESOURCES.get(ctx.user_id, ctx.session_id)
    if resources.permission_mode != "sandbox" or resources.workspace_dir:
        raise SandboxError("Docker 沙箱仅支持无本地文件夹的托管会话。")
    session = (
        runtime_context.BACKEND_TMP_DIR.resolve()
        / runtime_context.session_workspace_key(ctx.user_id, ctx.session_id)
    )
    workspace = runtime_context.active_workspace_dir(create=False)
    if ctx.run_id and ctx.step_id:
        expected = session / "runs" / ctx.run_id / "steps" / ctx.step_id / "staging"
        valid = workspace == expected
    else:
        valid = workspace == session or (
            workspace.parent == session / ".versions"
            and re.fullmatch("[0-9a-f]{32}", workspace.name)
        )
    if not valid or session.resolve() != session or workspace.resolve() != workspace:
        raise SandboxError("无效的沙箱工作目录。")
    return workspace


def _archive(workspace: Path) -> bytes:
    """Copy regular files only. Never give the daemon a host path to mount."""
    buffer = io.BytesIO()
    stack = [workspace] if workspace.exists() else []
    count = total = 0
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        while stack:
            directory = stack.pop()
            for path in directory.iterdir():
                count += 1
                relative = path.relative_to(workspace).as_posix()
                if count > _MAX_ENTRIES or len(relative.encode("utf-8")) > 1024:
                    raise SandboxError(
                        "沙箱输入超出 512 个目录项或路径超过 1024 字节。"
                    )
                if (
                    path.name.startswith(".")
                    or path.name.lower() in _EXCLUDED
                    or path.suffix.lower() in {".env", ".key", ".pem", ".pfx", ".p12"}
                ):
                    continue
                info = path.lstat()
                if (
                    path.is_junction()
                    or stat.S_ISLNK(info.st_mode)
                    or not path.resolve().is_relative_to(workspace)
                    or "\\" in path.name
                ):
                    raise SandboxError("沙箱输入不能包含链接或异常路径。")
                if stat.S_ISDIR(info.st_mode):
                    entry = tarfile.TarInfo(relative)
                    entry.type = tarfile.DIRTYPE
                    entry.mode = 0o700
                    archive.addfile(entry)
                    stack.append(path)
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise SandboxError("沙箱只接受无硬链接的普通文件。")
                total += info.st_size
                if total > _MAX_BYTES:
                    raise SandboxError("沙箱输入文件合计超过 8 MiB。")
                flags = (
                    os.O_RDONLY
                    | getattr(os, "O_NOFOLLOW", 0)
                    | getattr(os, "O_BINARY", 0)
                )
                with os.fdopen(os.open(path, flags), "rb") as source:
                    opened = os.fstat(source.fileno())
                    if not os.path.samestat(info, opened) or opened.st_nlink != 1:
                        raise SandboxError("沙箱输入发生变化，请重新执行。")
                    entry = tarfile.TarInfo(relative)
                    entry.size = info.st_size
                    entry.mode = 0o600
                    archive.addfile(entry, source)
    return buffer.getvalue()


def _create_args(command: str, name: str, timeout: int) -> list[str]:
    try:
        args = shlex.split(command)
    except ValueError as exc:
        raise SandboxError("沙箱命令需要成对引号和明确的参数。") from exc
    if not args or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]*", args[0]):
        raise SandboxError("沙箱命令必须以程序名开始。")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_:@-]*", SANDBOX_IMAGE):
        raise SandboxError("沙箱镜像配置无效。")
    return [
        "create",
        "--rm",
        "--interactive",
        "--pull=never",
        "--name",
        name,
        "--network=none",
        "--ipc=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--user=65534:65534",
        "--pids-limit=64",
        "--cpus=1",
        "--memory=192m",
        "--memory-swap=192m",
        "--ulimit=nofile=256:256",
        "--log-driver=none",
        "--init",
        "--tmpfs=/work:rw,noexec,nodev,nosuid,size=32m,mode=0700,uid=65534,gid=65534",
        "--tmpfs=/tmp:rw,noexec,nodev,nosuid,size=16m,mode=0700,uid=65534,gid=65534",
        "--workdir=/work",
        "--env=HOME=/work",
        "--entrypoint=/bin/sh",
        SANDBOX_IMAGE,
        "-ceu",
        _BOOTSTRAP,
        "sandbox",
        str(timeout + 2),
        *args,
    ]


async def _drain(stream, limit: int) -> bytes:
    result = bytearray()
    while chunk := await stream.read(8192):
        if len(result) < limit:
            result.extend(chunk[: limit - len(result)])
    return bytes(result)


async def _cli(prefix, args, *, timeout=12, payload=None, limit=4096):
    # A clean Docker config also keeps the user's configured proxies and
    # credential helpers out of the container.
    env_vars = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR"}
    }
    proc = await asyncio.create_subprocess_exec(
        *prefix,
        *args,
        env=env_vars,
        stdin=asyncio.subprocess.PIPE
        if payload is not None
        else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    readers = [
        asyncio.create_task(_drain(stream, limit))
        for stream in (proc.stdout, proc.stderr)
    ]
    try:
        async with asyncio.timeout(timeout):
            if payload is not None:
                try:
                    proc.stdin.write(payload)
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    proc.stdin.close()
            code = await proc.wait()
            out, err = await asyncio.gather(*readers)
            return code, out, err
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        await asyncio.gather(*readers, return_exceptions=True)


def _text(data: bytes, limit: int) -> str:
    value = data[:limit].decode("utf-8", errors="replace")
    value = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", value).strip()
    return value + ("\n[output truncated]" if len(data) > limit else "")


async def _create_container(prefix, args) -> str:
    code, out, _ = await _cli(prefix, args)
    if code != 0:
        raise SandboxError(
            "无法创建隔离容器，请检查本机 Linux Docker 和已缓存的沙箱镜像。"
        )
    if not re.fullmatch(rb"[a-f0-9]{64}", out.strip()):
        raise RuntimeError("Invalid Docker container id.")
    return out.strip().decode("ascii")


async def run_sandbox_command(
    command: str, *, timeout: int, limit: int
) -> tuple[int, str]:
    docker = shutil.which("docker")
    if not docker:
        raise SandboxError("未找到 Docker CLI，不会在宿主机执行。")
    name = "agent-console-sandbox-" + uuid4().hex
    seconds = min(_MAX_SECONDS, max(1, timeout))
    limit = min(64 * 1024, max(1, limit))
    creation = _create_args(command, name, seconds)
    snapshot = await asyncio.to_thread(_archive, _managed_workspace())
    endpoint = (
        "npipe:////./pipe/docker_engine"
        if os.name == "nt"
        else "unix:///var/run/docker.sock"
    )
    with tempfile.TemporaryDirectory(prefix="agent-docker-") as config:
        prefix = [docker, "--config", config, "--host", endpoint]
        # Separate create and start. On cancellation the application can clean
        # up its own container without searching any user containers.
        creating = asyncio.create_task(_create_container(prefix, creation))
        try:
            identifier = await asyncio.shield(creating)
            code, out, err = await _cli(
                prefix,
                ["start", "--attach", "--interactive", identifier],
                timeout=seconds,
                payload=snapshot,
                limit=limit + 1,
            )
        except (OSError, RuntimeError, TimeoutError, asyncio.CancelledError):
            # Finish the bounded create before cleanup. Killing the client
            # mid-create could race a daemon still allocating the container.
            try:
                identifier = await creating
            except SandboxError:
                # A rejected name may belong to somebody else's container.
                identifier = None
            except (OSError, RuntimeError, TimeoutError):
                identifier = name
            if identifier:
                await asyncio.shield(
                    _cli(prefix, ["rm", "--force", "--volumes", identifier])
                )
            raise
        if code:
            # A start failure can leave a created but never-started container.
            await _cli(prefix, ["rm", "--force", "--volumes", identifier])
    sections = [
        f"LOCAL_RUNTIME_EXIT_CODE={code}",
        "Docker sandbox · 临时工作区写入不会回传。",
    ]
    if out:
        sections.append("stdout:\n" + _text(out, limit))
    if err:
        sections.append("stderr:\n" + _text(err, limit))
    return code, "\n\n".join(sections)
