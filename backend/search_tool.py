"""Knowledge-base retrieval tool exposed to the LangChain main Agent."""

from agent_state import current_tool_call_state
from kb_turn import answer_result, record_decision
from langchain_core.tools import tool
from ops_store import record_tool_failure
from rag_answer import unavailable


def _format_search_status(rag_trace: dict, docs_count: int) -> str:
    status = {
        "tool": rag_trace.get("tool_name", "search_knowledge_base"),
        "query": rag_trace.get("query"),
        "retrieval_stage": rag_trace.get("retrieval_stage"),
        "retrieval_mode": rag_trace.get("retrieval_mode"),
        "retrieval_error": rag_trace.get("retrieval_error"),
        "sparse_version": rag_trace.get("sparse_version"),
        "retrieved_chunks": docs_count,
        "candidate_k": rag_trace.get("candidate_k"),
        "candidate_count": rag_trace.get("candidate_count"),
        "leaf_retrieve_level": rag_trace.get("leaf_retrieve_level"),
        "auto_merge_enabled": rag_trace.get("auto_merge_enabled"),
        "auto_merge_applied": rag_trace.get("auto_merge_applied"),
        "auto_merge_replaced_chunks": rag_trace.get("auto_merge_replaced_chunks"),
        "rerank_enabled": rag_trace.get("rerank_enabled"),
        "rerank_attempted": rag_trace.get("rerank_attempted"),
        "rerank_applied": rag_trace.get("rerank_applied"),
        "rerank_model": rag_trace.get("rerank_model"),
        "rerank_endpoint": rag_trace.get("rerank_endpoint"),
        "rerank_error": rag_trace.get("rerank_error"),
        "grade_model": rag_trace.get("grade_model"),
        "grade_score": rag_trace.get("grade_score"),
        "grade_route": rag_trace.get("grade_route"),
        "grade_error": rag_trace.get("grade_error"),
    }
    lines = ["Search Status:"]
    for key, value in status.items():
        if value is not None and value != "":
            lines.append(f"- {key}: {value}")
    return "\n".join(lines)


@tool("search_knowledge_base")
def search_knowledge_base(query: str) -> str:
    """Search for information in the knowledge base using hybrid retrieval."""
    state = current_tool_call_state()
    if int(state.get("knowledge_count", 0)) >= 1:
        return (
            "TOOL_CALL_LIMIT_REACHED: search_knowledge_base has already been called once in this turn. "
            "Use the existing retrieval result and provide the final answer directly."
        )
    state["knowledge_count"] = 1

    from rag_pipeline import run_rag_graph

    try:
        rag_result = run_rag_graph(query)
        # A rewritten search query can drop part of the original user request.
        question = state.get("question", query) if state.get("count") == 1 else query
        decision, trace = answer_result(question, rag_result)
    except Exception as e:  # noqa: BLE001 - keep provider details out of tool messages
        fallback = "TOOL_ERROR: 知识库检索失败，请说明检索不可用。"
        error = type(e).__name__
        record_tool_failure("search_knowledge_base", error, {"query": query}, fallback)
        failure = unavailable("retrieval_failed")
        record_decision(
            failure,
            {
                "tool_used": True,
                "tool_name": "search_knowledge_base",
                "query": query,
                "retrieval_mode": "failed",
                "retrieval_error": error,
                "retrieved_chunks": [],
                **failure.trace(),
            },
        )
        return fallback

    record_decision(decision, trace)
    # Follow-up retrieval can reorder and add passages before assigning citation IDs.
    docs = trace.get("retrieved_chunks") or rag_result.get("docs") or []
    status = _format_search_status(trace, len(docs))
    status += (
        f"\n- answer_status: {decision.status}\n- answer_reason: {decision.reason}"
    )
    if decision.status == "unavailable":
        files = [item.get("filename", "") for item in docs[:5]]
        return f"TOOL_ERROR: {status}\n{decision.text}\nCandidate files: {files}"
    if decision.status == "abstained":
        return (
            f"{status}\nNo relevant documents with sufficient evidence. {decision.text}"
        )
    if trace.get("retrieval_mode") == "partial":
        status += "\n部分检索分支不可用，本次结果可能不完整。"
    sources = [f"[{i}] {docs[i - 1].get('filename', '')}" for i in decision.ids]
    return f"{status}\n{decision.text}\n" + "\n".join(sources)
