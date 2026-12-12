"""Post-processing steps for local RAG retrieval."""
import math
from collections import defaultdict
from typing import Any

import requests
from parent_chunk_store import ParentChunkStore
from settings import (
    AUTO_MERGE_ENABLED,
    AUTO_MERGE_THRESHOLD,
    RERANK_API_KEY,
    RERANK_BINDING_HOST,
    RERANK_MODEL,
)

_parent_chunk_store = ParentChunkStore()


def get_rerank_endpoint() -> str:
    if not RERANK_BINDING_HOST:
        return ""
    host = RERANK_BINDING_HOST.strip().rstrip("/")
    return host if host.endswith("/v1/rerank") else f"{host}/v1/rerank"


def merge_to_parent_level(docs: list[dict], threshold: int = 2) -> tuple[list[dict], int]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for doc in docs:
        parent_id = (doc.get("parent_chunk_id") or "").strip()
        if parent_id:
            groups[parent_id].append(doc)

    merge_ids = [parent_id for parent_id, children in groups.items() if len(children) >= threshold]
    if not merge_ids:
        return docs, 0
    parent_docs = _parent_chunk_store.get_documents_by_ids(merge_ids)
    parent_map = {item.get("chunk_id", ""): item for item in parent_docs if item.get("chunk_id")}

    merged_docs = []
    merged_count = 0
    for doc in docs:
        parent_id = (doc.get("parent_chunk_id") or "").strip()
        if not parent_id or parent_id not in parent_map:
            merged_docs.append(doc)
            continue
        parent_doc = dict(parent_map[parent_id])
        score = doc.get("score")
        if score is not None:
            parent_doc["score"] = max(float(parent_doc.get("score", score)), float(score))
        parent_doc["merged_from_children"] = True
        parent_doc["merged_child_count"] = len(groups[parent_id])
        merged_docs.append(parent_doc)
        merged_count += 1
    return dedupe_retrieved_docs(merged_docs), merged_count


def auto_merge_documents(docs: list[dict], top_k: int) -> tuple[list[dict], dict[str, Any]]:
    meta = {
        "auto_merge_enabled": AUTO_MERGE_ENABLED,
        "auto_merge_applied": False,
        "auto_merge_threshold": AUTO_MERGE_THRESHOLD,
        "auto_merge_replaced_chunks": 0,
        "auto_merge_steps": 0,
    }
    # A repeated leaf must neither count towards a merge nor occupy a second slot.
    docs = dedupe_retrieved_docs(docs)
    if not AUTO_MERGE_ENABLED or not docs:
        return docs[:top_k], meta

    merged_docs, l3_l2 = merge_to_parent_level(docs, threshold=AUTO_MERGE_THRESHOLD)
    merged_docs, l2_l1 = merge_to_parent_level(merged_docs, threshold=AUTO_MERGE_THRESHOLD)
    merged_docs.sort(key=lambda item: item.get("score", 0.0), reverse=True)
    replaced_count = l3_l2 + l2_l1
    meta.update({
        "auto_merge_applied": replaced_count > 0,
        "auto_merge_replaced_chunks": replaced_count,
        "auto_merge_steps": int(l3_l2 > 0) + int(l2_l1 > 0),
    })
    return merged_docs[:top_k], meta


def rerank_documents(
    query: str, docs: list[dict], top_k: int, *, apply: bool = True
) -> tuple[list[dict], dict[str, Any]]:
    docs_with_rank = [{**doc, "rrf_rank": i} for i, doc in enumerate(docs, 1)]
    meta: dict[str, Any] = {
        "rerank_enabled": bool(RERANK_MODEL and RERANK_API_KEY and RERANK_BINDING_HOST),
        "rerank_attempted": False,
        "rerank_applied": False,
        "rerank_model": RERANK_MODEL,
        "rerank_endpoint": get_rerank_endpoint(),
        "rerank_error": None,
        "candidate_count": len(docs_with_rank),
    }
    if not apply or not docs_with_rank or not meta["rerank_enabled"]:
        return docs_with_rank[:top_k], meta

    payload = {
        "model": RERANK_MODEL,
        "query": query,
        "documents": [doc.get("text", "") for doc in docs_with_rank],
        "top_n": min(top_k, len(docs_with_rank)),
        "return_documents": False,
    }
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {RERANK_API_KEY}"}
    try:
        meta["rerank_attempted"] = True
        response = requests.post(meta["rerank_endpoint"], headers=headers, json=payload, timeout=15)
        if not 200 <= response.status_code < 300:
            meta["rerank_error"] = f"HTTP {response.status_code}"
            return docs_with_rank[:top_k], meta
        body = response.json()
        items = body.get("results") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items:
            meta["rerank_error"] = "empty_rerank_results"
            return docs_with_rank[:top_k], meta
        reranked = []
        seen = set()
        for item in items:
            idx = item.get("index") if isinstance(item, dict) else None
            if type(idx) is not int or not 0 <= idx < len(docs_with_rank) or idx in seen:
                meta["rerank_error"] = "invalid_rerank_index"
                return docs_with_rank[:top_k], meta
            seen.add(idx)
            doc = dict(docs_with_rank[idx])
            score = item.get("relevance_score")
            if score is not None:
                if type(score) not in (int, float) or not math.isfinite(score):
                    meta["rerank_error"] = "invalid_rerank_score"
                    return docs_with_rank[:top_k], meta
                doc["rerank_score"] = score
            reranked.append(doc)
        meta["rerank_applied"] = True
        return reranked[:top_k], meta
    except (requests.RequestException, ValueError, TypeError, OverflowError) as exc:
        # Diagnostics appear in prompts and SSE. Never include the provider payload.
        meta["rerank_error"] = type(exc).__name__
    return docs_with_rank[:top_k], meta


def evidence_key(item: dict):
    """Overlapping parents can generate distinct IDs for the exact same page text."""
    source = item.get("filename")
    page = item.get("page_number")
    text = item.get("text")
    if source and page is not None and text:
        return source, item.get("document_version"), page, text
    return item.get("chunk_id") or (source, page, text)


def dedupe_retrieved_docs(docs: list[dict]) -> list[dict]:
    deduped = []
    seen = set()
    for item in docs:
        key = evidence_key(item)
        if key in seen:
            continue
        seen.add(key)
        deduped.append({**item, "rrf_rank": len(deduped) + 1})
    return deduped
