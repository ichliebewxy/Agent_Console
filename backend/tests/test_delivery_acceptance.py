"""Table and file contracts on direct turns and goal continuations."""

import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import goal_mode
from acceptance import request_checks, run_checks
from delivery_fixture import DeliveryApiCase
from runtime_context import (
    active_workspace_dir,
    bind_runtime_context,
)


class DeliveryAcceptanceTests(DeliveryApiCase):
    async def test_goal_cannot_accept_missing_columns_or_nonzero_tests(self):
        attempts = 0

        async def worker(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            root = active_workspace_dir()
            folder = root / "deliverables"
            folder.mkdir(exist_ok=True)
            (folder / "results.csv").write_text(
                "name\n" if attempts == 1 else "name,total\n", encoding="utf-8-sig"
            )
            (root / "test_delivery.py").write_text(
                "import unittest\nclass Delivery(unittest.TestCase):\n"
                f"    def test_result(self): self.assertEqual({attempts}, 2)\n",
                encoding="utf-8",
            )
            return {"messages": [AIMessage(content="已生成")]}

        fake = AsyncMock()
        fake.ainvoke.side_effect = worker
        judge = AsyncMock(return_value=goal_mode.GoalEvaluation(True, "完成"))
        self.enterContext(patch.object(agent, "agent", fake))
        self.enterContext(patch.object(goal_mode, "evaluate_goal", judge))
        checks = [
            {
                "kind": "table_columns",
                "path": "results.csv",
                "columns": ["name", "total"],
            },
            {"kind": "test_exit_code", "command": "python -m unittest test_delivery"},
        ]
        res = await self.client.post(
            "/chat",
            json={
                "message": "/goal 交付结果",
                "user_id": "u",
                "session_id": "s",
                "acceptance_checks": checks,
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        card = res.json()["acceptance"]
        self.assertEqual(card["status"], "waiting_user")
        self.assertIn("total", card["check_results"][0]["detail"])
        self.assertEqual(card["check_results"][1]["exit_code"], 1)
        judge.assert_not_awaited()
        events = await self.stream("/goal retry " + card["goal_id"])
        checked = next(e["acceptance"] for e in events if e["type"] == "acceptance")
        self.assertEqual(checked["status"], "completed")
        self.assertEqual(checked["check_results"][1]["exit_code"], 0)
        self.assertTrue(all(c["passed"] for c in checked["check_results"]))
        self.assertEqual(judge.await_count, 1)
        history = (await self.client.get("/sessions/u/s")).json()["messages"]
        self.assertEqual(history[-1]["acceptance"], checked)
        await self.stream("/goal retry " + card["goal_id"])
        self.assertEqual(attempts, 2)

    async def test_table_formats_and_invalid_contracts(self):
        with bind_runtime_context("u", "formats"):
            output = active_workspace_dir() / "deliverables"
            output.mkdir()
            (output / "table.tsv").write_text("地区\t金额\n", encoding="utf-8-sig")
            book = Workbook()
            book.active.append(["地区", "金额"])
            book.save(output / "table.xlsx")
            (output / "broken.xlsx").write_bytes(b"broken")
            results = await run_checks(
                [
                    {"kind": "table_columns", "path": name, "columns": ["金额"]}
                    for name in ("table.tsv", "table.xlsx", "broken.xlsx")
                ]
            )
            self.assertEqual([r["passed"] for r in results], [True, True, False])
        for check in (
            {"kind": "file_exists", "path": "../outside.md"},
            {"kind": "table_columns", "path": "result.csv", "columns": []},
            {"kind": "unknown"},
        ):
            res = await self.client.post(
                "/chat/stream", json={"message": "验收", "acceptance_checks": [check]}
            )
            self.assertEqual(res.status_code, 422)
        self.assertEqual(
            request_checks("分析 input.csv，然后生成 report.md", None),
            [{"kind": "file_exists", "path": "report.md"}],
        )
        self.assertEqual(request_checks("如何生成 report.md？", None), [])
        self.assertEqual(request_checks("生成 report.md", []), [])

    async def test_stronger_checks_are_optional_and_validate_content(self):
        with bind_runtime_context("u", "strict"):
            output = active_workspace_dir() / "deliverables"
            output.mkdir()
            (output / "empty.txt").write_bytes(b"")
            (output / "data.csv").write_text("id,value\n", encoding="utf-8-sig")
            strong = {
                "kind": "table_data",
                "path": "data.csv",
                "columns": ["value"],
                "unique_by": "id",
                "min_rows": 2,
            }
            results = await run_checks(
                [
                    {"kind": "file_exists", "path": "empty.txt"},
                    {"kind": "file_nonempty", "path": "empty.txt"},
                    {"kind": "table_columns", "path": "data.csv", "columns": ["value"]},
                    strong,
                ]
            )
            self.assertEqual([r["passed"] for r in results], [True, False, True, False])
            for rows, passed in [
                ("id,value\n1,0\n2,3", True),
                ("id,value\n1,0\n,\n", False),
                ("id,value\n1,0\n 1 ,3", False),
                ("id,value\n1,0\n2, ", False),
                ("id,value,value\n1,0,1\n2,3,4", False),
                ("id,value\n1,0\n2", False),
            ]:
                (output / "data.csv").write_text(rows, encoding="utf-8")
                self.assertEqual(
                    (await run_checks([strong]))[0]["passed"], passed, rows
                )
            book = Workbook()
            for row in (["id", "value"], [1, 0], [2, False]):
                book.active.append(row)
            book.save(output / "data.xlsx")
            self.assertTrue(
                (await run_checks([{**strong, "path": "data.xlsx"}]))[0]["passed"]
            )
        for minimum in (0, True, 1.2, 100001):
            response = await self.client.post(
                "/chat",
                json={
                    "message": "check",
                    "acceptance_checks": [{**strong, "min_rows": minimum}],
                },
            )
            self.assertEqual(response.status_code, 422)

    async def test_existing_goal_adopts_checks_and_direct_mode_uses_same_verifier(self):
        fake = AsyncMock()
        fake.ainvoke.return_value = {"messages": [AIMessage(content="已生成")]}
        self.enterContext(patch.object(agent, "agent", fake))
        self.enterContext(patch.object(agent, "PLAN_EXECUTE_ENABLED", False))
        self.storage.save_goal_state(
            "u", "s", {"condition": "交付报告", "status": "active", "iterations": 1}
        )
        events = await self.stream("生成 report.md")
        goal = next(e["acceptance"] for e in events if e["type"] == "acceptance")
        self.assertTrue(goal["goal_id"])
        self.assertEqual(goal["status"], "waiting_user")
        direct = await self.stream("生成 report.md", session="direct")
        card = next(e["acceptance"] for e in direct if e["type"] == "acceptance")
        self.assertEqual(card["kind"], "turn")
        self.assertFalse(card["check_results"][0]["passed"])
