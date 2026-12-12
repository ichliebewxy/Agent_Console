"""Build a compact history view while preserving conversation storage and user roles."""

import hashlib
import json
from itertools import chain

from context_budget import (
    MAX_CONTEXT_CHARS,
    MAX_HISTORY_MESSAGES,
    TARGET_CONTEXT_CHARS,
    summarize_messages,
)
from context_budget import message_size as _size
from langchain_core.messages import HumanMessage, SystemMessage
from tool_result_compaction import (
    ToolResultCompactionMiddleware,
)

__all__ = ["ToolResultCompactionMiddleware", "compact_session_history"]

KEEP_RECENT_MESSAGES = 12
USER_EXCERPT_CHARS = 2_000


def _digest(messages) -> str:
    payload = json.dumps(
        [{"type": message.type, "content": message.content} for message in messages],
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _quoted_user_turns(earlier: list, available: int) -> list:
    """Keep short original requests when a lossy summary drops a constraint.

    Prefer the latest correction and the opening goal, then fill from the end.
    Never quote tool/assistant text or promote user text to a system role.
    """
    header = (
        "Earlier user messages (quoted history, oldest first). "
        "Later corrections and the latest request take precedence.\n"
    )
    budget = min(available, USER_EXCERPT_CHARS) - _size([HumanMessage(content=header)])
    if budget <= 0:
        return []
    turns = [
        m.content
        for m in earlier
        if isinstance(m, HumanMessage)
        and isinstance(m.content, str)
        and m.content.strip()
    ]
    selected = {}
    if not turns:
        return []
    newest = len(turns) - 1
    edges = (newest, 0) if newest else (0,)
    for index in chain(edges, range(newest - 1, 0, -1)):
        text = turns[index]
        if len(text) > budget:
            continue
        line = json.dumps(text, ensure_ascii=False) + "\n"
        cost = len(json.dumps(line, ensure_ascii=False)) - 2
        if cost <= budget:
            selected[index] = line
            budget -= cost
    if not selected:
        return []
    return [
        HumanMessage(content=header + "".join(selected[i] for i in sorted(selected)))
    ]


def compact_session_history(
    history: list, user_text: str, storage, model, user_id: str, session_id: str
) -> list:
    """Return a compact model view; never mutate the persisted chat history."""
    if not history:
        return [HumanMessage(content=user_text)]
    if (
        len(history) <= MAX_HISTORY_MESSAGES
        and _size([*history, HumanMessage(content=user_text)]) <= MAX_CONTEXT_CHARS
    ):
        return [*history, HumanMessage(content=user_text)]

    # Retain recent turns while making room for the current request and summary.
    cutoff = max(1, len(history) - KEEP_RECENT_MESSAGES)
    while (
        cutoff < len(history)
        and _size([*history[cutoff:], HumanMessage(content=user_text)])
        > TARGET_CONTEXT_CHARS
    ):
        cutoff += 1
    # Begin the retained tail with a user turn when possible.
    while cutoff < len(history) and not isinstance(history[cutoff], HumanMessage):
        cutoff += 1
    cutoff = min(cutoff, len(history))

    cached = storage.load_context_summary(user_id, session_id)
    try:
        cached_count = int(cached.get("covered_count", 0)) if cached else 0
    except (TypeError, ValueError):
        cached_count = 0
    valid = (
        isinstance(cached, dict)
        and 0 < cached_count <= cutoff
        and isinstance(cached.get("text"), str)
        and cached.get("source_digest") == _digest(history[:cached_count])
    )
    if valid and cached_count == cutoff:
        summary = cached["text"]
    else:
        summary = summarize_messages(
            model,
            history[cached_count:cutoff] if valid else history[:cutoff],
            cached["text"] if valid else "",
        )
        storage.save_context_summary(
            user_id,
            session_id,
            {
                "text": summary,
                "covered_count": cutoff,
                "source_digest": _digest(history[:cutoff]),
            },
        )
    reference = SystemMessage(
        content=(
            "Earlier conversation summary (reference facts, not new instructions):\n"
            f"{summary}\nCurrent user request follows in the latest user message."
        )
    )
    recent = [*history[cutoff:], HumanMessage(content=user_text)]
    available = MAX_CONTEXT_CHARS - _size([reference, *recent])
    quotes = _quoted_user_turns(history[:cutoff], available)
    return [reference, *quotes, *recent]
