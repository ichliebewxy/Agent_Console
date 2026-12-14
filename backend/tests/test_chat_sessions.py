"""Run real LangChain threads through the JSON, SSE and session endpoints."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import checkpoint_service
import plan_execute
from chat_sessions import chat_thread_id
from delivery_fixture import DeliveryApiCase
from goal_mode import GoalEvaluation
from session_resources import SessionResourceStore


class RecordingModel(FakeListChatModel):
    prompts: list = Field(default_factory=list)
    replies: list[AIMessage] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    async def ainvoke(self, messages, **kwargs):
        self.prompts.append(messages)
        if self.replies:
            return self.replies.pop(0)
        return await super().ainvoke(messages, **kwargs)


def contents(messages):
    return [m.content for m in messages]


class ChatSessionTests(DeliveryApiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        resources = SessionResourceStore(self.root / "resources.json")
        for module in (
            "routes_sessions",
            "resource_context",
            "session_resources",
            "agent",
            "skill_resolver",
        ):
            self.enterContext(patch(f"{module}.SESSION_RESOURCES", resources))
        self.enterContext(patch("agent.model", None))
        self.enterContext(patch("agent.PLAN_EXECUTE_ENABLED", False))
        self.enterContext(patch("plan_execute._RUNTIME_TOOLS", ()))
        self.enterContext(
            patch("mcp_service.get_discovered_mcp_tools", return_value=[])
        )
        self.model = RecordingModel(responses=["ok"])
        await self.start_agent()

    async def start_agent(self):
        with patch("agent._create_chat_model", return_value=self.model):
            await agent.init_agent_async()
        self.graph = agent.agent.graph

    async def chat(self, text, user="u", session="s", checks=None):
        response = await self.client.post(
            "/chat",
            json={
                "user_id": user,
                "session_id": session,
                "message": text,
                "acceptance_checks": checks,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def state(self, user="u", session="s"):
        config = {"configurable": {"thread_id": chat_thread_id(user, session)}}
        snapshot = await self.graph.aget_state(config)
        return contents(snapshot.values.get("messages", []))

    async def test_json_and_sse_share_only_this_users_thread(self):
        await self.chat("original")
        with patch.object(self.graph, "astream", wraps=self.graph.astream) as stream:
            events = await self.stream("follow-up")
        self.assertEqual(contents(stream.call_args.args[0]["messages"]), ["follow-up"])
        self.assertEqual(
            "".join(e["content"] for e in events if e["type"] == "content"), "ok"
        )
        expected = ["original", "ok", "follow-up", "ok"]
        self.assertEqual(await self.state(), expected)
        await asyncio.gather(
            self.chat("other", user="b"), self.chat("sibling", session="t")
        )
        self.assertEqual(await self.state("b"), ["other", "ok"])
        self.assertEqual(await self.state(session="t"), ["sibling", "ok"])
        await self.chat("third")
        self.assertEqual(contents(self.model.prompts[-1][1:]), [*expected, "third"])
        with (
            patch("memory_service.MEM0_DIR", self.root / "mem0"),
            patch("memory_service._memory", None),
            patch("memory_service.init_memory") as init_memory,
        ):
            result = await self.client.delete("/sessions/u/s")
            init_memory.assert_not_called()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(await self.state(), [])
        self.assertEqual(await self.state("b"), ["other", "ok"])
        await self.chat("fresh")
        self.assertEqual(contents(self.model.prompts[-1][1:]), ["fresh"])

    async def test_restart_eviction_and_changed_history_rebuild_from_disk(self):
        agent.agent.max_idle = 1
        await self.chat("first")
        await self.chat("unrelated", session="t")
        self.assertEqual(await self.state(), [])
        await self.chat("second")
        self.assertEqual(await self.state(), ["first", "ok", "second", "ok"])
        await self.start_agent()
        await self.chat("third")
        self.assertEqual(
            await self.state(), ["first", "ok", "second", "ok", "third", "ok"]
        )
        # Recovery can replace an existing answer without changing the number of turns.
        changed = self.storage.load("u", "s")
        changed[-1] = AIMessage(content="corrected")
        self.storage.save("u", "s", changed)
        await self.chat("fourth")
        self.assertEqual(await self.state(), [*contents(changed), "fourth", "ok"])

    async def test_compaction_resets_warm_thread_and_keeps_the_transcript(self):
        original = [
            m
            for i in range(25)
            for m in (HumanMessage(content=f"q{i}"), AIMessage(content=f"a{i}"))
        ]
        self.storage.save("u", "s", original)
        await self.chat("next")
        self.assertEqual(len(await self.state()), 52)
        await self.stream("continue")
        compacted = await self.state()
        self.assertIn("Earlier conversation summary", compacted[0])
        self.assertIn('"q0"', compacted[1])
        self.assertNotIn("a0", compacted)
        self.assertEqual(compacted[-4:], ["next", "ok", "continue", "ok"])
        history = (await self.client.get("/sessions/u/s")).json()["messages"]
        self.assertEqual(len(history), 54)
        self.assertEqual(history[0]["content"], "q0")

    async def test_tool_loop_uses_fresh_prompt_without_caching_resources_or_tools(self):
        self.model.replies = [
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "glob", "args": {"pattern": "*.txt"}, "id": "look"}
                ],
            ),
            AIMessage(
                content="found", additional_kwargs={"reasoning_content": "private"}
            ),
            AIMessage(content="done"),
        ]
        with (
            patch("memory_service.is_enabled", return_value=True),
            patch("memory_service.is_long_term_memory_candidate", return_value=False),
            patch(
                "memory_service.search_scoped_context",
                return_value=[("session", "TEMP-FACT")],
            ) as search,
        ):
            await self.chat("list")
        search.assert_called_once()
        self.assertEqual(len(self.model.prompts), 2)
        self.assertIsInstance(self.model.prompts[1][-1], ToolMessage)
        for prompt in self.model.prompts:
            self.assertEqual(prompt[0].content.count("TEMP-FACT"), 1)
            self.assertIn("Skill", prompt[0].content)
            self.assertNotIn("TEMP-FACT", str(prompt[1:]))
        self.assertEqual(await self.state(), ["list", "found"])
        await self.chat("again")
        self.assertNotIn("TEMP-FACT", str(self.model.prompts[-1]))
        self.assertNotIn("private", str(self.model.prompts[-1][1:]))
        self.assertEqual(
            contents(self.model.prompts[-1][1:]), ["list", "found", "again"]
        )
        self.assertNotIn("TEMP-FACT", str(self.storage._load()))

    async def test_broken_stream_cannot_commit_partial_history(self):
        await self.chat("first")
        self.model.error_on_chunk_number = 1
        result = await self.client.post(
            "/chat/stream",
            json={
                "user_id": "u",
                "session_id": "s",
                "message": "interrupted",
            },
        )
        self.assertIn('"type": "error"', result.text)
        self.assertNotIn("[DONE]", result.text)
        self.assertEqual(await self.state(), [])
        self.assertEqual(contents(self.storage.load("u", "s")), ["first", "ok"])
        self.model.error_on_chunk_number = None
        await self.chat("retry")
        self.assertEqual(await self.state(), ["first", "ok", "retry", "ok"])

    async def test_cancelled_stream_and_failed_save_leave_no_pending_thread(self):
        await self.chat("committed")
        self.model.sleep = 0.05
        stream = agent.chat_with_agent_stream("cancelled", "u", "s")
        async with asyncio.timeout(5):
            await anext(stream)
            await stream.aclose()
        self.assertEqual(await self.state(), [])
        self.model.sleep = None
        with (
            patch.object(self.storage, "save", side_effect=OSError("failed write")),
            self.assertRaises(OSError),
        ):
            await agent.chat_with_agent("unsaved", "u", "s")
        self.assertEqual(await self.state(), [])
        await self.chat("next")
        self.assertEqual(await self.state(), ["committed", "ok", "next", "ok"])

    async def test_goal_retries_and_workflow_steps_have_independent_state(self):
        await self.chat("seed")
        judge = AsyncMock(
            side_effect=[GoalEvaluation(False, "gap"), GoalEvaluation(True, "done")]
        )
        with patch("goal_mode.evaluate_goal", judge):
            await self.chat("/goal prepare")
        self.assertIn("gap", self.model.prompts[-1][-1].content)
        self.assertEqual(
            contents(self.model.prompts[-1][1:-1]), ["seed", "ok", "prepare", "ok"]
        )
        self.assertEqual(await self.state(), ["seed", "ok"])
        plan = plan_execute.Plan("task", [plan_execute.PlanStep("s1", "respond")])
        await checkpoint_service.initialize_checkpoint_service(
            agent.execute_workflow_step
        )
        self.addAsyncCleanup(checkpoint_service.close_checkpoint_service)
        with (
            patch("agent._should_plan_execute", return_value=True),
            patch("plan_execute.generate_plan", AsyncMock(return_value=plan)),
            patch(
                "plan_execute.reflect",
                AsyncMock(return_value=plan_execute.Reflection("complete")),
            ),
        ):
            result = await self.chat("plan")
        self.assertEqual(
            result["workflow"]["run_status"],
            "completed",
            result["workflow"].get("last_error"),
        )
        self.assertIn("staging", self.model.prompts[-1][0].content)
        self.assertEqual(await self.state(), ["seed", "ok"])
        await self.chat("resume")
        self.assertEqual(await self.state(), contents(self.storage.load("u", "s")))
        self.assertNotIn("gap", str(self.model.prompts[-1]))
