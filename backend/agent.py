"""Construct the main agent and orchestrate one locked chat or workflow turn."""

import asyncio
from contextlib import aclosing
from dataclasses import replace

import memory_service
import plan_execute
from agent_factory import build_main_agent
from agent_state import (
    begin_rag_trace_capture,
    current_tool_call_state,
    reset_tool_call_guards,
)
from artifact_service import list_run_artifacts, list_session_artifacts
from chat_history import command_response, schedule_remember
from chat_history import messages_from_history as _messages_from_history
from chat_history import persist_response as _persist_response
from chat_history import serialize_history as _serialize_history
from chat_models import build_chat_model
from chat_stream import DONE, sse_event, stream_direct, stream_workflow
from chat_stream import chunk_text as _chunk_text
from chat_stream import message_stream_id as _message_stream_id
from chat_turn import ChatTurn, invoke_step, invoke_turn
from checkpoint_service import (
    executing_run,
    get_run_state,
    get_workflow,
    register_run,
    workflow_config,
)
from context_compaction import compact_session_history
from conversation_storage import ConversationStorage
from goal_mode import (
    AgentCircuitOpen,
    agent_cycle_budget,
    prepare_goal_request,
)
from kb_turn import question_for
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from resource_context import build_resource_context
from run_metrics import current_metrics, measure
from runtime_context import (
    bind_runtime_context,
    current_runtime_context,
    session_async_lock,
)
from session_resources import SESSION_RESOURCES
from settings import PLAN_EXECUTE_ENABLED
from tool_instrumentation import instrument_tools

__all__ = [
    "_chunk_text",
    "_message_stream_id",
    "_messages_from_history",
    "_serialize_history",
    "agent",
    "chat_with_agent",
    "chat_with_agent_stream",
    "execute_workflow_step",
    "init_agent_async",
    "model",
    "storage",
]

agent = None
model = None
storage = ConversationStorage()
_INIT_LOCK = asyncio.Lock()


def _create_chat_model(temperature: float = 0.3):
    return build_chat_model(temperature=temperature)


async def init_agent_async():
    """Initialize the LangChain agent and its startup-discovered tool surface."""
    global agent, model
    async with _INIT_LOCK:
        model = _create_chat_model()
        agent = build_main_agent(
            model, create_agent=create_agent, instrument_tools=instrument_tools
        )


def _prepare_messages(user_text: str, user_id: str, session_id: str):
    """Return the model context and the untouched persisted history."""
    raw_history = storage.load(user_id, session_id)
    begin_rag_trace_capture()
    reset_tool_call_guards()
    messages = compact_session_history(
        raw_history, user_text, storage, model, user_id, session_id
    )
    return messages, raw_history


def _should_plan_execute(user_text: str, *, has_checks: bool = False) -> bool:
    if not PLAN_EXECUTE_ENABLED:
        return False
    try:
        context = current_runtime_context()
    except RuntimeError:
        context = None
    if (
        context
        and SESSION_RESOURCES.get(context.user_id, context.session_id).workspace_dir
    ):
        # Managed staging/version rollback cannot cover an existing local project.
        # Let the main agent perform multi-step project work directly.
        return False
    return has_checks or plan_execute.is_multi_step_task(user_text)


async def execute_workflow_step(instruction: str) -> dict:
    """Graph callback. Use the active worker even after tools are refreshed."""
    return await invoke_step(agent, instruction)


async def _response_artifacts(workflow, user_id, session_id):
    if workflow is None:
        return await asyncio.to_thread(list_session_artifacts, user_id, session_id)
    artifacts = await asyncio.to_thread(list_run_artifacts, workflow)
    workflow["artifacts"] = artifacts
    return artifacts


async def _prepare_turn(user_text, user_id, session_id, checks) -> ChatTurn:
    if agent is None:
        raise RuntimeError("主 Agent 尚未初始化，请先等待 init_agent_async() 完成。")
    directive = prepare_goal_request(user_text, storage, user_id, session_id, checks)
    turn = ChatTurn(user_id, session_id, user_text, directive, [], [])
    if directive.response:
        return turn
    question = question_for(user_text)
    if question is not None and (directive.checks or directive.condition):
        turn.directive = replace(
            directive, response="请先结束当前 Goal 并移除验收条件，再单独使用 /kb。"
        )
        return turn
    if question is not None:
        begin_rag_trace_capture()
        reset_tool_call_guards()
        turn.knowledge_question = question
        turn.raw_history = storage.load(user_id, session_id)
        return turn
    turn.messages, turn.raw_history = _prepare_messages(
        directive.prompt, user_id, session_id
    )
    if not directive.condition and _should_plan_execute(
        user_text, has_checks=bool(directive.checks)
    ):
        turn.start_workflow()
    else:
        if not directive.condition and not directive.checks:
            current_tool_call_state()["question"] = user_text
        # Workflow steps build their own context in the staging workspace.
        turn.messages = await build_resource_context(
            turn.messages, directive.prompt, user_id, session_id
        )
    return turn


async def _finish_turn(turn: ChatTurn, rag_trace) -> dict:
    """Save only the original conversation and the final delivery metadata."""
    artifacts = await _response_artifacts(turn.workflow, turn.user_id, turn.session_id)
    metrics = turn.workflow.get("metrics") if turn.workflow else current_metrics()
    plan = turn.plan()
    _persist_response(
        turn.user_id,
        turn.session_id,
        [*turn.raw_history, HumanMessage(content=turn.request)],
        turn.response,
        rag_trace,
        artifacts,
        plan=plan,
        workflow=turn.workflow,
        acceptance=turn.acceptance,
        metrics=metrics,
        storage=storage,
    )
    schedule_remember(memory_service, turn.user_id, turn.request, turn.session_id)
    return {
        "response": turn.response,
        "rag_trace": rag_trace,
        "artifacts": artifacts,
        "plan": plan,
        "workflow": turn.workflow,
        "acceptance": turn.acceptance,
        "metrics": metrics,
    }


async def _invoke_workflow(turn: ChatTurn):
    run_id = turn.initial["run_id"]
    await register_run(turn.initial)
    try:
        with executing_run(run_id):
            await get_workflow().ainvoke(
                turn.initial, workflow_config(run_id), durability="sync"
            )
    except AgentCircuitOpen as exc:
        turn.response = str(exc)
        return
    state = await get_run_state(run_id)
    await register_run(state)
    turn.finish_workflow(state)


async def chat_with_agent(
    user_text: str,
    user_id: str = "default_user",
    session_id: str = "default_session",
    acceptance_checks: list[dict] | None = None,
):
    async with session_async_lock(user_id, session_id):
        with agent_cycle_budget(), measure(), bind_runtime_context(user_id, session_id):
            turn = await _prepare_turn(
                user_text, user_id, session_id, acceptance_checks
            )
            if turn.directive.response:
                return command_response(
                    storage, user_text, user_id, session_id, turn.directive.response
                )
            if turn.initial is not None:
                await _invoke_workflow(turn)
            else:
                await invoke_turn(turn, agent, model, storage)
            return await _finish_turn(turn, turn.take_trace())


async def _chat_with_agent_stream_bound(
    user_text: str,
    user_id: str = "default_user",
    session_id: str = "default_session",
    acceptance_checks: list[dict] | None = None,
):
    turn = await _prepare_turn(user_text, user_id, session_id, acceptance_checks)
    if turn.directive.response:
        command_response(
            storage, user_text, user_id, session_id, turn.directive.response
        )
        yield sse_event({"type": "content", "content": turn.directive.response})
        yield DONE
        return

    stream = (
        stream_workflow(turn)
        if turn.initial is not None
        else stream_direct(turn, agent, model, storage)
    )
    async with aclosing(stream):
        async for event in stream:
            yield event
    trace = turn.take_trace()
    if turn.acceptance:
        yield sse_event({"type": "acceptance", "acceptance": turn.acceptance})
    if trace:
        yield sse_event({"type": "trace", "rag_trace": trace})
    result = await _finish_turn(turn, trace)
    if result["metrics"]:
        yield sse_event({"type": "metrics", "metrics": result["metrics"]})
    yield sse_event({"type": "artifacts", "artifacts": result["artifacts"]})
    yield DONE


async def chat_with_agent_stream(
    user_text: str,
    user_id: str = "default_user",
    session_id: str = "default_session",
    acceptance_checks: list[dict] | None = None,
):
    async with session_async_lock(user_id, session_id):
        with bind_runtime_context(user_id, session_id), agent_cycle_budget(), measure():
            stream = _chat_with_agent_stream_bound(
                user_text, user_id, session_id, acceptance_checks
            )
            async with aclosing(stream):
                async for event in stream:
                    yield event
