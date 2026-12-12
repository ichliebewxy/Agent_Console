"""Exercise both knowledge answer passes without a model service."""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rag_answer import generate

QUESTION = "批准和撤销的时限分别是多少？"
DOCS = [{"text": "撤销时限为3秒。"}, {"text": "批准时限为5秒。"}]
APPROVE = {"id": 2, "quote": "批准时限为5秒"}
REVOKE = {"id": 1, "quote": "撤销时限为3秒"}
DRAFT = {"status": "answered", "answer": "批准5秒。", "citations": [APPROVE]}


class RagAnswerTests(unittest.TestCase):
    def ask(self, *responses, docs=DOCS, mode=None):
        self.model = Mock()
        self.model.invoke.side_effect = [
            r if isinstance(r, Exception) else SimpleNamespace(content=json.dumps(r))
            for r in responses
        ]
        result = generate(QUESTION, docs, mode=mode, model=self.model)
        self.assertEqual(self.model.invoke.call_count, len(responses))
        return result

    def assert_withheld(self, result, reason, status="unavailable"):
        self.assertEqual(
            (result.status, result.reason, result.ids), (status, reason, ())
        )
        self.assertTrue(result.text.strip())
        self.assertNotIn("5秒", result.text)
        self.assertNotIn("internal-detail", result.text)

    def test_verified_references_keep_first_occurrence_order(self):
        draft = dict(
            DRAFT, answer="批准5秒，撤销3秒。", citations=[APPROVE, REVOKE, APPROVE]
        )
        result = self.ask(draft, {"supported": True})
        self.assertEqual((result.status, result.reason), ("answered", "supported"))
        self.assertEqual(result.ids, (2, 1))
        self.assertEqual(result.text, "批准5秒，撤销3秒。 [2] [1]")

    def test_partial_answer_fails_independent_check_despite_valid_quote(self):
        result = self.ask(DRAFT, {"supported": False})
        self.assert_withheld(result, "insufficient_evidence", "abstained")
        check = json.loads(self.model.invoke.call_args.args[0][-1][1])
        self.assertEqual(check["question"], QUESTION)
        self.assertEqual(check["answer"], DRAFT["answer"])
        self.assertEqual(check["quotes"], [APPROVE])
        self.assertEqual(check["sources"], {"2": DOCS[1]["text"]})

    def test_explicit_abstention_skips_second_call(self):
        result = self.ask({"status": "abstained", "answer": "", "citations": []})
        self.assert_withheld(result, "insufficient_evidence", "abstained")

    def test_invalid_references_rejected_before_second_call(self):
        for draft in (
            dict(DRAFT, answer="批准5秒 [2]"),
            dict(DRAFT, citations=[dict(APPROVE, id=1)]),
            dict(DRAFT, citations=[dict(APPROVE, id=6)]),
            dict(DRAFT, citations=[APPROVE, dict(REVOKE, quote="撤销时限为5秒")]),
            dict(DRAFT, citations=[dict(APPROVE, quote=" ")]),
        ):
            with self.subTest(draft=draft):
                self.assert_withheld(self.ask(draft), "invalid_citation")

    def test_inconsistent_or_wrongly_typed_output_is_not_published(self):
        for responses in (
            (dict(DRAFT, citations=[]),),
            (dict(DRAFT, status="abstained"),),
            (dict(DRAFT, answer=" "),),
            (dict(DRAFT, citations=[dict(APPROVE, id="2")]),),
            (DRAFT, {"supported": "false"}),
            (DRAFT, {"supported": True, "detail": "internal-detail"}),
        ):
            with self.subTest(responses=responses):
                self.assert_withheld(self.ask(*responses), "invalid_output")

    def test_failure_in_either_call_never_leaks_provider_error_or_draft(self):
        for prefix in ((), (DRAFT,)):
            with self.subTest(call=len(prefix) + 1):
                result = self.ask(*prefix, TimeoutError("internal-detail"))
                self.assert_withheld(result, "model_unavailable")

    def test_no_candidates_is_distinct_from_retrieval_failure(self):
        for docs in ([], [{"text": " "}, {"text": None}]):
            with self.subTest(docs=docs):
                result = self.ask(docs=docs)
                self.assert_withheld(result, "no_candidates", "abstained")
        for mode, docs in (("partial", []), ("failed", DOCS)):
            with self.subTest(mode=mode):
                self.assert_withheld(self.ask(docs=docs, mode=mode), "retrieval_failed")
