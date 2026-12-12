"""Local hybrid retrieval orchestration."""
from typing import Any

from document_versions import DocumentVersionStore
from embedding import embedding_service as _embedding_service
from milvus_client import MilvusManager
from ops_store import record_tool_failure
from retrieval_steps import auto_merge_documents, get_rerank_endpoint, rerank_documents
from settings import (
    AUTO_MERGE_ENABLED,
    AUTO_MERGE_THRESHOLD,
    LEAF_RETRIEVE_LEVEL,
    RERANK_API_KEY,
    RERANK_BINDING_HOST,
    RERANK_MODEL,
)

_milvus_manager = MilvusManager()
_document_versions = DocumentVersionStore()


def _base_meta(candidate_k: int) -> dict[str, Any]:
    return {
        "rerank_enabled": bool(RERANK_MODEL and RERANK_API_KEY and RERANK_BINDING_HOST),
        "rerank_attempted": False,
        "rerank_applied": False,
        "rerank_model": RERANK_MODEL,
        "rerank_endpoint": get_rerank_endpoint(),
        "rerank_error": None,
        "sparse_version": _embedding_service.sparse_version,
        "retrieval_mode": "hybrid",
        "retrieval_error": None,
        "candidate_k": candidate_k,
        "candidate_count": 0,
        "leaf_retrieve_level": LEAF_RETRIEVE_LEVEL,
        "auto_merge_enabled": AUTO_MERGE_ENABLED,
        "auto_merge_applied": False,
        "auto_merge_threshold": AUTO_MERGE_THRESHOLD,
        "auto_merge_replaced_chunks": 0,
        "auto_merge_steps": 0,
    }


def _search_local(query: str, candidate_k: int, filter_expr: str, meta: dict) -> list[dict]:
    dense_embedding = _embedding_service.get_query_embeddings([query])[0]
    sparse_embedding = _embedding_service.get_sparse_embedding(query)
    if not sparse_embedding:
        meta["retrieval_mode"] = "dense"
        return _milvus_manager.dense_retrieve(
            dense_embedding=dense_embedding, top_k=candidate_k, filter_expr=filter_expr
        )
    return _milvus_manager.hybrid_retrieve(
        dense_embedding=dense_embedding,
        sparse_embedding=sparse_embedding,
        top_k=candidate_k,
        filter_expr=filter_expr,
    )


def _leaf_filter() -> str:
    level = f"chunk_level == {LEAF_RETRIEVE_LEVEL}"
    active = _document_versions.active_filter()
    return f"{level} and ({active})" if active else level


def sparse_leaves(query: str, limit: int = 15) -> list[dict]:
    """Keep exact terms visible when parent merging or fusion crowds them out."""
    return _milvus_manager.sparse_retrieve(
        _embedding_service.get_sparse_embedding(query), top_k=limit, filter_expr=_leaf_filter()
    )


def retrieve_documents(query: str, top_k: int = 5, *, rerank: bool = True) -> dict[str, Any]:
    candidate_k = max(top_k * 3, top_k)
    meta = _base_meta(candidate_k)
    try:
        retrieved = _search_local(query, candidate_k, _leaf_filter(), meta)
        merged, merge_meta = auto_merge_documents(docs=retrieved, top_k=candidate_k)
        docs, rerank_meta = rerank_documents(query, merged, top_k, apply=rerank)
        meta.update(merge_meta)
        meta.update(rerank_meta)
        if not docs:
            meta["retrieval_mode"] += "_empty"
        return {"docs": docs, "meta": meta}
    except Exception as exc:  # noqa: BLE001 - provider-specific failures must reach the trace
        record_tool_failure(
            "milvus_hybrid_retrieval",
            str(exc),
            {"query": query, "top_k": top_k},
            "Retrieval unavailable. Do not retry by rewriting the question.",
        )
        meta.update({
            "retrieval_error": type(exc).__name__,
            "retrieval_mode": "failed",
        })
        return {"docs": [], "meta": meta}
