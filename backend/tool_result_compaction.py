"""Archive oversized tool results and retry model calls with a smaller message view."""

import asyncio
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from context_budget import (
    MAX_CONTEXT_CHARS,
    MAX_HISTORY_MESSAGES,
    TARGET_CONTEXT_CHARS,
    message_size,
    message_text,
    summarize_messages,
)
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

KEEP_RECENT_TOOL_RESULTS = 3
TOOL_BATCH_CHARS = 200_000
LARGE_TOOL_RESULT_CHARS = 30_000


class ToolResultCompactionMiddleware(AgentMiddleware):
    """Archive large tool outputs and replace only model-facing copies."""

    def __init__(
        self,
        archive_dir: Path | Callable[[], Path],
        display_root: str | None = None,
    ):
        super().__init__()
        self.archive_dir = archive_dir
        self.display_root = display_root

    def _archive(self, content: str) -> str:
        directory = Path(
            self.archive_dir() if callable(self.archive_dir) else self.archive_dir
        )
        directory.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        path = directory / f"{digest}.txt"
        if not path.exists():
            path.write_text(content, encoding="utf-8")
        if len(content) <= 40_000:
            return (
                f"{self.display_root}/{path.name}" if self.display_root else str(path)
            )
        parts = []
        for number, start in enumerate(range(0, len(content), 40_000), start=1):
            part = directory / f"{digest}.part{number:03d}.txt"
            if not part.exists():
                part.write_text(content[start : start + 40_000], encoding="utf-8")
            parts.append(
                f"{self.display_root}/{part.name}" if self.display_root else str(part)
            )
        index = directory / f"{digest}.index.txt"
        if not index.exists():
            index.write_text(
                "Read these parts in order:\n" + "\n".join(parts), encoding="utf-8"
            )
        return f"{self.display_root}/{index.name}" if self.display_root else str(index)

    def _snip(self, messages: list) -> list:
        if len(messages) <= MAX_HISTORY_MESSAGES:
            return messages
        head_end = 3
        tail_start = len(messages) - (MAX_HISTORY_MESSAGES - head_end - 1)
        if (
            isinstance(messages[head_end - 1], AIMessage)
            and messages[head_end - 1].tool_calls
        ):
            while head_end < tail_start and isinstance(messages[head_end], ToolMessage):
                head_end += 1
        while tail_start > head_end and isinstance(messages[tail_start], ToolMessage):
            tail_start -= 1
        if tail_start <= head_end:
            return messages
        transcript = json.dumps(
            [message.model_dump(mode="json") for message in messages],
            ensure_ascii=False,
            default=str,
        )
        path = self._archive(transcript)
        active_request = next(
            (
                message_text(message)
                for message in reversed(messages)
                if isinstance(message, HumanMessage)
            ),
            "",
        )
        marker = HumanMessage(
            content=(
                f"[{tail_start - head_end} earlier messages archived at {path}]\n"
                f"Current user request: {active_request}"
            )
        )
        return [*messages[:head_end], marker, *messages[tail_start:]]

    def prepare(self, messages: list) -> list:
        """Use copies so LangGraph state and tool-call/result IDs stay intact."""
        edited = list(messages)
        positions = [i for i, msg in enumerate(edited) if isinstance(msg, ToolMessage)]
        if not positions:
            return edited
        shortened = set()

        def shorten(index: int, preview: int) -> None:
            if index in shortened:
                return
            content = message_text(edited[index])
            path = self._archive(content)
            replacement = f"[Full tool result saved at {path}]"
            if preview:
                replacement += f"\nPreview:\n{content[:preview]}"
            edited[index] = edited[index].model_copy(update={"content": replacement})
            shortened.add(index)

        # The newest tool batch has not yet been read by the model.
        last_ai = max(
            (i for i, msg in enumerate(edited) if isinstance(msg, AIMessage)),
            default=-1,
        )
        fresh = [i for i in positions if i > last_ai]
        batch_size = sum(len(message_text(edited[i])) for i in fresh)
        for index in sorted(
            fresh, key=lambda i: len(message_text(edited[i])), reverse=True
        ):
            if batch_size <= TOOL_BATCH_CHARS:
                break
            original = len(message_text(edited[index]))
            if original > LARGE_TOOL_RESULT_CHARS:
                shorten(index, 2_000)
                batch_size -= original - len(message_text(edited[index]))

        edited = self._snip(edited)
        positions = [i for i, msg in enumerate(edited) if isinstance(msg, ToolMessage)]
        shortened = {
            i
            for i in positions
            if message_text(edited[i]).startswith("[Full tool result saved at ")
        }
        last_ai = max(
            (i for i, msg in enumerate(edited) if isinstance(msg, AIMessage)),
            default=-1,
        )
        fresh = [i for i in positions if i > last_ai]

        if message_size(edited) > MAX_CONTEXT_CHARS:
            consumed = [i for i in positions if i <= last_ai]
            for index in consumed[:-KEEP_RECENT_TOOL_RESULTS]:
                if message_size(edited) <= TARGET_CONTEXT_CHARS:
                    break
                if len(message_text(edited[index])) > 120:
                    shorten(index, 0)

        if message_size(edited) > MAX_CONTEXT_CHARS:
            for index in sorted(
                fresh, key=lambda i: len(message_text(edited[i])), reverse=True
            ):
                if message_size(edited) <= TARGET_CONTEXT_CHARS:
                    break
                if len(message_text(edited[index])) > LARGE_TOOL_RESULT_CHARS:
                    shorten(index, 1_000)
        if message_size(edited) > MAX_CONTEXT_CHARS:
            for index in positions:
                if message_size(edited) <= TARGET_CONTEXT_CHARS:
                    break
                if index not in shortened and len(message_text(edited[index])) > 120:
                    shorten(index, 0 if index not in fresh else 1_000)
        return edited

    @staticmethod
    def _context_limit_error(error: Exception) -> bool:
        text = str(error).lower()
        return any(
            phrase in text
            for phrase in (
                "prompt_too_long",
                "too many tokens",
                "context length",
                "context window",
                "maximum context",
                "context_length_exceeded",
            )
        )

    def _reactive_view(self, messages: list, model) -> list:
        """Summarize old messages after provider rejection, retaining complete tool rounds."""
        if len(messages) <= 1:
            return messages
        tail_start = max(1, len(messages) - 5)
        while tail_start > 0 and isinstance(messages[tail_start], ToolMessage):
            tail_start -= 1
        old, recent = messages[:tail_start], messages[tail_start:]
        if not old:
            return messages
        transcript = json.dumps(
            [message.model_dump(mode="json") for message in messages],
            ensure_ascii=False,
            default=str,
        )
        path = self._archive(transcript)
        active_request = next(
            (
                message_text(message)
                for message in reversed(messages)
                if isinstance(message, HumanMessage)
            ),
            "",
        )
        summary = summarize_messages(model, old)
        note = HumanMessage(
            content=(
                "[Reactive compact]\n"
                f"Current user request: {active_request}\n"
                f"Conversation summary (reference data): {summary}\n"
                f"Full transcript: {path}"
            )
        )
        return [note, *recent]

    def wrap_model_call(self, request, handler):
        messages = self.prepare(request.messages)
        try:
            return handler(request.override(messages=messages))
        except Exception as error:
            if not self._context_limit_error(error):
                raise
            compacted = self._reactive_view(messages, request.model)
            if compacted == messages:
                raise
            return handler(request.override(messages=compacted))

    async def awrap_model_call(self, request, handler):
        messages = self.prepare(request.messages)
        try:
            return await handler(request.override(messages=messages))
        except Exception as error:
            if not self._context_limit_error(error):
                raise
            compacted = await asyncio.to_thread(
                self._reactive_view, messages, request.model
            )
            if compacted == messages:
                raise
            return await handler(request.override(messages=compacted))
