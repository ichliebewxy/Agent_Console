"""Only publish checked knowledge answers and the sources used to verify them."""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_state import (
    begin_rag_trace_capture,
    get_last_rag_context,
    reset_tool_call_guards,
)
from delivery_fixture import DeliveryApiCase
from langchain_core.messages import AIMessageChunk
from search_tool import search_knowledge_base
from tool_instrumentation import instrument_tool


def reply(**payload):
    return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))


class KnowledgeToolTests(unittest.TestCase):
    def setUp(self):
        reset_tool_call_guards()
        begin_rag_trace_capture()
        self.addCleanup(reset_tool_call_guards)
        self.addCleanup(get_last_rag_context)
        first = {"filename": "approval.txt", "text": "批准5秒，原文甲"}
        second = {"filename": "cancel.txt", "text": "撤销3秒，原文乙"}
        self.docs = [first, second]
        graph = self.enterContext(patch("rag_pipeline.run_rag_graph"))
        graph.return_value = {
            "docs": [second],
            "rag_trace": {"retrieval_mode": "hybrid", "retrieved_chunks": [second]},
        }
        self.search = self.enterContext(patch("rag_utils.sparse_leaves"))
        self.search.side_effect = [[doc] for doc in self.docs]
        self.model = self.enterContext(patch("rag_answer.get_model")).return_value
        self.no = reply(status="abstained", answer="", citations=[])
        self.draft = reply(
            status="answered",
            answer="5秒、3秒。",
            citations=[{"id": 1, "quote": "批准5秒"}, {"id": 2, "quote": "撤销3秒"}],
        )

    def call_tool(self, *responses):
        self.model.invoke.side_effect = [self.no, *responses]
        result = search_knowledge_base.invoke({"query": "批准多久？撤销多久？"})
        self.assertNotIn("原文", result)
        self.assertNotIn("异常详情", result)
        return result

    def test_followup_uses_final_source_order_and_count(self):
        result = self.call_tool(self.draft, reply(supported=True))
        self.assertIn("retrieved_chunks: 2", result)
        self.assertIn("[1] approval.txt\n[2] cancel.txt", result)
        trace = get_last_rag_context()["rag_trace"]
        self.assertEqual(trace["retrieved_chunks"], self.docs)
        self.assertEqual(trace["citation_ids"], [1, 2])

    def test_followup_rejection_withholds_draft_and_passages(self):
        result = self.call_tool(self.draft, reply(supported=False))
        self.assertIn("answer_status: abstained", result)
        self.assertNotIn("5秒", result)

    def test_followup_model_failure_hides_draft_and_reports_final_filenames(self):
        result = self.call_tool(self.draft, TimeoutError("异常详情"))
        self.assertTrue(result.startswith("TOOL_ERROR:"))
        self.assertNotIn("5秒", result)
        self.assertIn("approval.txt", result)

    def test_unexpected_followup_error_is_a_safe_tool_failure(self):
        self.search.side_effect = RuntimeError("异常详情")
        with patch("search_tool.record_tool_failure"):
            result = self.call_tool()
        self.assertTrue(result.startswith("TOOL_ERROR:"))
        trace = get_last_rag_context()["rag_trace"]
        self.assertEqual(trace["answer_status"], "unavailable")


class SingleToolTests(DeliveryApiCase):
    async def test_unchecked_continuation_never_replaces_the_tool_decision(self):
        tool = instrument_tool(search_knowledge_base)

        class Worker:
            async def ainvoke(self, *args, **kwargs):
                await tool.ainvoke({"query": "缩短的检索词"})
                return {"output": "错误猜测"}

            async def astream(self, *args, **kwargs):
                await tool.ainvoke({"query": "缩短的检索词"})
                yield AIMessageChunk(content="错误猜测"), {"langgraph_node": "model"}

        doc = {"filename": "a", "text": "无关内容"}
        result = {
            "docs": [doc],
            "rag_trace": {
                "tool_name": tool.name,
                "tool_used": True,
                "retrieval_mode": "hybrid",
                "retrieved_chunks": [doc],
            },
        }
        question = "请根据文档说明处理时限"
        with (
            patch("agent.agent", Worker()),
            patch("agent._should_plan_execute", return_value=False),
            patch("rag_pipeline.run_rag_graph", return_value=result),
            patch("rag_answer.get_model") as model,
        ):
            model.return_value.invoke.return_value = SimpleNamespace(
                content='{"status":"abstained","answer":"","citations":[]}'
            )
            res = await self.client.post("/chat", json={"message": question})
            answer = res.raise_for_status().json()
            self.assertEqual(answer["rag_trace"]["answer_status"], "abstained")
            self.assertNotIn("错误猜测", answer["response"])
            events = await self.stream(question)
            texts = [event["content"] for event in events if event["type"] == "content"]
            self.assertEqual(texts, [answer["response"]])
            self.assertIn(question, model.return_value.invoke.call_args.args[0][1][1])
