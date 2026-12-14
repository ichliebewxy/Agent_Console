"""LangChain runtime context and short-term memory for the shared supervisor."""

from collections import OrderedDict
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from functools import cached_property

from context_budget import MAX_CONTEXT_CHARS, message_size
from langchain.agents.middleware import ModelRequest, after_agent, dynamic_prompt
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from resource_context import build_resource_context
from runtime_context import session_workspace_key


@dataclass(frozen=True)
class SessionContext:
    user_id: str
    session_id: str
    resources: str
    use_chat_thread: bool = False

    @property
    def thread_id(self) -> str:
        return chat_thread_id(self.user_id, self.session_id)


def chat_thread_id(user_id: str, session_id: str) -> str:
    return "chat:" + session_workspace_key(user_id, session_id)


async def session_context(
    query: str, user_id: str, session_id: str, *, use_chat_thread: bool = False
) -> SessionContext:
    resources = await build_resource_context([], query, user_id, session_id)
    return SessionContext(
        user_id, session_id, "\n\n".join(m.text for m in resources), use_chat_thread
    )


@dynamic_prompt
def session_prompt(request: ModelRequest) -> str:
    """Inject once per model call, outside messages, tool archives and summaries."""
    return f"{request.system_message.text}\n\n{request.runtime.context.resources}"


@after_agent
def keep_chat_reply(state, runtime):
    """Drop the tool scratchpad and provider metadata before the exit checkpoint."""
    if not runtime.context.use_chat_thread:
        return None
    messages = state["messages"]
    last_user = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    return {
        "messages": [
            RemoveMessage(id=REMOVE_ALL_MESSAGES),
            *messages[: last_user + 1],
            AIMessage(content=messages[-1].content),
        ]
    }


class SessionAgent:
    """Reuse a thread only when it matches the durable, compacted conversation.

    Callers hold the session lock. Only idle threads are eligible for eviction.
    Goal continuations and workflow steps already supply their own complete state.
    """

    def __init__(self, graph, *, max_idle: int = 32):
        self.graph = graph
        self.max_idle = max_idle
        self._idle: OrderedDict[str, None] = OrderedDict()

    @cached_property
    def _task_graph(self):
        # No chat thread. Nested steps inherit their workflow's SQLite saver.
        return self.graph.copy(update={"checkpointer": None})

    def discard(self, user_id: str, session_id: str) -> None:
        thread_id = chat_thread_id(user_id, session_id)
        self._idle.pop(thread_id, None)
        self.graph.checkpointer.delete_thread(thread_id)

    @asynccontextmanager
    async def _call(self, inputs: dict, config: dict, context: SessionContext):
        if not context.use_chat_thread:
            yield self._task_graph, inputs, {"config": config, "context": context}
            return

        thread_id = context.thread_id
        configurable = {**config.get("configurable", {}), "thread_id": thread_id}
        config = {**config, "configurable": configurable}
        messages = inputs["messages"]
        saver = self.graph.checkpointer
        self._idle.pop(thread_id, None)
        try:
            snapshot = await self.graph.aget_state(config)
            previous = snapshot.values.get("messages", [])
            if (
                previous
                and not snapshot.next
                and [(m.type, m.content) for m in previous]
                == [(m.type, m.content) for m in messages[:-1]]
            ):
                inputs = {"messages": messages[-1:]}
            else:
                saver.delete_thread(thread_id)
            yield (
                self.graph,
                inputs,
                {"config": config, "context": context, "durability": "exit"},
            )
        except BaseException:
            # Errors and cancelled streams must not seed another request.
            saver.delete_thread(thread_id)
            raise
        else:
            if message_size(messages) > MAX_CONTEXT_CHARS:
                saver.delete_thread(thread_id)
                return
            self._idle[thread_id] = None
            if len(self._idle) > self.max_idle:
                oldest, _ = self._idle.popitem(last=False)
                saver.delete_thread(oldest)

    async def ainvoke(self, inputs, *, config, context):
        async with self._call(inputs, config, context) as (graph, payload, options):
            return await graph.ainvoke(payload, **options)

    async def astream(self, inputs, *, config, context, stream_mode):
        async with self._call(inputs, config, context) as (graph, payload, options):
            stream = graph.astream(payload, stream_mode=stream_mode, **options)
            async with aclosing(stream):
                async for chunk in stream:
                    yield chunk
