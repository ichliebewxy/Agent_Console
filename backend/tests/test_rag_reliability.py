"""Offline regressions for lexical ranking, query expansion, and degraded paths."""

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_state
import rag_expanded
import rag_pipeline
import rag_utils
import retrieval_steps
import search_tool
from embedding import EmbeddingService
from milvus_writer import MilvusWriter
from rag_reindex import rebuild_sparse
from schemas import RagTrace


class SparseEncodingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_identifiers_versions_and_read_only_query(self):
        path = self.root / "state.json"
        service = EmbeddingService(path)
        self.assertEqual(service.sparse_version, 2)
        names = ["E1001", "E1002", "STM32F103", "STM32F407", "404"]
        self.assertEqual(service.tokenize("错Ｅ１００１"), ["错", "e1001"])
        self.assertIn("v1.2.3", service.tokenize("V1.2.3"))
        self.assertIn("404", service.tokenize("HTTP-404"))
        service.increment_add_documents(names)
        before = path.read_bytes()
        restored = EmbeddingService(path)
        self.assertEqual(
            len({tuple(restored.get_sparse_embedding(n)) for n in names}), 5
        )
        self.assertEqual(restored.get_sparse_embedding("unseen"), {})
        self.assertEqual(path.read_bytes(), before)

    def test_query_idf_applied_once_independent_of_ingestion_order_and_batch(self):
        docs = ["alpha beta", "alpha gamma gamma", "delta"]
        expected = math.log1p(1.5 / 2.5)
        for index, (order, size) in enumerate(((docs, 1), (docs[::-1], 2), (docs, 3))):
            with self.subTest(order=order, batch_size=size):
                service = EmbeddingService(self.root / f"{index}.json")
                service.get_passage_embeddings = lambda texts: [[1.0] for _ in texts]
                stored = {}
                manager = Mock()
                manager.insert.side_effect = lambda rows, results=stored: (
                    results.update((r["text"], r["sparse_embedding"]) for r in rows)
                )
                writer = MilvusWriter(service, manager)
                with patch("milvus_writer.safe_print"):
                    writer.write_documents(
                        [
                            {"text": text, "filename": "f", "file_type": "TXT"}
                            for text in order
                        ],
                        batch_size=size,
                    )
                query = service.get_sparse_embedding("alpha")
                for text in docs:
                    ip = sum(
                        stored[text].get(i, 0) * weight for i, weight in query.items()
                    )
                    self.assertAlmostEqual(ip, expected if "alpha" in text else 0)
                service.increment_remove_documents(["delta"])
                self.assertAlmostEqual(
                    next(iter(service.get_sparse_embedding("alpha").values())),
                    math.log1p(0.5 / 2.5),
                )
                service.increment_add_documents(["delta"])
                self.assertEqual(service.get_sparse_embedding("alpha"), query)

    def test_v1_state_keeps_legacy_vectors_and_token_ids(self):
        path = self.root / "v1.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "vocab": {"e": 5, "alpha": 7},
                    "doc_freq": {"e": 1, "alpha": 1},
                    "total_docs": 1,
                    "sum_token_len": 2,
                }
            ),
            encoding="utf-8",
        )
        service = EmbeddingService(path)
        self.assertEqual(service.tokenize("E1001 alpha"), ["e", "alpha"])
        self.assertEqual(
            service.get_sparse_embeddings(["E1001 alpha"]),
            [service.get_sparse_embedding("E1001 alpha")],
        )
        self.assertAlmostEqual(
            service.get_sparse_embedding("E1001 alpha")[5], math.log(4 / 3)
        )
        service.increment_add_documents(["beta"])
        reloaded = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(reloaded["version"], 1)
        self.assertEqual(reloaded["vocab"], {"e": 5, "alpha": 7, "beta": 8})

    def test_rebuild_refuses_existing_files_or_collection(self):
        source = Mock(collection_name="old")
        state = self.root / "keep.json"
        with self.assertRaises(ValueError):
            rebuild_sparse(source, "old", state, apply=True)
        state.write_text("keep", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            rebuild_sparse(source, "new", state, apply=True)
        source._call.assert_not_called()
        self.assertEqual(state.read_text(encoding="utf-8"), "keep")
        source._call.return_value = True
        with self.assertRaises(FileExistsError):
            rebuild_sparse(source, "new", self.root / "new.json", apply=True)


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                rag_utils._document_versions, "active_filter", return_value="active"
            )
        )
        self.enterContext(patch.object(rag_utils, "record_tool_failure"))
        self.enterContext(patch.object(retrieval_steps, "RERANK_API_KEY", ""))
        agent_state.reset_tool_call_guards()
        agent_state.begin_rag_trace_capture()
        self.addCleanup(agent_state.get_last_rag_context)
        self.addCleanup(agent_state.reset_tool_call_guards)

    def test_oov_query_uses_only_dense_with_active_filter(self):
        with (
            patch.object(rag_utils, "_milvus_manager") as manager,
            patch.object(rag_utils, "_embedding_service") as encoder,
        ):
            encoder.sparse_version = 2
            encoder.get_sparse_embedding.return_value = {}
            encoder.get_query_embeddings.return_value = [[1.0]]
            manager.dense_retrieve.return_value = [{"text": "match"}]
            result = rag_utils.retrieve_documents("OOV")
        self.assertEqual(result["meta"]["retrieval_mode"], "dense")
        self.assertIn("active", manager.dense_retrieve.call_args.kwargs["filter_expr"])
        manager.hybrid_retrieve.assert_not_called()

    def test_outage_is_a_tool_error_and_does_not_trigger_rewrites(self):
        with (
            patch.object(
                rag_utils, "_search_local", side_effect=ConnectionError("offline")
            ) as search,
            patch.object(rag_pipeline, "_choose_strategy") as route,
        ):
            answer = search_tool.search_knowledge_base.invoke({"query": "test"})
        self.assertTrue(answer.startswith("TOOL_ERROR:"))
        self.assertNotIn("No relevant documents", answer)
        search.assert_called_once()
        route.assert_not_called()
        trace = RagTrace(**agent_state.get_last_rag_context()["rag_trace"])
        self.assertEqual(trace.retrieval_error, "ConnectionError")
        self.assertFalse(trace.rewrite_needed)
        self.assertFalse(trace.rerank_attempted)
        self.assertIsNone(trace.rerank_error)

    def test_empty_search_still_tries_one_distinct_rewrite(self):
        with (
            patch.object(rag_utils, "_search_local", return_value=[]) as search,
            patch.object(rag_pipeline, "_choose_strategy", return_value="step_back"),
            patch.object(
                rag_pipeline,
                "step_back_expand",
                return_value={"expanded_query": "again"},
            ),
        ):
            answer = search_tool.search_knowledge_base.invoke({"query": "test"})
        self.assertIn("No relevant documents", answer)
        self.assertEqual([c.args[0] for c in search.call_args_list], ["test", "again"])

    def test_complex_retrieval_preserves_partial_and_total_failures(self):
        outage = {
            "docs": [],
            "meta": {"retrieval_mode": "failed", "retrieval_error": "TimeoutError"},
        }
        success = {"docs": [{"chunk_id": "a"}], "meta": {"retrieval_mode": "dense"}}
        for branches, mode in (
            ((success, outage), "partial"),
            ((outage, success), "partial"),
            ((outage, outage), "failed"),
        ):
            with (
                self.subTest(mode=mode),
                patch.object(rag_expanded, "retrieve_documents", side_effect=branches),
            ):
                result = rag_expanded.retrieve_expanded(
                    {
                        "question": "q",
                        "expansion_type": "complex",
                        "hypothetical_doc": "hyde",
                        "expanded_query": "step back",
                    }
                )
                trace = result["rag_trace"]
                self.assertEqual(trace["retrieval_mode"], mode)
                self.assertIn("TimeoutError", trace["retrieval_error"])
                self.assertEqual(len(result["docs"]), int(mode == "partial"))

    def test_rrf_fuses_before_single_rerank_against_original_question(self):
        a, b, c = ({"chunk_id": value, "text": value} for value in "abc")
        branches = [[a, b, a], [c, b]]
        fused = rag_expanded.fuse_branches(branches)
        self.assertEqual([row["chunk_id"] for row in fused], ["b", "a", "c"])
        self.assertEqual(fused, rag_expanded.fuse_branches(branches[::-1]))
        with (
            patch.object(
                rag_expanded,
                "retrieve_documents",
                side_effect=[{"docs": docs, "meta": {}} for docs in branches],
            ) as retrieve,
            patch.object(
                rag_expanded, "rerank_documents", wraps=retrieval_steps.rerank_documents
            ) as rerank,
        ):
            result = rag_expanded.retrieve_expanded(
                {
                    "question": "original",
                    "expansion_type": "complex",
                    "hypothetical_doc": "hyde",
                    "expanded_query": "step back",
                }
            )
        self.assertTrue(all(not c.kwargs["rerank"] for c in retrieve.call_args_list))
        rerank.assert_called_once_with("original", fused, 5)
        self.assertEqual(result["rag_trace"]["candidate_count"], 3)

    def test_failed_rerank_never_appears_applied(self):
        self.enterContext(patch.object(retrieval_steps, "RERANK_MODEL", "offline"))
        self.enterContext(patch.object(retrieval_steps, "RERANK_API_KEY", "fixture"))
        self.enterContext(
            patch.object(
                retrieval_steps, "RERANK_BINDING_HOST", "https://example.invalid"
            )
        )
        inputs = [{"text": "a"}, {"text": "b"}]
        for status, body, err, success in (
            (503, {}, None, False),
            (200, {}, requests.Timeout("timeout"), False),
            (200, {"results": []}, None, False),
            (200, {"results": [{"index": True}]}, None, False),
            (200, {"results": [{"index": 1}, {"index": 1}]}, None, False),
            (200, {"results": [{"index": 1}]}, None, True),
        ):
            response = Mock(status_code=status)
            response.json.return_value = body
            with (
                self.subTest(status=status, body=body),
                patch.object(
                    retrieval_steps.requests,
                    "post",
                    return_value=response,
                    side_effect=err,
                ),
            ):
                docs, meta = retrieval_steps.rerank_documents("q", inputs, 1)
                self.assertTrue(meta["rerank_attempted"])
                self.assertEqual(meta["rerank_applied"], success)
                self.assertEqual(bool(meta["rerank_error"]), not success)
                self.assertEqual(docs[0]["text"], "b" if success else "a")
