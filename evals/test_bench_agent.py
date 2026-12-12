"""Exercise selection and reporting with in-memory HTTP only."""

import asyncio
import hashlib
import json
from collections import Counter
from types import SimpleNamespace

import bench_agent as bench
import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.tools import tool


def test_deduplicate_live_requests_and_interleave_formats():
    cases = json.loads(bench.DATA.read_text(encoding="utf-8"))
    assert bench.select_cases(cases, live=False, limit=30) == cases
    live = bench.select_cases(cases, live=True, limit=30)
    assert Counter(map(bench.stratum, live)) == {"file": 10, "table": 7, "bundle": 7}
    subset = bench.select_cases(cases, live=True, limit=6)
    assert subset == live[:6]
    assert Counter(map(bench.stratum, subset)) == {"file": 2, "table": 2, "bundle": 2}


def test_live_identity_ignores_file_order_but_distinguishes_answers():
    first = {"request": "calculate", "expected": {"a": "1", "b": "2"}}
    other_order = dict(first, expected={"b": "2", "a": "1"})
    other_answer = dict(first, expected={"b": "2", "a": "3"})
    other_request = dict(first, request="write")
    assert bench.select_cases(
        [first, other_order, other_answer, other_request], True, 10
    ) == [first, other_answer, other_request]


@pytest.fixture
def options(tmp_path, monkeypatch):
    # No backend import or live model, even when testing the live sampling path.
    monkeypatch.setattr(bench, "prepare_trial", lambda *args: {})
    return SimpleNamespace(
        live=False,
        limit=1,
        timeout=0.1,
        repeat=1,
        route="direct",
        policy="strict",
        output=tmp_path / "out" / "report.json",
    )


def chat_response():
    return httpx.Response(
        200,
        json={
            "acceptance": {"status": "completed"},
            "metrics": {"model_calls": 1, "estimated_cost": 0.5},
            "artifacts": [
                {"path": "result.txt", "download_url": "/download?token=SECRET"}
            ],
        },
    )


async def run_fake(options, handler):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://eval"
    ) as client:
        return await bench.run_trials(client, options, "fake")


@pytest.mark.asyncio
async def test_timeout_error_and_success_share_denominator_and_redact_secrets(options):
    options.repeat = 5
    attempts = 0

    async def handler(request):
        nonlocal attempts
        if request.method == "GET":
            return httpx.Response(200, text="DEPLOY")
        attempts += 1
        if attempts == 1:
            await asyncio.sleep(1)
        if attempts == 2:
            return httpx.Response(429, text="SECRET")
        if attempts == 3:
            raise RuntimeError("SECRET")
        if attempts == 4:
            return httpx.Response(200, json={"workflow": {"reason": "SECRET"}})
        return chat_response()

    report = await run_fake(options, handler)
    saved = options.output.read_text(encoding="utf-8")
    assert "SECRET" not in saved
    assert json.loads(saved) == report
    assert (
        report["complete"] and report["finished_trials"] == report["total_trials"] == 5
    )
    rows = report["trials"]["direct_strict"]
    assert [r.get("error_kind") for r in rows] == [
        "timeout",
        "http_429",
        "exception",
        "wrong_route",
        None,
    ]
    stats = report["summary"]["direct_strict"]
    assert stats["trial_errors"] == stats["missing_usage"] == 4
    assert stats["pass_rate"] == 0.2
    assert stats["all_repeats_passed"] == 0
    assert stats["cost_per_success"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["timeout", "invalid_response", "http_403"])
async def test_failed_download_keeps_known_usage_and_unverified_claim(options, error):
    async def handler(request):
        if request.method == "POST":
            return chat_response()
        if error == "timeout":
            await asyncio.sleep(1)
        if error == "invalid_response":
            return httpx.Response(200, content=b"\xff")
        return httpx.Response(403, text="SECRET")

    report = await run_fake(options, handler)
    assert "SECRET" not in json.dumps(report)
    row = report["trials"]["direct_strict"][0]
    assert row["error_kind"] == error and row["claimed"] and not row["pass"]
    stats = report["summary"]["direct_strict"]
    assert stats["completed"] == stats["unverified_completions"] == 1
    assert stats["model_calls"] == 1
    assert stats["false_completion_rate"] is None
    assert stats["pass_rate"] == 0


@pytest.mark.asyncio
async def test_outer_cancellation_preserves_partial_snapshot(options):
    options.repeat = 2

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, text="DEPLOY")
        if options.output.exists():
            raise asyncio.CancelledError
        return chat_response()

    with pytest.raises(asyncio.CancelledError):
        await run_fake(options, handler)
    progress = json.loads(options.output.read_text(encoding="utf-8"))
    assert not progress["complete"]
    assert progress["finished_trials"] == 1 and progress["total_trials"] == 2
    stats = progress["summary"]["direct_strict"]
    assert stats["exact_passes"] == 1 and stats["all_repeats_passed"] == 0


@pytest.mark.asyncio
async def test_dataset_hash_normalizes_line_endings(options, monkeypatch, tmp_path):
    source = bench.DATA.read_text(encoding="utf-8")
    dataset = tmp_path / "input.json"
    dataset.write_bytes(source.replace("\n", "\r\n").encode("utf-8"))
    monkeypatch.setattr(bench, "DATA", dataset)
    report = await run_fake(options, lambda request: httpx.Response(500))
    assert (
        report["dataset_sha256"] == hashlib.sha256(source.encode("utf-8")).hexdigest()
    )


@pytest.mark.asyncio
async def test_live_writes_use_actual_paths_and_do_not_expose_tool_data(options):
    options.live = True
    options.repeat = 2
    options.timeout = 5

    @tool
    async def writer(path: str, content: str) -> str:
        """Return a simulated result without touching a filesystem."""
        return "TOOL_ERROR: SECRET" if content == "broken" else "Wrote SECRET"

    wrapped = bench.observed_writer(writer)
    attempts = 0

    async def handler(request):
        nonlocal attempts
        if request.method == "GET":
            return httpx.Response(200, text="DEPLOY" if attempts == 1 else "SECRET")
        attempts += 1
        await bench.CallLimit().aacquire()
        if attempts == 1:
            for path in [
                "./deliverables/result.txt",
                "deliverables/result.txt",
                "private/SECRET",
            ]:
                await wrapped.ainvoke({"path": path, "content": "SECRET"})
        else:
            await wrapped.ainvoke(
                {"path": "deliverables/result.txt", "content": "broken"}
            )
        return httpx.Response(
            200,
            json={
                "acceptance": {"status": "completed"},
                "metrics": {
                    "model_calls": 1,
                    "reported_calls": 1,
                    "estimated_cost": 0.5 if attempts == 1 else None,
                    "nodes": [{"node": "SECRET", "error_kind": "SECRET"}],
                    "tools": {"SECRET": 1},
                    "ignored": "SECRET",
                },
                "artifacts": [
                    {"path": "result.txt", "download_url": "/download?token=SECRET"}
                ],
            },
        )

    report = await run_fake(options, handler)
    assert "SECRET" not in options.output.read_text(encoding="utf-8")
    assert bench._ACTIVE.get() is None
    rows = report["trials"]["direct_strict"]
    assert [r["writes"]["hits"] for r in rows] == [1, 0]
    stats = report["summary"]["direct_strict"]
    assert stats["write_attempts"] == 4
    assert stats["write_exact_tasks"] == 0
    assert stats["write_precision"] == 0.25
    assert stats["write_recall"] == stats["pass_rate"] == stats["cost_coverage"] == 0.5
    assert stats["usage_coverage"] == 1
    assert stats["cost_per_success"] is None
    assert stats["total_estimated_cost"] is None
    assert stats["failure_reasons"] == {"missing_target": 1}


@pytest.mark.asyncio
async def test_live_budget_crosses_threads_and_resets_for_each_trial(options):
    options.live = True
    options.repeat = 2
    options.timeout = 5
    options.max_model_calls = 2
    llm = FakeListChatModel(
        responses=["plan", "execute"], rate_limiter=bench.CallLimit()
    )

    async def handler(request):
        assert (await asyncio.to_thread(llm.invoke, "SECRET")).content == "plan"
        assert (await llm.ainvoke("SECRET")).content == "execute"
        await asyncio.to_thread(llm.invoke, "SECRET")
        pytest.fail("No further model calls allowed")

    report = await run_fake(options, handler)
    stats = report["summary"]["direct_strict"]
    assert stats["failure_reasons"] == {"model_call_limit": 2}
    assert stats["started_model_calls"] == 4
    assert stats["model_limit_hits"] == 2
    assert stats["pass_rate"] == stats["usage_coverage"] == stats["cost_coverage"] == 0
    assert stats["write_precision"] is None
    assert stats["write_recall"] == 0
    assert bench._ACTIVE.get() is None
    assert "SECRET" not in options.output.read_text(encoding="utf-8")


def test_old_offline_reports_remain_recomputable():
    archive = json.loads(
        (bench.HERE / "agent_results.json").read_text(encoding="utf-8")
    )
    assert archive["total_trials"] == 120
    for key, rows in archive["trials"].items():
        assert bench.summarize(rows) == archive["summary"][key]
