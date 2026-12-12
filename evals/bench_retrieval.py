"""Local retrieval benchmark on frozen synthetic evidence, with no model downloads."""

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter
from uuid import uuid4

DATASET = Path(__file__).with_name("retrieval_cases.json")
MODES = ("dense", "sparse_v1", "sparse_v2", "hybrid_v1", "hybrid_v2")
GROUPS = {"identifier": 1, "semantic": 1, "multi_evidence": 2, "unanswerable": 0}
TOP_K = 5


def dataset():
    items = json.loads(DATASET.read_text(encoding="utf-8"))
    if Counter(row["group"] for row in items) != {key: 15 for key in GROUPS}:
        raise ValueError("Expected 15 items per benchmark group")
    if len({row["id"] for row in items}) != len(items):
        raise ValueError("Duplicate case ID")
    documents = {}
    for row in items:
        if len(row["evidence"]) != GROUPS[row["group"]]:
            raise ValueError(f"Invalid evidence count for {row['id']}")
        row["gold"] = []
        for index, text in enumerate(row["evidence"], 1):
            key = f"{row['id']}-{index}"
            documents[key] = text
            row["gold"].append(key)
    return items, documents


def fixture(text):
    """Cheap, deterministic transport check. Does not measure model quality."""
    vector = [0.0] * 128
    for char in text.lower():
        vector[ord(char) % len(vector)] += 1.0
    norm = math.hypot(*vector)
    return [item / norm for item in vector]


def build_collection(stack, root, version, documents, vectors, queries):
    from embedding import EmbeddingService
    from milvus_client import MilvusManager

    path = root / f"v{version}.json"
    if version == 1:
        path.write_text(
            '{"version": 1, "total_docs": 0, "sum_token_len": 0, "vocab": {}, "doc_freq": {}}',
            encoding="utf-8",
        )
    encoder = EmbeddingService(path)
    if encoder.sparse_version != version:
        raise RuntimeError("Unexpected sparse encoder version")
    # Fit once on all documents. This deliberately excludes v1's batch-order bias.
    texts = list(documents.values())
    encoder.increment_add_documents(texts)
    sparse = encoder.get_sparse_embeddings(texts)
    manager = MilvusManager()
    stack.callback(manager.close)
    name = "eval_agent_retrieval_" + uuid4().hex
    manager.collection_name = name
    manager.init_collection(dense_dim=len(vectors[0]), require_new=True)
    stack.callback(manager._call, lambda client: client.drop_collection(name))
    manager.insert(
        [
            {
                "text": text,
                "filename": "synthetic.txt",
                "file_type": "TXT",
                "file_path": "",
                "page_number": i + 1,
                "chunk_idx": i,
                "chunk_id": key,
                "parent_chunk_id": "",
                "root_chunk_id": "",
                "chunk_level": 3,
                "dense_embedding": vectors[i],
                "sparse_embedding": sparse[i],
            }
            for i, (key, text) in enumerate(documents.items())
        ]
    )
    manager._call(lambda client: client.load_collection(name))
    return manager, [encoder.get_sparse_embedding(q) for q in queries]


def retrieve(indexes, mode, i, dense):
    version = 1 if mode.endswith("v1") else 2
    manager, vectors = indexes[version]
    sparse = vectors[i]
    if mode.startswith("sparse"):
        return manager.sparse_retrieve(sparse, top_k=TOP_K)
    if mode == "dense" or not sparse:
        return manager.dense_retrieve(dense, top_k=TOP_K)
    return manager.hybrid_retrieve(dense, sparse, top_k=TOP_K)


def summarize(rows, mode):
    times = sorted(r["results"][mode]["search_ms"] for r in rows)
    labeled = [r["results"][mode] for r in rows if r["gold"]]
    negatives = [r["results"][mode] for r in rows if not r["gold"]]
    result = {
        "n": len(rows),
        "answerable": len(labeled),
        "search_p95_ms": times[math.ceil(len(times) * 0.95) - 1],
    }
    if labeled:
        hits = sum(r["matched"] > 0 for r in labeled)
        result.update(
            hits_at_5=hits,
            hit_at_5=round(hits / len(labeled), 6),
            recall_at_5=round(sum(r["recall_at_5"] for r in labeled) / len(labeled), 6),
            all_evidence_at_5=sum(r["recall_at_5"] == 1 for r in labeled),
        )
    if negatives:
        result.update(
            unanswerable=len(negatives),
            negatives_with_candidates=sum(bool(r["top5"]) for r in negatives),
        )
    return result


def run_queries(items, indexes, vectors):
    for mode in MODES:
        retrieve(indexes, mode, 0, vectors[0])
    rows = []
    for i, item in enumerate(items):
        results = {}
        offset = i % len(MODES)
        for mode in MODES[offset:] + MODES[:offset]:
            started = perf_counter()
            hits = retrieve(indexes, mode, i, vectors[i])
            elapsed = (perf_counter() - started) * 1000
            ids = [hit["chunk_id"] for hit in hits]
            evidence = item["gold"]
            matched = len(set(evidence).intersection(ids))
            results[mode] = {
                "top5": ids,
                "search_ms": round(elapsed, 4),
                "matched": matched,
                "recall_at_5": matched / len(evidence) if evidence else None,
            }
        rows.append(
            {
                "id": item["id"],
                "query": item["query"],
                "group": item["group"],
                "gold": item["gold"],
                "results": results,
            }
        )
    return rows


def benchmark(args, root):
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        EMBEDDING_LOCAL_FILES_ONLY="true",
        EMBEDDING_MODEL=args.model,
        EMBEDDING_DEVICE="cpu",
        EMBEDDING_BATCH_SIZE=str(args.batch_size),
        MILVUS_HOST="127.0.0.1",
        MILVUS_PORT=str(args.port),
        BM25_STATE_PATH=str(root / "default.json"),
        TOKENIZERS_PARALLELISM="false",
    )
    sys.path.insert(0, str(DATASET.resolve().parents[1] / "backend"))
    from embedding import embedding_service

    items, documents = dataset()
    queries = [row["query"] for row in items]
    inputs = list(documents.values()) + queries
    started = perf_counter()
    vectors = (
        [fixture(text) for text in inputs]
        if args.fixture
        else embedding_service.get_embeddings(inputs)
    )
    encode_ms = round((perf_counter() - started) * 1000, 2)
    if len(vectors) != len(inputs):
        raise RuntimeError("Missing embeddings")
    with ExitStack() as stack:
        indexes = {
            version: build_collection(stack, root, version, documents, vectors, queries)
            for version in (1, 2)
        }
        rows = run_queries(items, indexes, vectors[len(documents) :])

    groups = {
        "overall": rows,
        **{group: [row for row in rows if row["group"] == group] for group in GROUPS},
    }
    return {
        "protocol": {
            "dataset": DATASET.name,
            "dataset_sha256": hashlib.sha256(
                DATASET.read_text(encoding="utf-8").encode("utf-8")
            ).hexdigest(),
            "synthetic": True,
            "fixture": args.fixture,
            "embedding_model": "fixture-char-counts"
            if args.fixture
            else Path(args.model).name,
            "device": "cpu",
            "vector_dim": len(vectors[0]),
            "documents": len(documents),
            "queries": len(queries),
            "batch_size": args.batch_size,
            "encode_ms_including_model_load": encode_ms,
            "timing": "Warm local Milvus retrieval calls, one per query and mode, excluding vectorization. Empty sparse inputs short-circuit or fall back to dense for hybrid.",
            "scoring": "Hit@5 uses any gold evidence. Recall@5 is the mean per-query evidence fraction. Both exclude unanswerable queries. No rejection threshold or answer generator.",
            "modes": "Identical dense vectors, v1/v2 each fit on all documents in one pass. RRF k=60, no rerank, expansion or parent merge.",
        },
        "summary": {
            name: {mode: summarize(group, mode) for mode in MODES}
            for name, group in groups.items()
        },
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, help="Full JSON report. Defaults to stdout"
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("EMBEDDING_MODEL") or "BAAI/bge-m3",
        help="Locally cached model ID or path",
    )
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--port", type=int, default=19530)
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="Transport smoke test, not a model benchmark",
    )
    args = parser.parse_args()
    if args.batch_size < 1 or not 1 <= args.port <= 65535:
        parser.error("Expected positive batch size and a valid loopback port")
    if args.output and args.output.resolve() == DATASET.resolve():
        parser.error("Choose a separate output file")
    with tempfile.TemporaryDirectory(prefix="agent-rag-eval-") as directory:
        report = benchmark(args, Path(directory))
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload + "\n", encoding="utf-8")
        print(json.dumps(report["summary"]["overall"], indent=2))
    else:
        print(payload)


if __name__ == "__main__":
    main()
