"""One turn and its execution result, shared by JSON chat and server-sent events."""

import asyncio
from dataclasses import dataclass
from uuid import uuid4

from acceptance import failed_checks, run_checks
from agent_state import (
    begin_rag_trace_capture,
    consume_tool_events,
    get_conversation_history,
    get_last_rag_context,
    record_rag_trace,
    reset_tool_call_guards,
)
from chat_history import messages_from_history, serialize_history
from goal_mode import AgentCircuitOpen, GoalDirective, run_goal_loop
from kb_turn import single_tool_reply, strict_lookup
from langchain_core.messages import HumanMessage
from resource_context import build_resource_context
from run_metrics import accumulate, current_metrics
from runtime_context import current_runtime_context
from settings import AGENT_TOOL_CALL_LIMIT
from workflow_state import initial_workflow_state

RECURSION_LIMIT = AGENT_TOOL_CALL_LIMIT * 2 + 8


@dataclass
class ChatTurn:
    user_id: str
    session_id: str
    request: str
    directive: GoalDirective
    messages: list
    raw_history: list
    initial: dict | None = None
    workflow: dict | None = None
    acceptance: dict | None = None
    response: str = ""
    knowledge_question: str | None = None

    def start_workflow(self):
        self.initial = initial_workflow_state(
            str(uuid4()),
            self.user_id,
            self.session_id,
            self.request,
            history=serialize_history(self.messages[:-1]),
            acceptance_checks=self.directive.checks,
        )
        # Context compaction may have used the model before the first node.
        usage = current_metrics()
        if usage:
            self.initial["metrics"] = accumulate(
                {}, {**usage, "node": "prepare_context", "step_id": None, "attempt": 0}
            )

    def take_trace(self):
        if self.workflow is not None:
            return self.workflow.get("rag_trace")
        context = get_last_rag_context(clear=True)
        return context.get("rag_trace") if context else None

    def plan(self):
        if self.workflow is None:
            return None
        return {
            "objective": self.workflow.get("objective", ""),
            "steps": self.workflow.get("steps", []),
            "reflections": [],
        }

    def finish_workflow(self, state):
        self.workflow = state
        error = (state.get("last_error") or {}).get("message", "")
        self.response = state.get("final_response", "") or self.response or error


def extract_response(result) -> str:
    if isinstance(result, dict):
        if "output" in result:
            return result["output"]
        if result.get("messages"):
            msg = result["messages"][-1]
            return getattr(msg, "content", str(msg))
    if hasattr(result, "content"):
        return result.content
    return str(result)


def _goal_acceptance(storage, directive, user_id: str, session_id: str):
    if not directive.checks:
        return None
    goal = storage.load_goal_state(user_id, session_id) or {}
    return {
        "kind": "goal",
        "goal_id": goal.get("goal_id"),
        "status": goal.get("status"),
        "check_results": goal.get("check_results") or [],
    }


async def _checked_direct_turn(worker, user_text, directive, messages):
    try:
        result = await worker.ainvoke(
            {"messages": messages}, config={"recursion_limit": RECURSION_LIMIT}
        )
    except AgentCircuitOpen as exc:
        return str(exc), {
            "kind": "turn",
            "status": "fused",
            "check_results": [],
            "request": user_text,
            "acceptance_checks": directive.checks,
        }
    results = await run_checks(directive.checks)
    gaps = failed_checks(results)
    response = "交付等待重做。\n" + gaps if gaps else extract_response(result)
    return response, {
        "kind": "turn",
        "status": "waiting_user" if gaps else "completed",
        "check_results": results,
        "request": user_text,
        "acceptance_checks": directive.checks,
    }


async def invoke_turn(turn: ChatTurn, worker, model, storage, *, on_progress=None):
    """Goal and delivery checks must finish before publishing a response."""
    directive = turn.directive
    if turn.knowledge_question is not None:
        if not turn.knowledge_question:
            turn.response = "请在 /kb 后输入要查证的问题。"
            return
        decision, trace = await asyncio.to_thread(strict_lookup, turn.knowledge_question)
        record_rag_trace(trace)
        turn.response = decision.text
    elif directive.condition:
        turn.response = await run_goal_loop(
            worker,
            model,
            directive.condition,
            turn.messages,
            storage,
            turn.user_id,
            turn.session_id,
            recursion_limit=RECURSION_LIMIT,
            on_progress=on_progress,
        )
        turn.acceptance = _goal_acceptance(
            storage, directive, turn.user_id, turn.session_id
        )
    elif directive.checks:
        turn.response, turn.acceptance = await _checked_direct_turn(
            worker, turn.request, directive, turn.messages
        )
    else:
        try:
            result = await worker.ainvoke(
                {"messages": turn.messages},
                config={"recursion_limit": RECURSION_LIMIT},
            )
            turn.response = single_tool_reply() or extract_response(result)
        except AgentCircuitOpen as exc:
            turn.response = str(exc)


async def invoke_step(worker, instruction: str) -> dict:
    """Execute one graph step and return serializable evidence for validation."""
    reset_tool_call_guards()
    begin_rag_trace_capture()
    # 步骤执行必须携带本轮之前的会话历史，否则多轮任务会丢失起点、目的地等
    # 已在上文中确认的信息（该历史由 workflow_graph 在调用前注入 ContextVar）。
    messages = messages_from_history(get_conversation_history())
    messages.append(HumanMessage(content=instruction))
    context = current_runtime_context()
    messages = await build_resource_context(
        messages, instruction, context.user_id, context.session_id
    )
    result = await worker.ainvoke(
        {"messages": messages},
        config={"recursion_limit": RECURSION_LIMIT},
    )
    rag_context = get_last_rag_context(clear=True)
    return {
        "response": extract_response(result),
        "tool_events": consume_tool_events(),
        "rag_trace": rag_context.get("rag_trace") if rag_context else None,
    }
