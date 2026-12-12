"""Single-worker, one-shot approvals for active tool invocations.

Only the calling client has the random channel key. The browser never sends it
in a URL, model input or checkpoint. Losing the process loses pending approvals.
"""

import asyncio
import hashlib
import json
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from run_metrics import record_approval
from runtime_context import current_runtime_context

router = APIRouter(prefix="/sessions/{user_id}/{session_id}/approvals")
log = logging.getLogger(__name__)
Key = Annotated[str, Header(alias="X-Approval-Key", pattern=r"^[a-f0-9]{64}$")]
_channel: ContextVar[str | None] = ContextVar("approval_channel", default=None)
_TIMEOUT_SECONDS = 90
_PRIVATE = re.compile(
    r"password|passwd|cookie|secret|authorization|api[_-]?key|token", re.IGNORECASE
)


@dataclass
class Pending:
    key: str
    owner: tuple[str, str]
    future: asyncio.Future
    expires: float
    preview: dict


_pending: dict[str, Pending] = {}


async def approval_scope(
    key: Annotated[
        str | None, Header(alias="X-Approval-Key", pattern=r"^[a-f0-9]{64}$")
    ] = None,
):
    token = _channel.set(key)
    try:
        yield
    finally:
        _channel.reset(token)


def _preview(value):
    if isinstance(value, dict):
        return {
            k: "[hidden]" if _PRIVATE.search(str(k)) else _preview(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_preview(item) for item in value]
    return value


async def request_approval(
    tool: str, arguments: dict, *, required: bool = False
) -> str | None:
    """Return a tool error on refusal, expiry or missing approval transport."""
    from session_resources import SESSION_RESOURCES

    ctx = current_runtime_context()
    owner = ctx.user_id, ctx.session_id
    resources = SESSION_RESOURCES.get(*owner)
    if not required and not resources.approve_local_tools:
        return None
    key = _channel.get()
    started = perf_counter()
    action_id = uuid4().hex
    decision = "cancelled"
    try:
        if not key:
            decision = "unavailable"
            return "PERMISSION_DENIED: 本操作需要人工审批，当前客户端未启用审批通道。"
        encoded = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
        preview = {
            "id": action_id,
            "tool": tool,
            "arguments": _preview(json.loads(encoded)),
            "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
            "mode": resources.permission_mode,
            "workspace": resources.workspace_dir,
            "run_id": ctx.run_id,
            "step_id": ctx.step_id,
        }
        future = asyncio.get_running_loop().create_future()
        _pending[action_id] = Pending(
            key, owner, future, started + _TIMEOUT_SECONDS, preview
        )
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                allowed = await future
        except TimeoutError:
            decision = "expired"
            return "PERMISSION_DENIED: 审批已过期，操作未执行。"
        decision = "approved" if allowed else "rejected"
        if not allowed:
            return "PERMISSION_DENIED: 用户拒绝此次操作，请勿自动重试。"
        return None
    finally:
        _pending.pop(action_id, None)
        record_approval(decision, started, perf_counter())
        log.info("Tool approval %s tool=%s decision=%s", action_id, tool, decision)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: StrictBool


def _active(item, owner, key):
    return (
        item is not None
        and item.key == key
        and item.owner == owner
        and not item.future.done()
        and item.expires > perf_counter()
    )


@router.get("")
async def list_pending(user_id: str, session_id: str, key: Key, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {
        "pending": [
            {
                **item.preview,
                "remaining_seconds": max(0, round(item.expires - perf_counter())),
            }
            for item in _pending.values()
            if _active(item, (user_id, session_id), key)
        ]
    }


@router.post("/{action_id}")
async def decide(
    user_id: str, session_id: str, action_id: str, key: Key, body: Decision
):
    # Do not acquire the session's turn lock. The paused request holds it.
    item = _pending.get(action_id)
    if not _active(item, (user_id, session_id), key):
        raise HTTPException(status_code=409, detail="审批已失效或不属于当前请求。")
    item.future.set_result(body.approve)
    return {"accepted": True}
