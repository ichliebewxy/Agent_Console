"""Translate direct model output, tool progress and workflow updates into SSE events."""

import asyncio
import json
from contextlib import suppress

from chat_turn import RECURSION_LIMIT, ChatTurn, invoke_turn
from checkpoint_service import executing_run, get_run_state
from event_stream import set_rag_step_queue, set_tool_step_queue
from goal_mode import AgentCircuitOpen
from kb_turn import single_tool_reply
from langchain_core.messages import AIMessageChunk
from workflow_stream import stream_workflow_events

DONE = "data: [DONE]\n\n"


def sse_event(event: dict) -> str:
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


class StepQueue:
    """Tag events emitted by existing synchronous tool/RAG callbacks."""

    def __init__(self, queue, kind):
        self.queue = queue
        self.kind = kind

    def put_nowait(self, step):
        self.queue.put_nowait({"type": self.kind, "step": step})


def chunk_text(msg: AIMessageChunk) -> str:
    if getattr(msg, "tool_call_chunks", None) and not msg.content:
        return ""
    if isinstance(msg.content, str):
        return msg.content
    if not isinstance(msg.content, list):
        return ""
    text = ""
    for block in msg.content:
        if isinstance(block, str):
            text += block
        elif isinstance(block, dict) and block.get("type") == "text":
            text += block.get("text", "")
    return text


def message_stream_id(msg: AIMessageChunk, metadata: dict) -> str | None:
    """Return a stable id for one streamed model message, when available."""
    message_id = getattr(msg, "id", None)
    if message_id:
        return str(message_id)
    graph_step = (metadata or {}).get("langgraph_step")
    return f"graph-step:{graph_step}" if graph_step is not None else None


async def _stream_model(turn: ChatTurn, worker, queue):
    active_message_id = None
    async for msg, metadata in worker.astream(
        {"messages": turn.messages},
        stream_mode="messages",
        config={"recursion_limit": RECURSION_LIMIT},
    ):
        # Only the supervisor's messages are intended for the user.
        if metadata.get("langgraph_node") != "model" or not isinstance(
            msg, AIMessageChunk
        ):
            continue
        # After knowledge lookup, only emit the checked answer once the tool path is final.
        if single_tool_reply():
            continue
        content = chunk_text(msg)
        if not content:
            continue
        message_id = message_stream_id(msg, metadata)
        if active_message_id and message_id and message_id != active_message_id:
            turn.response += "\n\n"
            await queue.put({"type": "content_boundary"})
        active_message_id = message_id or active_message_id
        turn.response += content
        await queue.put(
            {"type": "content", "content": content, "message_id": message_id}
        )

    if (checked := single_tool_reply()) is not None:
        if turn.response:
            await queue.put({"type": "content_boundary"})
            turn.response += "\n\n"
        turn.response += checked
        await queue.put({"type": "content", "content": checked})


async def _produce(turn, worker, model, storage, queue):
    async def goal_progress(reason):
        await queue.put(
            {
                "type": "plan_step",
                "step": {
                    "icon": "↻",
                    "phase": "goal",
                    "label": "Goal 尚未满足，继续执行",
                    "detail": reason,
                },
            }
        )

    set_rag_step_queue(StepQueue(queue, "rag_step"))
    set_tool_step_queue(StepQueue(queue, "tool_step"))
    try:
        if (
            turn.knowledge_question is not None
            or turn.directive.condition
            or turn.directive.checks
        ):
            await invoke_turn(turn, worker, model, storage, on_progress=goal_progress)
            await queue.put({"type": "content", "content": turn.response})
        else:
            await _stream_model(turn, worker, queue)
    except AgentCircuitOpen as exc:
        turn.response = str(exc)
        await queue.put({"type": "content", "content": turn.response})
    except Exception as exc:  # noqa: BLE001 - deliver the error via the active SSE response
        await queue.put({"type": "error", "content": str(exc)})
    finally:
        set_rag_step_queue(None)
        set_tool_step_queue(None)
        queue.put_nowait(None)


async def stream_direct(turn: ChatTurn, worker, model, storage):
    """Drain a single producer and join it before releasing the session lock."""
    queue = asyncio.Queue()
    task = asyncio.create_task(_produce(turn, worker, model, storage, queue))
    try:
        while (event := await queue.get()) is not None:
            yield sse_event(event)
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def stream_workflow(turn: ChatTurn):
    run_id = turn.initial["run_id"]
    try:
        with executing_run(run_id):
            async for event in stream_workflow_events(turn.initial):
                if event.get("type") == "content":
                    turn.response += event.get("content", "")
                yield sse_event(event)
    except AgentCircuitOpen as exc:
        turn.response = str(exc)
        yield sse_event({"type": "content", "content": turn.response})
        return

    state = await get_run_state(run_id)
    yield sse_event(
        {
            "type": "workflow",
            "run_id": run_id,
            "status": state.get("run_status"),
            "checkpoint_id": state.get("checkpoint_id"),
            "last_error": state.get("last_error"),
            "interrupts": state.get("interrupts", []),
            "resumable": state.get("resumable", False),
        }
    )
    if not turn.response and state.get("last_error"):
        turn.response = state["last_error"]["message"]
        yield sse_event({"type": "content", "content": turn.response})
    turn.finish_workflow(state)
