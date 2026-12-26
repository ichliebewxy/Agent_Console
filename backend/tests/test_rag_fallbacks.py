"""Exercise graph fallback, ranking and trace consistency without live services."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import rag_expanded
import rag_pipeline
import retrieval_steps
from rag_state import grade_prompt


def chunk(key, **metadata):
    return {"chunk_id": key, "filename": "manual.txt", "text": key, **metadata}


class GradeFallbackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(retrieval_steps, "RERANK_API_KEY", ""))
        self.search = self.enterContext(
            patch.object(rag_pipeline, "retrieve_documents")
        )
        self.search.return_value = {
            "docs": [chunk("initial")],
            "meta": {"retrieval_mode": "dense"},
        }
        self.grader = self.enterContext(patch.object(rag_pipeline, "_get_grader_model"))
        self.enterContext(
            patch.object(rag_pipeline, "_choose_strategy", return_value="hyde")
        )
        self.enterContext(
            patch.object(
                rag_pipeline, "generate_hypothetical_document", return_value=" q "
            )
        )
        self.rewrite_search = self.enterContext(
            patch.object(rag_expanded, "retrieve_documents")
        )

    def test_graph_passes_the_active_rule_to_the_grader(self):
        rule = "Require a concrete fact about {question}."
        self.grader.return_value.invoke.return_value.content = "yes"
        with patch.object(rag_pipeline, "active_rule", return_value=rule):
            result = rag_pipeline.run_rag_graph("q")
        self.grader.return_value.invoke.assert_called_once_with(
            [{"role": "user", "content": grade_prompt("q", result["context"], rule)}]
        )
        self.assertEqual(result["rag_trace"]["grade_route"], "generate_answer")

    def test_only_explicit_negative_grades_discard_the_initial_evidence(self):
        for content, grade in (
            ("not sure", "unknown"),
            ("yesterday", "unknown"),
            ([{"text": None}, {"text": " YES "}], "yes"),
            (" NO ", "no"),
        ):
            with self.subTest(content=content):
                self.grader.return_value.invoke.return_value.content = content
                result = rag_pipeline.run_rag_graph("q")
                self.assertEqual(result["rag_trace"]["grade_score"], grade)
                self.assertEqual(bool(result["docs"]), grade != "no")
                self.assertEqual(bool(result["context"]), grade != "no")
        self.rewrite_search.assert_not_called()

    def test_grading_failure_keeps_evidence_without_exposing_provider_payload(self):
        for failure in (self.grader, self.grader.return_value.invoke):
            with (
                self.subTest(failure=failure),
                patch.object(
                    failure, "side_effect", RuntimeError("private provider payload")
                ),
                patch.object(rag_pipeline, "emit_rag_step") as emit,
            ):
                result = rag_pipeline.run_rag_graph("q")
                self.assertEqual(result["docs"], [chunk("initial")])
                self.assertEqual(result["rag_trace"]["grade_error"], "RuntimeError")
                self.assertNotIn(
                    "private provider payload", repr((result, emit.call_args_list))
                )
                self.assertFalse(result["rag_trace"]["rewrite_needed"])

    def test_no_distinct_rewrite_preserves_the_actual_dense_empty_route(self):
        self.search.return_value = {
            "docs": [],
            "meta": {"retrieval_mode": "dense_empty"},
        }
        result = rag_pipeline.run_rag_graph("q")
        self.search.assert_called_once()
        self.rewrite_search.assert_not_called()
        self.grader.assert_not_called()
        self.assertEqual(result["rag_trace"]["retrieval_mode"], "dense_empty")


class RankingFallbackTests(unittest.TestCase):
    def test_duplicate_leaves_neither_trigger_parent_merge_nor_consume_top_k(self):
        child = chunk("a", parent_chunk_id="p")
        with (
            patch.object(retrieval_steps, "AUTO_MERGE_THRESHOLD", 2),
            patch.object(retrieval_steps, "_parent_chunk_store") as store,
        ):
            store.get_documents_by_ids.return_value = [chunk("p")]
            for enabled in (True, False):
                with (
                    self.subTest(enabled=enabled),
                    patch.object(retrieval_steps, "AUTO_MERGE_ENABLED", enabled),
                ):
                    docs, meta = retrieval_steps.auto_merge_documents(
                        [child, dict(child), chunk("b")], top_k=2
                    )
                    self.assertEqual([d["chunk_id"] for d in docs], ["a", "b"])
                    self.assertFalse(meta["auto_merge_applied"])
            store.get_documents_by_ids.assert_not_called()
        self.assertNotIn("rrf_rank", child)

    def test_overlapping_chunks_share_a_vote_only_on_the_same_page(self):
        leaf = chunk("a", page_number=1, chunk_level=3)
        overlap = {**leaf, "chunk_id": "b", "parent_chunk_id": "different"}
        next_page = {**leaf, "chunk_id": "c", "page_number": 2}
        another = {**leaf, "chunk_id": "d", "filename": "second.txt"}
        rows = [leaf, overlap, next_page, another]
        unique = retrieval_steps.dedupe_retrieved_docs(rows)
        self.assertEqual([doc["chunk_id"] for doc in unique], ["a", "c", "d"])
        self.assertEqual(
            rag_expanded.fuse_branches([rows, [overlap]]),
            rag_expanded.fuse_branches([[leaf, next_page, another], [leaf]]),
        )

    def test_duplicate_inside_one_branch_does_not_demote_other_votes(self):
        a, b = chunk("a"), chunk("b")
        expected = rag_expanded.fuse_branches([[a, b], [b, a]])
        actual = rag_expanded.fuse_branches([[a, a, b], [b, a]])
        self.assertEqual(actual, expected)
        self.assertNotIn("rrf_rank", a)

    def test_expansion_outage_reuses_initial_ranking_without_a_second_request(self):
        initial = [chunk("a", rerank_score=0.8)]
        with (
            patch.object(rag_expanded, "retrieve_documents") as retrieve,
            patch.object(
                rag_expanded, "rerank_documents", wraps=retrieval_steps.rerank_documents
            ) as rerank,
            patch.object(retrieval_steps, "RERANK_API_KEY", ""),
        ):
            retrieve.return_value = {"docs": [], "meta": {"retrieval_mode": "failed"}}
            result = rag_expanded.retrieve_expanded(
                {
                    "question": "q",
                    "docs": initial,
                    "expanded_query": "new",
                    "rag_trace": {"retrieval_mode": "dense", "rerank_applied": True},
                }
            )
        rerank.assert_not_called()
        self.assertEqual(result["docs"], initial)
        self.assertTrue(result["rag_trace"]["rerank_applied"])
        self.assertEqual(result["rag_trace"]["retrieval_mode"], "partial")

    def test_failed_final_rerank_never_reuses_first_round_scores(self):
        initial = [chunk("a", rerank_score=0.8)]
        with (
            patch.object(rag_expanded, "retrieve_documents") as retrieve,
            patch.multiple(
                retrieval_steps,
                RERANK_API_KEY="fixture",
                RERANK_MODEL="offline",
                RERANK_BINDING_HOST="https://example.invalid",
            ),
            patch.object(
                retrieval_steps.requests, "post", return_value=Mock(status_code=503)
            ),
        ):
            retrieve.return_value = {
                "docs": [chunk("b")],
                "meta": {"retrieval_mode": "dense"},
            }
            result = rag_expanded.retrieve_expanded(
                {
                    "question": "q",
                    "docs": initial,
                    "expanded_query": "new",
                    "rag_trace": {"retrieval_mode": "dense", "rerank_applied": True},
                }
            )
        self.assertEqual(result["rag_trace"]["rerank_error"], "HTTP 503")
        self.assertFalse(result["rag_trace"]["rerank_applied"])
        self.assertEqual([d["chunk_id"] for d in result["docs"]], ["a", "b"])
        self.assertFalse(any("rerank_score" in d for d in result["docs"]))
        self.assertEqual(initial[0]["rerank_score"], 0.8)
