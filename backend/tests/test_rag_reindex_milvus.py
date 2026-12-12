"""Opt-in migration test. Only creates and removes UUID-named test collections."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from document_versions import DocumentVersionStore
from embedding import EmbeddingService
from milvus_client import MilvusManager
from rag_reindex import rebuild_sparse


@unittest.skipUnless(
    os.environ.get("MILVUS_INTEGRATION") == "1", "requires local Milvus"
)
class SparseMigrationMilvusTests(unittest.TestCase):
    def test_rebuild_keeps_only_active_rows_and_preserves_original(self):
        with tempfile.TemporaryDirectory() as directory:
            self.check_migration(Path(directory))

    def check_migration(self, root):
        source, target = MilvusManager(), MilvusManager()
        prefix = "agent_sparse_test_" + uuid4().hex
        source.collection_name = prefix + "_src"
        target.collection_name = prefix + "_dst"
        versions = DocumentVersionStore(root / "versions.sqlite")
        versions.prepare("guide.txt")
        versions.activate("guide.txt", "abc")
        state = root / "v2.json"
        fields = {
            "dense_embedding": [1.0, 0.0, 0.0, 0.0],
            "sparse_embedding": {1: 1.0},
            "filename": "guide.txt",
            "file_type": "TXT",
            "file_path": "",
            "page_number": 1,
            "chunk_idx": 0,
            "chunk_level": 3,
            "parent_chunk_id": "",
            "root_chunk_id": "",
        }

        def migrate(apply):
            return rebuild_sparse(
                source,
                target.collection_name,
                state,
                versions=versions,
                apply=apply,
                batch_size=1,
            )

        try:
            source.init_collection(dense_dim=4, require_new=True)
            source.insert(
                [
                    {**fields, "text": "deleted", "chunk_id": "guide.txt::old"},
                    {
                        **fields,
                        "text": "E1002",
                        "chunk_id": "vabc::guide.txt::new",
                        "document_version": "abc",
                    },
                    {
                        **fields,
                        "text": "E1001",
                        "chunk_id": "other.txt::old",
                        "filename": "other.txt",
                    },
                ]
            )
            source._call(lambda client: client.load_collection(source.collection_name))
            self.assertFalse(migrate(False)["created"])
            self.assertFalse(state.exists())
            self.assertFalse(
                target._call(
                    lambda client: client.has_collection(target.collection_name)
                )
            )

            report = migrate(True)
            self.assertTrue(report["created"])
            self.assertEqual(report["active_leaf_count"], 2)
            self.assertEqual(report["dense_dim"], 4)
            encoder = EmbeddingService(state)
            self.assertEqual(encoder.sparse_version, 2)
            self.assertEqual(encoder.get_sparse_embedding("deleted"), {})
            for identifier in ("E1001", "E1002"):
                hits = target.hybrid_retrieve(
                    fields["dense_embedding"],
                    encoder.get_sparse_embedding(identifier),
                    top_k=2,
                    filter_expr=versions.active_filter(),
                )
                self.assertEqual(hits[0]["text"], identifier)
            with self.assertRaises(FileExistsError):
                migrate(True)
            rows = source.query(output_fields=["text"])
            self.assertCountEqual(
                [row["text"] for row in rows], ["deleted", "E1001", "E1002"]
            )
        finally:
            for manager in (source, target):
                try:
                    manager._call(
                        lambda client, name=manager.collection_name: (
                            client.drop_collection(name)
                        )
                    )
                finally:
                    manager.close()
