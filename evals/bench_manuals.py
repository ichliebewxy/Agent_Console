"""Upload public technical documents and compare leaf and merged retrieval on Milvus."""

import argparse
import asyncio
import json
import os
from contextlib import ExitStack, chdir, contextmanager
from pathlib import Path
from uuid import uuid4

if __package__:
    from . import manual_scoring as scoring
else:
    import manual_scoring as scoring


async def upload(sources):
    import httpx
    import routes_documents
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(routes_documents.router)
    counts = {}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://eval"
    ) as client:
        for filename, text in sources.items():
            response = await client.post(
                "/documents/upload",
                files={"file": (filename, text.encode(), "text/plain")},
            )
            response.raise_for_status()
            counts[filename] = response.json()["chunks_processed"]
        listing = await client.get("/documents")
        listing.raise_for_status()
        active = {d["filename"]: d["chunk_count"] for d in listing.json()["documents"]}
        if counts != active or not all(counts.values()):
            raise RuntimeError(f"Active leaf counts differ from upload: {active}")
    return counts


def location(doc, sources):
    """Persist half-open text offsets, never machine paths or version UUIDs."""
    name, text = doc["filename"], doc["text"]
    start = sources[name].index(text)
    return [name, start, start + len(text), doc["chunk_level"]]


def search_mode(query, mode):
    """Run one strategy in an isolated, single-threaded benchmark."""
    from unittest.mock import patch

    import rag_utils
    import retrieval_steps
    from embedding import embedding_service

    if mode == "dense":
        active = rag_utils._document_versions.active_filter()
        dense = rag_utils._milvus_manager.dense_retrieve(
            embedding_service.get_query_embeddings([query])[0],
            top_k=15,
            filter_expr=f"chunk_level == 3 and ({active})",
        )
        return retrieval_steps.dedupe_retrieved_docs(dense)[:5]
    if mode not in ("hybrid", "merged"):
        raise ValueError("Unknown retrieval mode")
    with patch.object(retrieval_steps, "AUTO_MERGE_ENABLED", mode == "merged"):
        found = rag_utils.retrieve_documents(query, top_k=5, rerank=False)
    if found["meta"]["retrieval_mode"] != "hybrid":
        raise RuntimeError(f"Expected hybrid search: {found['meta']['retrieval_mode']}")
    return found["docs"]


def search(query):
    return {mode: search_mode(query, mode) for mode in scoring.MODES}


@contextmanager
def manual_index(sources):
    """Build a private temporary index. Use once in a fresh CLI process."""
    if __package__:
        from .delivery_runtime import isolated_backend
    else:
        from delivery_runtime import isolated_backend

    name = "eval_agent_manuals_" + uuid4().hex
    with isolated_backend(False), ExitStack() as stack:
        os.environ.update(
            MILVUS_COLLECTION=name,
            MILVUS_HOST="127.0.0.1",
            MILVUS_PORT="19530",
            MILVUS_DENSE_DIM="1024",
            EMBEDDING_LOCAL_FILES_ONLY="true",
            EMBEDDING_MODEL="BAAI/bge-m3",
            EMBEDDING_DEVICE="cpu",
            EMBEDDING_BATCH_SIZE="16",
            LEAF_RETRIEVE_LEVEL="3",
            AUTO_MERGE_ENABLED="true",
            AUTO_MERGE_THRESHOLD="2",
            DASHSCOPE_API_KEY="",
            TRANSFORMERS_OFFLINE="1",
            TOKENIZERS_PARALLELISM="false",
        )
        stack.enter_context(chdir(Path(os.environ["BM25_STATE_PATH"]).parent))
        import rag_utils
        import routes_documents

        writer = routes_documents.milvus_manager
        reader = rag_utils._milvus_manager
        if writer.collection_name != name or reader.collection_name != name:
            raise RuntimeError("Run the benchmark in a fresh CLI process")
        stack.callback(writer.close)
        stack.callback(reader.close)
        writer.init_collection(require_new=True)
        # Drop through the most recently active client before either one closes.
        stack.callback(reader._call, lambda c: c.drop_collection(name))
        yield asyncio.run(upload(sources))


def benchmark():
    samples, sources = scoring.inputs()
    with manual_index(sources) as counts:
        rows = {}
        for item in samples:
            hits = search(item["query"])
            rows[item["id"]] = {
                mode: [location(doc, sources) for doc in docs]
                for mode, docs in hits.items()
            }
    report = {
        "sha256": scoring.digests(sources),
        "leaves": counts,
        "rankings": rows,
    }
    report["summary"] = scoring.score(samples, sources, rows)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument(
        "--output", type=Path, help="New JSON file for the live local run"
    )
    options.add_argument(
        "--verify", type=Path, help="Rescore without a model or database"
    )
    args = parser.parse_args()
    if args.verify:
        report = scoring.verify(args.verify)
    else:
        if args.output.exists():
            parser.error("Choose a new output path to preserve previous measurements")
        report = benchmark()
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
