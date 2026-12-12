"""Exercise batch alignment and local sparse-index accounting without a server."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from embedding import EmbeddingService
from milvus_writer import MilvusWriter


class MilvusWriterTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "sparse.json"
        self.encoder = EmbeddingService(self.state)
        self.client = Mock()
        self.writer = MilvusWriter(self.encoder, self.client)
        self.docs = [
            {
                "filename": "guide.txt",
                "file_type": "TXT",
                "text": text,
                "chunk_id": str(i),
            }
            for i, text in enumerate(["Alpha 100", "Beta 200", "Gamma 300"])
        ]

    def test_truncated_dense_batch_does_not_publish_partial_document(self):
        self.encoder.increment_add_documents(["preexisting"])
        with (
            patch.object(self.encoder, "get_passage_embeddings", return_value=[[1.0]]),
            self.assertRaises(ValueError),
        ):
            self.writer.write_documents(self.docs)
        self.client.insert.assert_not_called()
        restored = EmbeddingService(self.state)
        self.assertEqual(restored._total_docs, 1)
        self.assertTrue(restored.get_sparse_embedding("preexisting"))

    def test_extra_sparse_vector_is_rejected_before_insert(self):
        with (
            patch.object(
                self.encoder,
                "get_all_embeddings",
                return_value=([[1.0]] * 3, [{0: 1.0}] * 4),
            ),
            self.assertRaises(ValueError),
        ):
            self.writer.write_documents(self.docs)
        self.client.insert.assert_not_called()
        self.assertEqual(EmbeddingService(self.state)._total_docs, 0)

    def test_insert_failure_reverts_only_unpublished_batch(self):
        self.client.insert.side_effect = [None, RuntimeError("insert failed")]
        with (
            patch.object(
                self.encoder,
                "get_passage_embeddings",
                side_effect=[[[1.0], [2.0]], [[3.0]]],
            ),
            self.assertRaisesRegex(RuntimeError, "insert failed"),
        ):
            self.writer.write_documents(self.docs, batch_size=2)
        first = self.client.insert.call_args_list[0].args[0]
        self.assertEqual([row["dense_embedding"] for row in first], [[1.0], [2.0]])
        self.assertEqual([row["chunk_id"] for row in first], ["0", "1"])
        self.assertEqual(EmbeddingService(self.state)._total_docs, 2)

    def test_invalid_batch_size_never_silently_skips_writes(self):
        for size in (0, -1):
            with self.subTest(size=size), self.assertRaises(ValueError):
                self.writer.write_documents(self.docs, batch_size=size)
        self.client.init_collection.assert_not_called()
