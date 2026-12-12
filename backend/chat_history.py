"""Serialize chat history, persist turn metadata and schedule scoped memory writes."""

import asyncio

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from memory_scope import resolve_memory_access
from session_resources import SESSION_RESOURCES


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


def serialize_history(messages: list) -> list[dict]:
    """把 LangChain 消息列表转成可持久化、可跨工作流节点传递的轻量历史。"""
    return [
        {"type": getattr(msg, "type", "system"), "content": _message_text(msg)}
        for msg in messages
    ]


def messages_from_history(history: list | None) -> list:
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


def schedule_remember(
    memory_service, user_id: str, user_message: str, session_id: str
) -> None:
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
        except Exception as exc:  # noqa: BLE001 - background memory failures cannot cancel a saved turn
            print(f"[memory] 写入长期记忆失败: {exc}")

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_run())
    except RuntimeError:
        pass


def command_response(
    storage, user_text: str, user_id: str, session_id: str, response: str
) -> dict:
    history = storage.load(user_id, session_id)
    storage.save(
        user_id,
        session_id,
        [
            *history,
            HumanMessage(content=user_text),
            AIMessage(content=response),
        ],
    )
    return {
        "response": response,
        "rag_trace": None,
        "artifacts": [],
        "plan": None,
        "workflow": None,
    }


def persist_response(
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
    *,
    storage,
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
