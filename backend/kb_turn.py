"""Strict, single-question knowledge-base turns, independent of Agent routing."""

from agent_state import current_tool_call_state, record_rag_trace
from rag_answer import generate, unavailable
from rag_followup import supplement


def question_for(message: str) -> str | None:
    parts = message.strip().split(maxsplit=1)
    if not parts or parts[0].lower() != "/kb":
        return None
    return parts[1].strip() if len(parts) == 2 else ""


def answer_result(question, result, *, model=None):
    trace = dict(result.get("rag_trace") or {})
    docs = result.get("docs") or []
    decision = generate(question, docs, mode=trace.get("retrieval_mode"), model=model)
    if decision.reason == "insufficient_evidence":
        extra = supplement(question, docs, trace)
        if trace.get("retrieval_mode") == "partial":
            decision = unavailable("retrieval_failed")
        elif extra:
            decision = generate(question, extra, model=model)
    trace.update(decision.trace())
    return decision, trace


def strict_lookup(question, *, model=None):
    from rag_pipeline import retrieve_initial

    try:
        result = retrieve_initial({"question": question})
    except Exception as exc:  # noqa: BLE001 - expose only the error class
        failure = unavailable("retrieval_failed")
        return failure, {
            "tool_name": "search_knowledge_base",
            "tool_used": True,
            "retrieval_mode": "failed",
            "retrieval_error": type(exc).__name__,
            "query": question,
            **failure.trace(),
        }
    return answer_result(question, result, model=model)


def record_decision(decision, trace):
    record_rag_trace(trace)
    current_tool_call_state()["knowledge_decision"] = decision.text


def single_tool_reply():
    """Do not replace a response assembled from several different tools."""
    state = current_tool_call_state()
    if state.get("count") == 1:
        return state.get("knowledge_decision")
    return None
