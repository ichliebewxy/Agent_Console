"""Only spend another retrieval on distinct, unanswered subquestions."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kb_turn import answer_result, question_for
from rag_answer import Answer, abstain, unavailable
from rag_followup import interleave, subquestions

A = {"filename": "a", "text": "甲"}
B = {"filename": "b", "text": "乙"}
C = {"filename": "c", "text": "丙"}
INPUT = {
    "docs": [A],
    "rag_trace": {"retrieval_mode": "hybrid", "retrieved_chunks": [A]},
}


class FollowupTests(unittest.TestCase):
    def setUp(self):
        from rag_utils import sparse_leaves

        self.original = sparse_leaves
        self.search = self.enterContext(patch("rag_utils.sparse_leaves"))
        self.generate = self.enterContext(patch("kb_turn.generate"))
        self.no = abstain("insufficient_evidence")

    def test_bounded_split_and_interleave(self):
        self.assertEqual(subquestions("甲？乙? 甲？"), ["甲", "乙"])
        for q in ("甲？", "甲？甲？", "甲？乙？丙？丁？"):
            self.assertEqual(subquestions(q), [])
        self.assertEqual(interleave([[A, B], [A, C], [B]]), [A, B, C])
        self.assertEqual(interleave([[A, B], [C]], limit=2), [A, C])
        self.assertIsNone(question_for("/kbook test"))
        self.assertEqual(question_for(" /KB  甲？乙？"), "甲？乙？")

    def test_followup_rechecks_original_question_and_final_sources(self):
        self.search.side_effect = [[A], [B]]
        yes = Answer("完整 [1] [2]", "answered", "supported", (1, 2))
        self.generate.side_effect = [self.no, yes]
        outcome, trace = answer_result("甲？乙？", INPUT)
        self.assertEqual(outcome, yes)
        self.assertEqual(trace["followup_queries"], ["甲", "乙"])
        self.assertEqual(trace["retrieved_chunks"], [A, B])
        self.assertEqual(self.generate.call_args.args, ("甲？乙？", [A, B]))
        self.assertEqual(trace["citation_ids"], [1, 2])
        self.assertEqual(INPUT["rag_trace"]["retrieved_chunks"], [A])

    def test_no_retry_for_outage_or_empty_candidates(self):
        for decision in (unavailable("model_unavailable"), abstain("no_candidates")):
            self.generate.return_value = decision
            self.assertEqual(answer_result("甲？乙？", INPUT)[0], decision)
        self.search.assert_not_called()

    def test_same_evidence_never_triggers_new_model_call(self):
        self.search.return_value = [A]
        self.generate.return_value = self.no
        self.assertEqual(answer_result("甲？乙？", INPUT)[0], self.no)
        self.generate.assert_called_once()

    def test_subquestions_promote_verbatim_evidence_without_losing_semantic_hits(self):
        exact = {"filename": "d", "text": "需审查构建日志。"}
        self.search.side_effect = [[A], [B, C, exact]]
        self.generate.return_value = self.no
        _, trace = answer_result("一？如何检查构建日志？", INPUT)
        self.assertEqual(trace["retrieved_chunks"], [A, exact, B, C])

    def test_single_question_can_refocus_on_leaves_instead_of_a_merged_root(self):
        self.search.return_value = [C, B]
        self.generate.return_value = self.no
        _, trace = answer_result("甲？", {"docs": [{**A, "chunk_level": 1}]})
        self.assertEqual(trace["retrieved_chunks"], [C, B])
        self.search.assert_called_once_with("甲？")

    def test_supplement_uses_only_active_leaves(self):
        import rag_utils

        with (
            patch.object(rag_utils, "_milvus_manager") as db,
            patch.object(rag_utils, "_embedding_service") as encoder,
            patch.object(
                rag_utils._document_versions, "active_filter", return_value="active"
            ),
        ):
            encoder.get_sparse_embedding.return_value = {1: 0.5}
            self.search.side_effect = self.original
            self.generate.return_value = self.no
            self.assertEqual(answer_result("甲？乙？", INPUT)[0], self.no)
        args = db.sparse_retrieve.call_args.kwargs
        self.assertIn("active", args["filter_expr"])
        self.assertIn("chunk_level", args["filter_expr"])
        self.assertEqual(args["top_k"], 15)

    def test_branch_outage_does_not_count_as_correct_refusal(self):
        self.search.side_effect = [[B], TimeoutError("private")]
        self.generate.return_value = self.no
        decision, trace = answer_result("甲？乙？", INPUT)
        self.assertEqual(decision.status, "unavailable")
        self.assertEqual(trace["retrieval_mode"], "partial")
        self.generate.assert_called_once()
