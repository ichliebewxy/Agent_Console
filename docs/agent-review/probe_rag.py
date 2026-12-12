"""Offline diagnostics for the sparse channel, reranking and retrieval failures."""

import json
import math
from types import SimpleNamespace
from unittest.mock import Mock, patch

from _offline import offline_workspace


def sparse_scores(root, order):
    """Calculate sparse IP locally from the actual writer payload, no Milvus."""
    from embedding import EmbeddingService
    from milvus_writer import MilvusWriter

    store = EmbeddingService(root / f"{order[0]}.json")
    store.get_passage_embeddings = lambda texts: [[1.0] for _ in texts]
    vectors = {}

    def insert(rows):
        for row in rows:
            vectors[row["text"]] = row["sparse_embedding"]

    writer = MilvusWriter(
        store, SimpleNamespace(init_collection=lambda: None, insert=insert)
    )
    with patch("milvus_writer.safe_print"):
        for text in order:
            writer.write_documents(
                [{"text": text, "filename": text, "file_type": "TXT"}]
            )
    query = store.get_sparse_embedding("alpha")
    return {
        name: sum(value * vec.get(index, 0) for index, value in query.items())
        for name, vec in vectors.items()
    }


def check_sparse(root):
    from embedding import EmbeddingService

    service = EmbeddingService(root / "ids.json")
    samples = ["E1001", "E1002", "STM32F103", "STM32F407", "404"]
    tokens = {sample: service.tokenize(sample) for sample in samples}
    print(json.dumps({"tokens": tokens}))
    ids_ok = all(tokens.values()) and len({tuple(t) for t in tokens.values()}) == len(
        samples
    )

    docs = ["alpha beta", "alpha gamma"]
    first = sparse_scores(root, docs)
    second = sparse_scores(root, docs[::-1])
    print(json.dumps({"forward": first, "reverse": second}, sort_keys=True))
    return ids_ok, all(math.isclose(first[doc], second[doc]) for doc in docs)


def check_rerank():
    import retrieval_steps as steps

    with (
        patch.object(steps, "RERANK_API_KEY", "offline"),
        patch.object(steps, "RERANK_MODEL", "fixture"),
        patch.object(steps, "RERANK_BINDING_HOST", "https://example.invalid"),
        patch.object(
            steps.requests, "post", return_value=Mock(status_code=503, text="offline")
        ),
    ):
        docs, meta = steps.rerank_documents("test", [{"text": "a"}, {"text": "b"}], 1)
    print(
        json.dumps(
            {
                "rerank_applied": meta["rerank_applied"],
                "error": meta["rerank_error"],
                "top": docs[0]["text"],
            }
        )
    )
    return (
        bool(meta["rerank_error"])
        and not meta["rerank_applied"]
        and docs[0]["text"] == "a"
    )


def check_outage():
    import agent_state
    import rag_pipeline
    import rag_utils
    import search_tool

    results = []
    for failure in (None, ConnectionError("fixture unavailable")):
        agent_state.reset_tool_call_guards()
        agent_state.begin_rag_trace_capture()
        with (
            patch.object(
                rag_utils, "_search_local", return_value=[], side_effect=failure
            ) as search,
            patch.object(rag_pipeline, "_choose_strategy", return_value="step_back"),
            patch.object(
                rag_pipeline,
                "step_back_expand",
                return_value={"expanded_query": "expanded"},
            ) as rewrite,
        ):
            answer = search_tool.search_knowledge_base.invoke({"query": "test"})
        trace = agent_state.get_last_rag_context()["rag_trace"]
        row = {
            "case": "outage" if failure else "empty",
            "attempts": search.call_count,
            "rewrites": rewrite.call_count,
            "mode": trace.get("retrieval_mode"),
            "tail": answer.splitlines()[-1],
        }
        print(json.dumps(row, ensure_ascii=False))
        results.append(row)
    empty, outage = results
    return outage["rewrites"] == 0 and outage["tail"] != empty["tail"]


if __name__ == "__main__":
    with offline_workspace() as directory:
        identifiers, order_invariant = check_sparse(directory)
        checks = {
            "identifiers_distinct": identifiers,
            "order_invariant": order_invariant,
            "rerank_status_accurate": check_rerank(),
            "outage_distinguished_without_rewrite": check_outage(),
        }
        print(json.dumps(checks))
    raise SystemExit(0 if all(checks.values()) else 1)
