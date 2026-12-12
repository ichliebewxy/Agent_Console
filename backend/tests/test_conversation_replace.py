"""Exercise atomic history publication without locking real session files."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conversation_storage import ConversationStorage


def windows_error(code):
    error = PermissionError("history is locked")
    error.winerror = code
    return error


class ConversationReplaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "history.json"
        self.store = ConversationStorage(str(self.path))
        self.store.save_goal_state("u", "s", {"status": "active"})
        self.previous = self.path.read_bytes()
        self.pause = self.enterContext(patch("time.sleep"))

    def test_temporary_lock_retries_only_replace_and_preserves_messages(self):
        replace = os.replace
        pending = [5, 32, 33]
        sources = []

        def locked(source, target):
            sources.append(source)
            self.assertEqual(self.path.read_bytes(), self.previous)
            if pending:
                raise windows_error(pending.pop(0))
            replace(source, target)

        workflow = {"request": "hello", "final_response": "ok", "run_id": "r"}
        with (
            patch("os.replace", side_effect=locked),
            patch("json.dump", wraps=json.dump) as dump,
        ):
            self.store.update_workflow_projection("u", "s", "r", workflow)
        dump.assert_called_once()
        self.assertEqual(len(set(sources)), 1)
        self.assertEqual(
            self.pause.call_args_list, [call(0.005), call(0.010), call(0.020)]
        )
        self.store.update_workflow_projection("u", "s", "r", workflow)
        self.assertEqual(
            [m.content for m in self.store.load("u", "s")], ["hello", "ok"]
        )
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_persistent_lock_raises_last_error_and_removes_the_temporary(self):
        errors = [windows_error(5) for _ in range(4)]
        with (
            patch("os.replace", side_effect=errors),
            self.assertRaises(PermissionError) as caught,
        ):
            self.store.save_goal_state("u", "s", {"status": "fused"})
        self.assertIs(caught.exception, errors[-1])
        self.assertEqual(self.path.read_bytes(), self.previous)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_unrelated_failure_is_not_retried(self):
        for exc in (PermissionError("denied"), windows_error(1314), OSError("full")):
            with self.subTest(exc=exc), patch("os.replace", side_effect=exc) as replace:
                with self.assertRaises(OSError) as caught:
                    self.store.save_goal_state("u", "s", None)
                self.assertIs(caught.exception, exc)
                replace.assert_called_once()
                self.pause.assert_not_called()
                self.assertEqual(self.path.read_bytes(), self.previous)
                self.assertEqual(list(self.root.iterdir()), [self.path])
