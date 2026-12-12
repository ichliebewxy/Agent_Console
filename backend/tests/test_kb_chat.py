"""Check strict knowledge answers across JSON, SSE and persisted chat history."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from delivery_fixture import DeliveryApiCase

QUESTION = "/kb 问题"
CANDIDATE = "批准时限为5秒。"


class KnowledgeChatTests(DeliveryApiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.worker = self.enterContext(patch("agent.agent", Mock()))
        self.search = self.enterContext(patch("rag_pipeline.retrieve_initial"))
        docs = [{"filename": "a.txt", "text": CANDIDATE}]
        self.search.return_value = {
            "docs": docs,
            "rag_trace": {
                "tool_used": True,
                "tool_name": "search_knowledge_base",
                "retrieval_mode": "hybrid",
                "retrieved_chunks": docs,
            },
        }
        self.model = self.enterContext(patch("rag_answer.get_model")).return_value

    async def exchange(self, session, payload):
        self.model.invoke.side_effect = [
            SimpleNamespace(content=json.dumps(payload, ensure_ascii=False)),
            SimpleNamespace(content='{"supported":true}'),
        ]
        if session == "stream":
            events = await self.stream(QUESTION, session)
            answer = "".join(e["content"] for e in events if e["type"] == "content")
            (trace,) = [e["rag_trace"] for e in events if e["type"] == "trace"]
            wire = events
        else:
            response = await self.client.post(
                "/chat",
                json={"message": QUESTION, "user_id": "u", "session_id": session},
            )
            self.assertEqual(response.status_code, 200, response.text)
            wire = response.json()
            answer, trace = wire["response"], wire["rag_trace"]

        history = await self.client.get(f"/sessions/u/{session}")
        user, assistant = history.raise_for_status().json()["messages"]
        self.assertEqual((user["type"], user["content"]), ("human", QUESTION))
        self.assertEqual((assistant["type"], assistant["content"]), ("ai", answer))
        self.assertTrue(answer.strip())
        for field in ("answer_status", "answer_reason", "citation_ids"):
            self.assertEqual(assistant["rag_trace"][field], trace[field])
        self.assertNotIn('"citations"', answer)
        self.assertNotIn('"status"', answer)
        self.assertNotIn(CANDIDATE, answer)
        self.search.assert_called_with({"question": "问题"})
        self.assertFalse(self.worker.mock_calls)
        return answer, trace, json.dumps([wire, assistant], ensure_ascii=False)

    async def test_verified_answer_and_citation_survive_reload(self):
        payload = {
            "status": "answered",
            "answer": "5秒。",
            "citations": [{"id": 1, "quote": "批准时限为5秒"}],
        }
        for session in ("sync", "stream"):
            with self.subTest(session=session):
                answer, trace, _ = await self.exchange(session, payload)
                self.assertIn("5秒。", answer)
                self.assertIn("[1]", answer)
                self.assertEqual(trace["answer_status"], "answered")
                self.assertEqual(trace["citation_ids"], [1])
        self.assertEqual(self.search.call_count, 2)
        self.assertEqual(self.model.invoke.call_count, 4)

    async def test_abstention_does_not_present_candidates_as_answers(self):
        payload = {"status": "abstained", "answer": "", "citations": []}
        for session in ("sync", "stream"):
            with self.subTest(session=session):
                answer, trace, _ = await self.exchange(session, payload)
                self.assertEqual(trace["answer_status"], "abstained")
                self.assertEqual(trace["citation_ids"], [])
                self.assertNotIn("5秒", answer)
                self.assertNotIn("[1]", answer)

    async def test_unverified_answer_is_never_sent_or_persisted(self):
        payload = {
            "status": "answered",
            "answer": "未核实正文：99秒。",
            "citations": [{"id": 1, "quote": "批准时限为99秒"}],
        }
        for session in ("sync", "stream"):
            with self.subTest(session=session):
                answer, trace, serialized = await self.exchange(session, payload)
                self.assertEqual(trace["answer_status"], "unavailable")
                self.assertEqual(trace["answer_reason"], "invalid_citation")
                self.assertEqual(trace["citation_ids"], [])
                self.assertNotIn("99秒", serialized)
                self.assertNotIn("[1]", answer)

    async def test_retrieval_failure_skips_model_and_hides_exception_details(self):
        self.search.side_effect = RuntimeError("internal-store-detail")
        for session in ("sync", "stream"):
            with self.subTest(session=session):
                _, trace, serialized = await self.exchange(session, {})
                self.assertEqual(trace["answer_status"], "unavailable")
                self.assertEqual(trace["answer_reason"], "retrieval_failed")
                self.assertEqual(trace["citation_ids"], [])
                self.assertNotIn("internal-store-detail", serialized)
                self.model.invoke.assert_not_called()
