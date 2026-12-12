"""One bounded pass for questions whose first retrieval lacks some evidence."""

import re
from itertools import zip_longest

from event_stream import emit_rag_step


def subquestions(question):
    parts = [part.strip() for part in re.split(r"[？?]+", question) if part.strip()]
    unique = list(dict.fromkeys(parts))
    return unique if 2 <= len(unique) <= 3 else []


def interleave(rankings, limit=5):
    """Give each question a slot before considering the second result of any one."""
    seen = set()
    combined = []
    for row in zip_longest(*rankings):
        for doc in row:
            if not doc or not doc.get("text"):
                continue
            key = (doc.get("filename"), doc.get("page_number"), doc["text"])
            if key not in seen:
                seen.add(key)
                combined.append(doc)
                if len(combined) == limit:
                    return combined
    return combined


def prefer_phrases(query, leaves):
    """Prefer verbatim phrases and break ties using the original BM25 order."""
    text = query.casefold()[:512]
    phrases = {text[i : i + 4] for i in range(len(text) - 3)}

    def matches(doc):
        chunk = doc["text"].casefold()
        return sum(part in chunk for part in phrases)

    return sorted(leaves, key=matches, reverse=True)


def supplement(question, docs, trace):
    from rag_utils import sparse_leaves

    parts = subquestions(question)
    if trace.get("retrieval_mode") in {"failed", "partial"}:
        return None
    # A large merged root can hide an otherwise relevant sentence in a single question.
    if not parts and not any(d.get("chunk_level") == 1 for d in docs):
        return None
    emit_rag_step("🔎", "证据不足，复查原文叶块", f"补充检索 {len(parts) or 1} 次")
    branches = []
    trace["followup_queries"] = []
    for part in parts or [question]:
        trace["followup_queries"].append(part)
        try:
            leaves = sparse_leaves(part)
        except Exception as exc:  # noqa: BLE001 - never expose the provider response
            trace["retrieval_mode"] = "partial"
            trace["retrieval_error"] = type(exc).__name__
            return None
        branches.append(prefer_phrases(part, leaves) if parts else leaves)
    merged = interleave([*branches, docs] if parts else branches)
    known = {(d.get("filename"), d["text"]) for d in docs}
    if not any((d.get("filename"), d["text"]) not in known for d in merged):
        return None
    trace.update(retrieval_stage="supplemented", retrieved_chunks=merged)
    return merged
