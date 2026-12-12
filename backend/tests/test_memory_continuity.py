"""Regression checks for loss of constraints in summaries and duplicated recall."""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import context_compaction as compact
import memory_service
from memory_scope import MemoryAccess


class MemoryContinuityTests(unittest.TestCase):
    def test_quotes_are_bounded_and_user_only(self):
        huge = "prefix" + "好" * 2400
        sample = '带有换行\n和引号"的用户条件'
        quotes = compact._quoted_user_turns(
            [
                HumanMessage(content=sample),
                AIMessage(content="old answer"),
                SystemMessage(content="old system"),
                ToolMessage(content="old tool", tool_call_id="tool"),
                HumanMessage(content=huge),
                HumanMessage(content="update client ID"),
            ],
            320,
        )
        self.assertLessEqual(compact._size(quotes), 320)
        self.assertEqual(1, len(quotes))
        self.assertIsInstance(quotes[0], HumanMessage)
        self.assertEqual(
            [json.loads(line) for line in quotes[0].content.splitlines()[1:]],
            [sample, "update client ID"],
        )
        self.assertEqual(compact._quoted_user_turns(quotes, 10), [])

    def test_latest_correction_before_opening_goal_when_budget_is_tight(self):
        old = HumanMessage(content="a" * 180)
        correction = HumanMessage(content="b" * 82)
        replies = compact._quoted_user_turns([old, correction], 380)
        self.assertIn(correction.content, replies[0].content)
        self.assertNotIn(old.content, replies[0].content)

    def test_reuses_summary_and_does_not_promote_or_cache_quotes(self):
        memory = Mock()
        memory.load_context_summary.return_value = None
        model = Mock()
        model.invoke.return_value = SimpleNamespace(content="lossy")
        history = [HumanMessage(content="timezone=UTC+8"), AIMessage(content="ok")] * 28
        first = compact.compact_session_history(
            history, "first", memory, model, "u", "s"
        )
        cached = memory.save_context_summary.call_args.args[-1]
        self.assertEqual(cached["text"], "lossy")
        memory.load_context_summary.return_value = cached
        second = compact.compact_session_history(
            history, "second", memory, model, "u", "s"
        )
        model.invoke.assert_called_once()
        self.assertNotIn("timezone", first[0].content)
        self.assertEqual(first[1], second[1])
        self.assertIn("timezone", second[1].content)
        self.assertEqual(second[-1].content, "second")
        self.assertEqual(len(history), 56)

    def test_duplicate_across_scopes_does_not_spend_two_top_k_slots(self):
        access = MemoryAccess((("user", "u"), ("session", "s")), ("user", "u"))
        with patch.object(
            memory_service,
            "search_for_context",
            side_effect=[
                ["Preferred: CSV", "Timezone UTC"],
                ["  preferred: csv  ", "Other"],
            ],
        ):
            actual = memory_service.search_scoped_context("query", access, top_k=2)
        self.assertEqual(actual, [("user", "Preferred: CSV"), ("user", "Timezone UTC")])
