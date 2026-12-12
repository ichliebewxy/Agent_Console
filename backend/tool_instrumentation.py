"""Tool wrappers for streaming user-visible execution steps."""

import hashlib
import json
from uuid import uuid4

from agent_state import (
    bind_tool_call_id,
    consume_tool_call_budget,
    next_action_occurrence,
    record_tool_event,
)
from event_stream import emit_tool_step
from langchain_core.tools import StructuredTool
from runtime_context import current_permission_mode, current_runtime_context
from settings import AGENT_TOOL_CALL_LIMIT
from tool_result import is_error_result
from workspace_transaction import load_tool_receipt, save_tool_receipt

_REPLAY_SAFE_TOOLS = {
    "read_file",
    "glob",
    "review",
    "search_knowledge_base",
    "load_subagent",
    "load_skill",
    "read_skill_resource",
}


def _compact_json(value, max_length: int = 520) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except TypeError:
            text = str(value)
    text = " ".join(text.split())
    if len(text) <= max_length:
        return text
    return f"{text[:max_length].rstrip()}...（已截断）"


def _tool_step(
    phase: str,
    tool_name: str,
    call_id: str,
    args=None,
    result=None,
    operation_key: str | None = None,
    replayed: bool = False,
) -> dict:
    labels = {
        "start": f"调用工具：{tool_name}",
        "result": f"工具返回：{tool_name}",
        "error": f"工具错误：{tool_name}",
        "limit": f"工具调用已达上限：{tool_name}",
    }
    icons = {"start": ">", "result": "OK", "error": "!", "limit": "!"}
    step = {
        "icon": icons.get(phase, "•"),
        "phase": phase,
        "tool_name": tool_name,
        "call_id": call_id,
        "label": labels.get(phase, tool_name),
        "detail": f"参数：{_compact_json(args, 260)}" if args else "",
    }
    if result is not None:
        step["result"] = _compact_json(result, 900)
    if operation_key:
        step["operation_key"] = operation_key
    if replayed:
        step["replayed"] = True
    return step


def _emit(step: dict) -> None:
    from run_metrics import track_tool_event

    track_tool_event(step)
    record_tool_event(step)
    emit_tool_step(step)


def _operation_key(tool_name: str, args: dict) -> str | None:
    # Each attempt starts a fresh set of counters. An unrelated action or read
    # cannot move another action to a different slot. Repeated writes in one
    # attempt intentionally occupy distinct slots.
    if tool_name in _REPLAY_SAFE_TOOLS:
        return None
    try:
        context = current_runtime_context()
    except RuntimeError:
        return None
    if not context.run_id or not context.step_id:
        return None
    # A sandbox run has no persistent writes. Retrying must test the current
    # workspace snapshot, even if an earlier attempt succeeded or timed out.
    if tool_name == "bash" and current_permission_mode() == "sandbox":
        return None
    payload = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    signature = f"{context.run_id}:{context.step_id}:v2:{tool_name}:{digest}"
    return f"{signature}:{next_action_occurrence(signature)}"


def _receipt_target(operation_key: str | None):
    if not operation_key:
        return None
    context = current_runtime_context()
    return (
        context.user_id,
        context.session_id,
        context.run_id,
        context.step_id,
        operation_key,
    )


def _load_receipt(target):
    return load_tool_receipt(*target) if target else None


def _save_receipt(target, value: dict) -> None:
    if target:
        save_tool_receipt(*target, value)


def _replay_or_unknown(
    tool_name: str, call_id: str, kwargs: dict, operation_key: str | None
):
    target = _receipt_target(operation_key)
    receipt = _load_receipt(target)
    if receipt and receipt.get("status") == "completed":
        result = receipt.get("result")
        _emit(
            _tool_step(
                "result",
                tool_name,
                call_id,
                args=kwargs,
                result=result,
                operation_key=operation_key,
                replayed=True,
            )
        )
        return True, result, target
    if (
        receipt
        and receipt.get("status") in {"started", "unknown"}
        and tool_name not in _REPLAY_SAFE_TOOLS
    ):
        if receipt["status"] == "started":
            _save_receipt(target, {**receipt, "status": "unknown"})
        result = (
            "UNKNOWN_EFFECT: 上次操作结果未确认，请核对外部状态，确认尚未执行后再重试。"
        )
        _emit(
            _tool_step(
                "error",
                tool_name,
                call_id,
                args=kwargs,
                result=result,
                operation_key=operation_key,
            )
        )
        return True, result, target
    _save_receipt(
        target,
        {
            "status": "started",
            "tool_name": tool_name,
            "args": kwargs,
        },
    )
    return False, None, target


def _prepare(tool_name: str, call_id: str, kwargs: dict):
    allowed, _ = consume_tool_call_budget()
    if not allowed:
        _emit(
            _tool_step(
                "limit",
                tool_name,
                call_id,
                args=kwargs,
                result=f"本轮工具调用已达到 {AGENT_TOOL_CALL_LIMIT} 次上限",
            )
        )
        return (
            True,
            f"TOOL_CALL_LIMIT_REACHED: 本轮工具调用已达到 {AGENT_TOOL_CALL_LIMIT} 次上限，请直接整理已有结果并回答。",
            None,
        )
    key = _operation_key(tool_name, kwargs)
    handled, cached, target = _replay_or_unknown(tool_name, call_id, kwargs, key)
    if not handled:
        _emit(_tool_step("start", tool_name, call_id, args=kwargs, operation_key=key))
    return handled, cached, target


def _finish(tool_name, call_id, kwargs, target, result, *, raised=False):
    failed = raised or is_error_result(result)
    status = "error" if failed else "completed"
    if failed and target:
        # MCP adapters may return a string instead of raising on a timeout.
        from workflow_graph import _is_transient_error

        if (
            raised
            or "UNKNOWN_EFFECT:" in str(result)
            or _is_transient_error(str(result))
        ):
            status = "unknown"
            result = (
                f"UNKNOWN_EFFECT: {tool_name} 的结果未确认，请核对后再继续。{result}"
            )
    _save_receipt(target, {"status": status, "result": result})
    _emit(
        _tool_step(
            "error" if failed else "result",
            tool_name,
            call_id,
            args=kwargs,
            result=result,
            operation_key=target[-1] if target else None,
        )
    )
    return result


def instrument_tool(tool_obj):
    async def wrapped_ainvoke(**kwargs):
        call_id = uuid4().hex
        handled, cached, target = _prepare(tool_obj.name, call_id, kwargs)
        if handled:
            return cached
        try:
            with bind_tool_call_id(call_id):
                result = await tool_obj.ainvoke(kwargs)
        except Exception as exc:
            _finish(tool_obj.name, call_id, kwargs, target, str(exc), raised=True)
            raise
        return _finish(tool_obj.name, call_id, kwargs, target, result)

    def wrapped_invoke(**kwargs):
        call_id = uuid4().hex
        handled, cached, target = _prepare(tool_obj.name, call_id, kwargs)
        if handled:
            return cached
        try:
            with bind_tool_call_id(call_id):
                result = tool_obj.invoke(kwargs)
        except Exception as exc:
            _finish(tool_obj.name, call_id, kwargs, target, str(exc), raised=True)
            raise
        return _finish(tool_obj.name, call_id, kwargs, target, result)

    return StructuredTool.from_function(
        func=wrapped_invoke,
        coroutine=wrapped_ainvoke,
        name=tool_obj.name,
        description=tool_obj.description,
        return_direct=getattr(tool_obj, "return_direct", False),
        args_schema=getattr(tool_obj, "args_schema", None),
        infer_schema=getattr(tool_obj, "args_schema", None) is None,
        response_format=getattr(tool_obj, "response_format", "content"),
        tags=getattr(tool_obj, "tags", None),
        metadata=getattr(tool_obj, "metadata", None),
        handle_tool_error=getattr(tool_obj, "handle_tool_error", False),
        handle_validation_error=getattr(tool_obj, "handle_validation_error", False),
    )


def instrument_tools(tools: list) -> list:
    return [instrument_tool(tool_obj) for tool_obj in tools]
