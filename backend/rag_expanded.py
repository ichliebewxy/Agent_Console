"""Fuse expanded keyword/semantic searches and rerank against the original question."""

from collections import defaultdict

from event_stream import emit_rag_step
from rag_state import RAGState, format_docs
from rag_utils import retrieve_documents
from retrieval_steps import evidence_key, rerank_documents

_TOP_K = 5


def fuse_branches(branches: list[list[dict]], k: int = 60) -> list[dict]:
    """RRF over independent ranked lists. Each chunk gets one vote per list."""
    docs = {}
    scores = defaultdict(float)
    for branch in branches:
        seen = set()
        for doc in branch:
            key = evidence_key(doc)
            if key in seen:
                continue
            seen.add(key)
            if key not in docs:
                docs[key] = dict(doc)
                # A first-pass provider score does not describe the fused ranking.
                docs[key].pop("rerank_score", None)
            scores[key] += 1.0 / (k + len(seen))
    # Deterministic tie-breaking does not privilege whichever branch ran first.
    ordered = sorted(scores, key=lambda key: (-scores[key], str(key)))
    return [
        {**docs[key], "score": scores[key], "rrf_rank": rank}
        for rank, key in enumerate(ordered, 1)
    ]


def _branch_status(label, docs, meta):
    return {
        "name": label,
        "mode": meta.get("retrieval_mode", "hybrid"),
        "error": meta.get("retrieval_error"),
        "chunk_ids": [doc.get("chunk_id") for doc in docs],
        "candidate_count": meta.get("candidate_count"),
        "rerank_attempted": meta.get("rerank_attempted", False),
        "rerank_applied": meta.get("rerank_applied", False),
        "rerank_error": meta.get("rerank_error"),
    }


def retrieve_expanded(state: RAGState) -> RAGState:
    strategy = state.get("expansion_type") or "step_back"
    question = state["question"]
    trace = dict(state.get("rag_trace") or {})
    queries = []
    if strategy in ("hyde", "complex"):
        queries.append(("HyDE", state.get("hypothetical_doc")))
    if strategy in ("step_back", "complex"):
        queries.append(("Step-back", state.get("expanded_query")))

    initial = state.get("docs") or []
    statuses = [_branch_status("initial", initial, trace)]
    # A negative grading decision explicitly rejected the original evidence.
    retained = initial if trace.get("grade_score") != "no" else []
    rankings = []
    seen = {question.strip()}
    failures = []
    modes = set()
    for label, query in queries:
        query = (query or "").strip()
        if not query or query in seen:
            continue
        seen.add(query)
        # One rerank over the union, never against a generated hypothetical text.
        result = retrieve_documents(query, top_k=_TOP_K, rerank=False)
        docs = result["docs"]
        meta = result["meta"]
        status = _branch_status(label, docs, meta)
        statuses.append(status)
        if status["mode"] == "failed":
            failures.append(f"{label}: {status['error'] or 'unavailable'}")
            emit_rag_step("⚠️", f"{label} 检索不可用")
            continue
        emit_rag_step("🧱", f"{label} 检索完成", f"找到 {len(docs)} 个片段")
        if docs:
            rankings.append(docs)
        modes.add(status["mode"].removesuffix("_empty"))
        for key in ("auto_merge_steps", "auto_merge_replaced_chunks"):
            trace[key] = (trace.get(key) or 0) + (meta.get(key) or 0)
        trace["auto_merge_applied"] = bool(
            trace.get("auto_merge_applied") or meta.get("auto_merge_applied")
        )

    if retained and not rankings:
        # Initial results were already ranked against the same question.
        final, rerank_meta = retained[:_TOP_K], {}
    else:
        candidates = fuse_branches([retained, *rankings])
        final, rerank_meta = rerank_documents(question, candidates, _TOP_K)
    if retained or not modes:
        modes.add(statuses[0]["mode"].removesuffix("_empty"))
    if failures:
        mode = "partial" if final else "failed"
    else:
        mode = "dense" if modes == {"dense"} else "hybrid"
        if not final:
            mode += "_empty"
    if mode == "failed":
        emit_rag_step("⚠️", "扩展检索不可用，无法确认知识库是否有相关文档")
    else:
        emit_rag_step(
            "⚠️" if failures else "✅", f"扩展检索结束，共 {len(final)} 个片段"
        )
    trace.update(
        {
            **rerank_meta,
            "expanded_query": state.get("expanded_query") or question,
            "step_back_question": state.get("step_back_question", ""),
            "step_back_answer": state.get("step_back_answer", ""),
            "hypothetical_doc": state.get("hypothetical_doc", ""),
            "expansion_type": strategy,
            "retrieved_chunks": final,
            "expanded_retrieved_chunks": final,
            "retrieval_stage": "expanded",
            "retrieval_mode": mode,
            "retrieval_error": " | ".join(failures) or None,
            "retrieval_branches": statuses,
        }
    )
    return {"docs": final, "context": format_docs(final), "rag_trace": trace}
