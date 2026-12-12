"""Build a new sparse index from active Milvus leaf rows, reusing dense vectors.

Pause document writes first. Without --apply the command only checks the source
and destination. It never switches configuration or deletes a collection.
"""

import argparse
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from document_versions import DocumentVersionStore
from embedding import SPARSE_VERSION, EmbeddingService, embedding_service
from milvus_client import MilvusManager
from settings import LEAF_RETRIEVE_LEVEL

_FIELDS = [
    "dense_embedding",
    "text",
    "filename",
    "file_type",
    "file_path",
    "page_number",
    "chunk_idx",
    "chunk_id",
    "parent_chunk_id",
    "root_chunk_id",
    "chunk_level",
    "document_version",
]


def _leaf_filter(versions: DocumentVersionStore) -> str:
    active = versions.active_filter() if versions.path.exists() else ""
    return f"chunk_level == {LEAF_RETRIEVE_LEVEL}" + (
        f" and ({active})" if active else ""
    )


def _count(manager: MilvusManager, expr: str) -> int:
    rows = manager._call(
        lambda client: client.query(
            manager.collection_name,
            filter=expr,
            output_fields=["count(*)"],
            consistency_level="Strong",
            timeout=manager.timeout,
        )
    )
    return int(rows[0]["count(*)"])


def _copy_rows(
    source: MilvusManager,
    target: MilvusManager,
    expr: str,
    encoder: EmbeddingService,
    batch_size: int,
) -> int:
    iterator = source._call(
        lambda client: client.query_iterator(
            source.collection_name,
            filter=expr,
            output_fields=_FIELDS,
            batch_size=batch_size,
            consistency_level="Strong",
            timeout=source.timeout,
        )
    )
    copied = 0
    try:
        while batch := iterator.next():
            texts = [row["text"] for row in batch]
            encoder.increment_add_documents(texts)
            vectors = encoder.get_sparse_embeddings(texts)
            target.insert(
                [
                    {
                        **{k: row[k] for k in _FIELDS if k in row},
                        "sparse_embedding": vector,
                    }
                    for row, vector in zip(batch, vectors, strict=True)
                ]
            )
            copied += len(batch)
    finally:
        iterator.close()
    return copied


def rebuild_sparse(
    source: MilvusManager,
    target_name: str,
    state_path: Path,
    *,
    versions: DocumentVersionStore | None = None,
    apply: bool = False,
    batch_size: int = 128,
) -> dict:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,254}", target_name):
        raise ValueError("Invalid destination collection name")
    if target_name == source.collection_name or not 1 <= batch_size <= 512:
        raise ValueError("Use a different collection and a batch size in [1, 512]")
    state_path = Path(state_path).expanduser().resolve()
    if state_path.exists() or state_path == embedding_service._state_path.resolve():
        raise FileExistsError(f"Use a new BM25 state path: {state_path}")
    if source._call(
        lambda client: client.has_collection(target_name, timeout=source.timeout)
    ):
        raise FileExistsError(f"Destination collection already exists: {target_name}")

    versions = versions or DocumentVersionStore()
    dim = source._get_dense_dim()
    if not dim:
        raise ValueError("Missing source dense vector dimension")
    expr = _leaf_filter(versions)
    expected = _count(source, expr)
    report = {
        "source": source.collection_name,
        "MILVUS_COLLECTION": target_name,
        "BM25_STATE_PATH": str(state_path),
        "sparse_version": SPARSE_VERSION,
        "active_leaf_count": expected,
        "dense_dim": dim,
        "created": False,
    }
    if not apply:
        return report
    if not expected:
        raise ValueError("No active leaves to migrate")

    target = MilvusManager()
    target.collection_name = target_name
    state_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with TemporaryDirectory(dir=state_path.parent) as directory:
            staged = Path(directory) / "state.json"
            encoder = EmbeddingService(staged)
            target.init_collection(dense_dim=dim, require_new=True)
            copied = _copy_rows(source, target, expr, encoder, batch_size)
            if (
                copied != expected
                or _count(target, "") != expected
                or _leaf_filter(versions) != expr
                or _count(source, expr) != expected
            ):
                raise RuntimeError(
                    "Row counts or active versions changed. Do not switch collections."
                )
            # Publish the complete dictionary only after verification. A competing
            # writer creating this path must never have its dictionary overwritten.
            os.link(staged, state_path)
            report["created"] = True
    finally:
        target.close()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-collection", required=True)
    parser.add_argument("--target-state", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    manager = MilvusManager()
    try:
        result = rebuild_sparse(
            manager, args.target_collection, args.target_state, apply=args.apply
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        manager.close()
