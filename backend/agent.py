"""LangChain main-agent construction, chat execution, and streaming."""
import asyncio
import json
from uuid import uuid4

import memory_service
import plan_execute
from acceptance import failed_checks, run_checks
from agent_prompt import SYSTEM_PROMPT
from agent_state import (
    begin_rag_trace_capture,
    consume_tool_events,
    get_conversation_history,
    get_last_rag_context,
    reset_tool_call_guards,
)
from artifact_service import list_run_artifacts, list_session_artifacts
from chat_models import build_chat_model
from checkpoint_service import (
    executing_run,
    get_run_state,
    get_workflow,
    register_run,
    workflow_config,
)
from context_compaction import ToolResultCompactionMiddleware, compact_session_history
from conversation_storage import ConversationStorage
from core_tools import TOOLS
from event_stream import set_rag_step_queue, set_tool_step_queue
from goal_mode import (
    AgentCircuitOpen,
    AgentCycleLimitMiddleware,
    agent_cycle_budget,
    prepare_goal_request,
    run_goal_loop,
)
from langchain.agents import create_agent
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    SystemMessage,
)
from memory_scope import resolve_memory_access
from resource_context import build_resource_context
from run_metrics import accumulate, current_metrics, measure
from runtime_context import (
    active_workspace_dir,
    bind_runtime_context,
    current_runtime_context,
    session_async_lock,
)
from session_resources import SESSION_RESOURCES
from settings import AGENT_TOOL_CALL_LIMIT, PLAN_EXECUTE_ENABLED
from subagents import build_subagent_tools
from tool_instrumentation import instrument_tools
from workflow_state import initial_workflow_state
from workflow_stream import stream_workflow_events

agent = None
model = None
storage = ConversationStorage()
_INIT_LOCK = asyncio.Lock()
_AGENT_RECURSION_LIMIT = AGENT_TOOL_CALL_LIMIT * 2 + 8


def _create_chat_model(temperature: float = 0.3):
    return build_chat_model(temperature=temperature)


async def init_agent_async():
    """Initialize the LangChain agent and its startup-discovered tool surface."""
    global agent, model
    async with _INIT_LOCK:
        model = _create_chat_model()
        from core_tools import REVIEW_TOOLS
        from mcp_service import get_discovered_mcp_tools
        from search_tool import search_knowledge_base
        from skill_service import SKILL_TOOLS

        mcp_tools = get_discovered_mcp_tools()
        runtime_tools = [
            search_knowledge_base,
            *TOOLS,
            *REVIEW_TOOLS,
            *SKILL_TOOLS,
            *build_subagent_tools(model),
            *mcp_tools,
        ]
        agent = create_agent(
            model=model,
            tools=instrument_tools(runtime_tools),
            middleware=[
                ToolResultCompactionMiddleware(
                    lambda: active_workspace_dir() / ".context_tool_results",
                    display_root=".context_tool_results",
                ),
                AgentCycleLimitMiddleware(),
            ],
            system_prompt=SYSTEM_PROMPT,
            name="main_agent",
        )
        plan_execute.set_runtime_tools(runtime_tools)
        print(
            "LangChain 主 Agent 初始化完成；固定工具：知识库、"
            "bash/read_file/write_file/edit_file/glob、review、Skills/Subagent；"
            f"启动发现 MCP({len(mcp_tools)})。"
        )


def _message_text(msg) -> str:
    """把任意 LangChain 消息的内容安全地压成纯文本。"""
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content or "")


def _serialize_history(messages: list) -> list[dict]:
    """把 LangChain 消息列表转成可持久化、可跨工作流节点传递的轻量历史。"""
    return [
        {"type": getattr(msg, "type", "system"), "content": _message_text(msg)}
        for msg in messages
    ]


def _messages_from_history(history: list | None) -> list:
    """把序列化的历史还原为 LangChain 消息列表。"""
    messages = []
    for item in history or []:
        if not isinstance(item, dict):
            continue
        content = item.get("content", "")
        kind = item.get("type", "ai")
        if kind == "human":
            messages.append(HumanMessage(content=content))
        elif kind == "system":
            messages.append(SystemMessage(content=content))
        else:
            messages.append(AIMessage(content=content))
    return messages


def _prepare_messages(user_text: str, user_id: str, session_id: str):
    """Return the model context and the untouched persisted history."""
    raw_history = storage.load(user_id, session_id)
    begin_rag_trace_capture()
    reset_tool_call_guards()
    messages = compact_session_history(raw_history, user_text, storage, model, user_id, session_id)
    return messages, raw_history


def _schedule_remember(user_id: str, user_message: str, session_id: str) -> None:
    """仅将有跨会话价值的信息异步写入长期记忆。"""
    if (
        not memory_service.is_enabled()
        or not memory_service.is_long_term_memory_candidate(user_message)
    ):
        return

    resources = SESSION_RESOURCES.get(user_id, session_id)
    scope, namespace = resolve_memory_access(user_id, session_id, resources).write

    async def _run():
        try:
            await asyncio.to_thread(
                memory_service.remember_conversation,
                namespace,
                user_message,
                session_id,
                scope,
            )
        except Exception as exc:
            print(f"[memory] 写入长期记忆失败: {exc}")

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_run())
    except RuntimeError:
        pass


def _extract_response(result) -> str:
    if isinstance(result, dict):
        if "output" in result:
            return result["output"]
        if result.get("messages"):
            msg = result["messages"][-1]
            return getattr(msg, "content", str(msg))
    if hasattr(result, "content"):
        return result.content
    return str(result)


def _command_response(user_text: str, user_id: str, session_id: str, response: str) -> dict:
    history = storage.load(user_id, session_id)
    storage.save(user_id, session_id, [
        *history, HumanMessage(content=user_text), AIMessage(content=response),
    ])
    return {"response": response, "rag_trace": None, "artifacts": [], "plan": None, "workflow": None}


def _sse_event(event: dict) -> str:
    newline = chr(10)
    return "data: " + json.dumps(event, ensure_ascii=False) + newline + newline


class _RagStepQueueProxy:
    def __init__(self, queue):
        self._queue = queue

    def put_nowait(self, step):
        self._queue.put_nowait({"type": "rag_step", "step": step})


class _ToolStepQueueProxy:
    def __init__(self, queue):
        self._queue = queue

    def put_nowait(self, step):
        self._queue.put_nowait({"type": "tool_step", "step": step})


def _should_plan_execute(user_text: str, *, has_checks: bool = False) -> bool:
    if not PLAN_EXECUTE_ENABLED:
        return False
    try:
        context = current_runtime_context()
    except RuntimeError:
        context = None
    if context and SESSION_RESOURCES.get(context.user_id, context.session_id).workspace_dir:
        # Managed staging/version rollback cannot cover an existing local project.
        # Let the main agent perform multi-step project work directly.
        return False
    return has_checks or plan_execute.is_multi_step_task(user_text)


async def execute_workflow_step(instruction: str) -> dict:
    """Execute one graph step and return serializable evidence for validation."""
    reset_tool_call_guards()
    begin_rag_trace_capture()
    # 步骤执行必须携带本轮之前的会话历史，否则多轮任务会丢失起点、目的地等
    # 已在上文中确认的信息（该历史由 workflow_graph 在调用前注入 ContextVar）。
    messages = _messages_from_history(get_conversation_history())
    messages.append(HumanMessage(content=instruction))
    context = current_runtime_context()
    messages = await build_resource_context(messages, instruction, context.user_id, context.session_id)
    result = await agent.ainvoke(
        {"messages": messages},
        config={"recursion_limit": _AGENT_RECURSION_LIMIT},
    )
    rag_context = get_last_rag_context(clear=True)
    return {
        "response": _extract_response(result),
        "tool_events": consume_tool_events(),
        "rag_trace": rag_context.get("rag_trace") if rag_context else None,
    }


def _persist_response(
    user_id: str,
    session_id: str,
    messages: list,
    response: str,
    rag_trace,
    artifacts: list,
    plan: dict | None = None,
    workflow: dict | None = None,
    acceptance: dict | None = None,
    metrics: dict | None = None,
):
    messages.append(AIMessage(content=response))
    metadata = {"rag_trace": rag_trace, "artifacts": artifacts}
    if metrics is not None and workflow is None:
        metadata["metrics"] = metrics
    if plan is not None:
        metadata["plan"] = plan
    if workflow is not None:
        metadata["workflow"] = workflow
    if acceptance is not None:
        metadata["acceptance"] = acceptance
    extra = [None] * (len(messages) - 1) + [metadata]
    storage.save(user_id, session_id, messages, extra_message_data=extra)


def _goal_acceptance(directive, user_id: str, session_id: str):
    if not directive.checks:
        return None
    goal = storage.load_goal_state(user_id, session_id) or {}
    return {"kind": "goal", "goal_id": goal.get("goal_id"), "status": goal.get("status"),
            "check_results": goal.get("check_results") or []}


async def _checked_direct_turn(user_text, directive, messages):
    try:
        result = await agent.ainvoke({"messages": messages}, config={"recursion_limit": _AGENT_RECURSION_LIMIT})
    except AgentCircuitOpen as exc:
        return str(exc), {"kind": "turn", "status": "fused", "check_results": [], "request": user_text,
                          "acceptance_checks": directive.checks}
    results = await run_checks(directive.checks)
    gaps = failed_checks(results)
    response = "交付等待重做。\n" + gaps if gaps else _extract_response(result)
    return response, {"kind": "turn", "status": "waiting_user" if gaps else "completed",
                      "check_results": results, "request": user_text, "acceptance_checks": directive.checks}


async def _response_artifacts(workflow, user_id, session_id):
    if workflow is None:
        return await asyncio.to_thread(list_session_artifacts, user_id, session_id)
    artifacts = await asyncio.to_thread(list_run_artifacts, workflow)
    workflow["artifacts"] = artifacts
    return artifacts


def _new_workflow(run_id, user_id, session_id, request, messages, checks):
    state = initial_workflow_state(
        run_id, user_id, session_id, request,
        history=_serialize_history(messages[:-1]),
        acceptance_checks=checks,
    )
    # History compaction may call a model before the first graph node. Only
    # newly created workflows inherit this usage, never a resume or fork.
    usage = current_metrics()
    if usage:
        state["metrics"] = accumulate(
            {}, {**usage, "node": "prepare_context", "step_id": None, "attempt": 0}
        )
    return state


async def chat_with_agent(
    user_text: str,
    user_id: str = "default_user",
    session_id: str = "default_session",
    acceptance_checks: list[dict] | None = None,
):
    async with session_async_lock(user_id, session_id):
        with agent_cycle_budget(), measure():
            return await _chat_with_agent_locked(user_text, user_id, session_id, acceptance_checks)


async def _chat_with_agent_locked(user_text: str, user_id: str, session_id: str, acceptance_checks=None):
    if agent is None:
        raise RuntimeError("主 Agent 尚未初始化，请先等待 init_agent_async() 完成。")
    with bind_runtime_context(user_id, session_id):
        directive = prepare_goal_request(user_text, storage, user_id, session_id, acceptance_checks)
        if directive.response:
            return _command_response(user_text, user_id, session_id, directive.response)
        messages, raw_history = _prepare_messages(directive.prompt, user_id, session_id)

        workflow_data = None
        plan_data = None
        acceptance = None
        if not directive.condition and _should_plan_execute(user_text, has_checks=bool(directive.checks)):
            run_id = str(uuid4())
            initial = _new_workflow(run_id, user_id, session_id, user_text, messages, directive.checks)
            # The turn lock covers history loading, workflow mutations and
            # response persistence for this session.
            await register_run(initial)
            try:
                with executing_run(run_id):
                    await get_workflow().ainvoke(initial, workflow_config(run_id), durability="sync")
            except AgentCircuitOpen as exc:
                response = str(exc)
                rag_trace = None
            else:
                workflow_data = await get_run_state(run_id)
                await register_run(workflow_data)
                plan_data = {
                    "objective": workflow_data.get("objective", ""),
                    "steps": workflow_data.get("steps", []),
                    "reflections": [],
                }
                response = workflow_data.get("final_response", "") or (workflow_data.get("last_error") or {}).get("message", "")
                rag_trace = workflow_data.get("rag_trace")
        else:
            # Workflow steps build their own resource context inside execute_workflow_step.
            invoke_messages = await build_resource_context(messages, directive.prompt, user_id, session_id)
            output_queue = asyncio.Queue()
            set_rag_step_queue(_RagStepQueueProxy(output_queue))
            set_tool_step_queue(_ToolStepQueueProxy(output_queue))
            try:
                if directive.condition:
                    response = await run_goal_loop(
                        agent, model, directive.condition, invoke_messages,
                        storage, user_id, session_id,
                        recursion_limit=_AGENT_RECURSION_LIMIT,
                    )
                    acceptance = _goal_acceptance(directive, user_id, session_id)
                elif directive.checks:
                    response, acceptance = await _checked_direct_turn(user_text, directive, invoke_messages)
                else:
                    try:
                        result = await agent.ainvoke(
                            {"messages": invoke_messages},
                            config={"recursion_limit": _AGENT_RECURSION_LIMIT},
                        )
                        response = _extract_response(result)
                    except AgentCircuitOpen as exc:
                        response = str(exc)
            finally:
                set_rag_step_queue(None)
                set_tool_step_queue(None)
            rag_context = get_last_rag_context(clear=True)
            rag_trace = rag_context.get("rag_trace") if rag_context else None
        artifacts = await _response_artifacts(workflow_data, user_id, session_id)
        metrics = workflow_data.get("metrics") if workflow_data else current_metrics()
        _persist_response(
            user_id,
            session_id,
            [*raw_history, HumanMessage(content=user_text)],
            response,
            rag_trace,
            artifacts,
            plan=plan_data,
            workflow=workflow_data,
            acceptance=acceptance,
            metrics=metrics,
        )
        _schedule_remember(user_id, user_text, session_id)
        return {
            "response": response,
            "rag_trace": rag_trace,
            "artifacts": artifacts,
            "plan": plan_data,
            "workflow": workflow_data,
            "acceptance": acceptance,
            "metrics": metrics,
        }


def _chunk_text(msg: AIMessageChunk) -> str:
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


def _message_stream_id(msg: AIMessageChunk, metadata: dict) -> str | None:
    """Return a stable id for one streamed model message, when available."""
    message_id = getattr(msg, "id", None)
    if message_id:
        return str(message_id)
    graph_step = (metadata or {}).get("langgraph_step")
    return f"graph-step:{graph_step}" if graph_step is not None else None


async def _chat_with_agent_stream_bound(
    user_text: str,
    user_id: str = "default_user",
    session_id: str = "default_session",
    acceptance_checks: list[dict] | None = None,
):
    if agent is None:
        raise RuntimeError("主 Agent 尚未初始化，请先等待 init_agent_async() 完成。")
    directive = prepare_goal_request(user_text, storage, user_id, session_id, acceptance_checks)
    if directive.response:
        _command_response(user_text, user_id, session_id, directive.response)
        yield _sse_event({"type": "content", "content": directive.response})
        yield "data: [DONE]\n\n"
        return
    messages, raw_history = _prepare_messages(directive.prompt, user_id, session_id)
    use_workflow = not directive.condition and _should_plan_execute(user_text, has_checks=bool(directive.checks))
    if not use_workflow:
        invoke_messages = await build_resource_context(messages, directive.prompt, user_id, session_id)
    workflow_data = None
    plan_data = None
    acceptance = None
    workflow_run_id = str(uuid4()) if use_workflow else None

    output_queue = asyncio.Queue()
    full_response = ""

    class _RagStepProxy:
        def put_nowait(self, step):
            output_queue.put_nowait({"type": "rag_step", "step": step})

    class _ToolStepProxy:
        def put_nowait(self, step):
            output_queue.put_nowait({"type": "tool_step", "step": step})

    async def _agent_worker():
        nonlocal full_response, acceptance
        active_message_id = None
        try:
            if directive.condition:
                async def report_goal_progress(reason: str) -> None:
                    await output_queue.put({
                        "type": "plan_step",
                        "step": {
                            "icon": "↻",
                            "phase": "goal",
                            "label": "Goal 尚未满足，继续执行",
                            "detail": reason,
                        },
                    })

                full_response = await run_goal_loop(
                    agent, model, directive.condition, invoke_messages,
                    storage, user_id, session_id,
                    recursion_limit=_AGENT_RECURSION_LIMIT,
                    on_progress=report_goal_progress,
                )
                acceptance = _goal_acceptance(directive, user_id, session_id)
                await output_queue.put({"type": "content", "content": full_response})
                return
            if directive.checks:
                full_response, acceptance = await _checked_direct_turn(user_text, directive, invoke_messages)
                await output_queue.put({"type": "content", "content": full_response})
                return
            async for msg, metadata in agent.astream(
                {"messages": invoke_messages},
                stream_mode="messages",
                config={"recursion_limit": _AGENT_RECURSION_LIMIT},
            ):
                # Nested specialist model output is implementation detail. Only
                # stream the supervisor's final model node to the user.
                if metadata.get("langgraph_node") != "model":
                    continue
                if isinstance(msg, AIMessageChunk):
                    content = _chunk_text(msg)
                    if content:
                        message_id = _message_stream_id(msg, metadata)
                        if (
                            active_message_id
                            and message_id
                            and message_id != active_message_id
                        ):
                            full_response += "\n\n"
                            await output_queue.put({"type": "content_boundary"})
                        active_message_id = message_id or active_message_id
                        full_response += content
                        await output_queue.put(
                            {
                                "type": "content",
                                "content": content,
                                "message_id": message_id,
                            }
                        )
        except AgentCircuitOpen as exc:
            full_response = str(exc)
            await output_queue.put({"type": "content", "content": full_response})
        except Exception as exc:
            await output_queue.put({"type": "error", "content": str(exc)})
        finally:
            await output_queue.put(None)

    set_rag_step_queue(_RagStepProxy())
    set_tool_step_queue(_ToolStepProxy())

    agent_task = None
    try:
        if use_workflow:
            initial = _new_workflow(workflow_run_id, user_id, session_id, user_text, messages, directive.checks)
            try:
                with executing_run(workflow_run_id):
                    async for event in stream_workflow_events(initial):
                        if event.get("type") == "content":
                            full_response += event.get("content", "")
                        yield _sse_event(event)
            except AgentCircuitOpen as exc:
                full_response = str(exc)
                yield _sse_event({"type": "content", "content": full_response})
            else:
                workflow_data = await get_run_state(workflow_run_id)
                yield _sse_event({"type": "workflow", "run_id": workflow_run_id, "status": workflow_data.get("run_status"),
                                  "checkpoint_id": workflow_data.get("checkpoint_id"), "last_error": workflow_data.get("last_error"),
                                  "interrupts": workflow_data.get("interrupts", []), "resumable": workflow_data.get("resumable", False)})
                plan_data = {
                    "objective": workflow_data.get("objective", ""),
                    "steps": workflow_data.get("steps", []),
                    "reflections": [],
                }
                if not full_response and workflow_data.get("last_error"):
                    full_response = workflow_data["last_error"]["message"]
                    yield _sse_event({"type": "content", "content": full_response})
                full_response = workflow_data.get("final_response", "") or full_response
        else:
            agent_task = asyncio.create_task(_agent_worker())
            try:
                while True:
                    event = await output_queue.get()
                    if event is None:
                        break
                    yield _sse_event(event)
            except GeneratorExit:
                agent_task.cancel()
                try:
                    await agent_task
                except asyncio.CancelledError:
                    pass
                raise
    finally:
        set_rag_step_queue(None)
        set_tool_step_queue(None)
        if agent_task is not None and not agent_task.done():
            agent_task.cancel()
            try:
                await agent_task
            except asyncio.CancelledError:
                pass

    if workflow_data is not None:
        rag_trace = workflow_data.get("rag_trace")
    else:
        rag_context = get_last_rag_context(clear=True)
        rag_trace = rag_context.get("rag_trace") if rag_context else None
        if acceptance:
            yield _sse_event({"type": "acceptance", "acceptance": acceptance})
    if rag_trace:
        payload = json.dumps({"type": "trace", "rag_trace": rag_trace}, ensure_ascii=False)
        yield f"data: {payload}\n\n"
    artifacts = await _response_artifacts(workflow_data, user_id, session_id)
    metrics = workflow_data.get("metrics") if workflow_data else current_metrics()
    _persist_response(
        user_id,
        session_id,
        [*raw_history, HumanMessage(content=user_text)],
        full_response,
        rag_trace,
        artifacts,
        plan=plan_data,
        workflow=workflow_data,
        acceptance=acceptance,
        metrics=metrics,
    )
    _schedule_remember(user_id, user_text, session_id)
    if metrics:
        yield _sse_event({"type": "metrics", "metrics": metrics})
    artifact_payload = json.dumps(
        {"type": "artifacts", "artifacts": artifacts},
        ensure_ascii=False,
    )
    yield f"data: {artifact_payload}\n\n"
    yield "data: [DONE]\n\n"


async def chat_with_agent_stream(
    user_text: str,
    user_id: str = "default_user",
    session_id: str = "default_session",
    acceptance_checks: list[dict] | None = None,
):
    async with session_async_lock(user_id, session_id):
        with bind_runtime_context(user_id, session_id):
            with agent_cycle_budget(), measure():
                async for event in _chat_with_agent_stream_bound(user_text, user_id, session_id, acceptance_checks):
                    yield event
