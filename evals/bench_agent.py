"""Compare delivery policies against fixed candidates or an opt-in file-only agent."""

import argparse
import asyncio
import csv
import hashlib
import io
import json
import math
import os
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import product, zip_longest
from pathlib import Path
from threading import Lock
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from langchain_core.rate_limiters import BaseRateLimiter

HERE = Path(__file__).resolve().parent
DATA = HERE / "agent_cases.json"
MAX_CALLS = 12
MAX_TOKENS = 4096
_ACTIVE = ContextVar("live_trial", default=None)
_STATUS = {"completed", "failed", "waiting_user", "fused"}
_NODES = {
    "prepare_context",
    "init_run",
    "plan",
    "select_step",
    "begin_step_transaction",
    "execute_agent",
    "validate_step",
    "retry_step",
    "commit_step",
    "reflect",
    "compensate",
    "recovery_gate",
    "finalize_success",
    "finalize_failed",
}
USAGE_FIELDS = (
    "model_calls",
    "reported_calls",
    "input_tokens",
    "output_tokens",
    "tool_calls",
    "tool_errors",
)


def stratum(case):
    names = list(case["expected"])
    if len(names) > 1:
        return "bundle"
    return "table" if names[0].endswith(".csv") else "file"


def select_cases(cases, live, limit):
    """Keep offline faults distinct. Rotate live tasks across output formats."""
    if not live:
        return cases[:limit]
    buckets = {"file": [], "table": [], "bundle": []}
    seen = set()
    for case in cases:
        identity = (case["request"], tuple(sorted(case["expected"].items())))
        if identity not in seen:
            seen.add(identity)
            buckets[stratum(case)].append(case)
    ordered = [
        case
        for batch in zip_longest(*buckets.values())
        for case in batch
        if case is not None
    ]
    return ordered[:limit]


@contextmanager
def isolated_backend(live):
    """Use a fresh process and a source-only temporary copy, including SQLite state."""
    with tempfile.TemporaryDirectory(prefix="agent-eval-") as path:
        root = Path(path)
        backend = root / "backend"
        backend.mkdir()
        for src in (HERE.parent / "backend").glob("*.py"):
            shutil.copyfile(src, backend / src.name)
        sys.path.insert(0, str(backend))
        os.environ.update(
            PYTHON_DOTENV_DISABLED="1",
            HF_HUB_OFFLINE="1",
            MEMORY_ENABLED="false",
            LANGSMITH_TRACING="false",
            LANGCHAIN_TRACING_V2="false",
            AGENT_SKILLS_DIR=str(root / "skills"),
            BACKEND_TMP_DIR=str(root / "workspaces"),
            BM25_STATE_PATH=str(root / "bm25.json"),
            WORKFLOW_CHECKPOINT_PATH=str(root / "checks.sqlite"),
            ARTIFACT_SIGNING_KEY="eval-only",
            RERANK_API_KEY="",
            DASHSCOPE_MCP_API_KEY="",
            WORKFLOW_MAX_RETRIES="0",
        )
        if not live:
            os.environ["CHAT_API_KEY"] = ""
        yield


def checks(case, policy):
    rows = []
    for name in case["expected"]:
        if name.endswith(".csv"):
            check = {"kind": "table_columns", "columns": ["id", "value"], "path": name}
            if policy == "strict":
                check.update(kind="table_data", min_rows=2, unique_by="id")
        else:
            check = {
                "kind": "file_exists" if policy == "legacy" else "file_nonempty",
                "path": name,
            }
        rows.append(check)
    return rows


def exact(expected, outputs):
    """Score the delivered bytes independently of the internal acceptance gate."""
    if set(expected) != set(outputs):
        return False

    def norm(name, value):
        text = value.lstrip("\ufeff").strip()
        if name.endswith(".csv"):
            return list(csv.reader(io.StringIO(text), strict=True))
        return text

    try:
        return all(norm(k, v) == norm(k, outputs[k]) for k, v in expected.items())
    except csv.Error:
        return False


@dataclass
class LiveTrial:
    """Count successful writes against expected paths, never retain model text."""

    expected: set[str]
    max_calls: int
    writes: int = 0
    hits: set[str] = field(default_factory=set)
    calls: int = 0
    exhausted: bool = False
    lock: Lock = field(default_factory=Lock)

    def reserve(self):
        with self.lock:
            if self.calls >= self.max_calls:
                self.exhausted = True
                raise RuntimeError("evaluation model call limit")
            self.calls += 1

    def snapshot(self):
        return {
            "expected": len(self.expected),
            "attempts": self.writes,
            "hits": len(self.hits),
            "exact": self.writes == len(self.expected) == len(self.hits),
        }


class CallLimit(BaseRateLimiter):
    """The planner, agent and reflector share one budget across worker threads."""

    def acquire(self, *, blocking=True):
        _ACTIVE.get().reserve()
        return True

    async def aacquire(self, *, blocking=True):
        return self.acquire(blocking=blocking)


def observed_writer(writer):
    async def write(path, content):
        live = _ACTIVE.get()
        live.writes += 1
        result = await writer.ainvoke({"path": path, "content": content})
        name = Path(path).as_posix()
        if result.startswith("Wrote ") and name in live.expected:
            live.hits.add(name)
        return result

    return writer.model_copy(update={"coroutine": write})


def live_model(temperature, timeout, max_tokens):
    from langchain.chat_models import init_chat_model
    from run_metrics import UsageCallback
    from settings import CHAT_API_KEY, CHAT_BASE_URL, CHAT_MODEL

    return init_chat_model(
        model=CHAT_MODEL,
        model_provider="deepseek",
        temperature=temperature,
        api_key=CHAT_API_KEY,
        base_url=CHAT_BASE_URL,
        stream_usage=True,
        max_retries=0,
        timeout=timeout,
        max_tokens=max_tokens,
        rate_limiter=CallLimit(),
        callbacks=[UsageCallback(CHAT_MODEL)],
    )


def configure(case, live, timeout, max_tokens):
    import agent
    import plan_execute as planner
    from core_tools import write_file
    from tool_instrumentation import instrument_tool

    writer = instrument_tool(observed_writer(write_file) if live else write_file)
    planner.set_runtime_tools([writer])
    if live:
        if agent.agent is None:
            from goal_mode import AgentCycleLimitMiddleware

            agent.model = live_model(0.0, timeout, max_tokens)
            planner._PLANNER = live_model(0.2, timeout, max_tokens)
            planner._REFLECTOR = agent.model
            agent.agent = agent.create_agent(
                model=agent.model,
                tools=[writer],
                middleware=[AgentCycleLimitMiddleware()],
                system_prompt="只用 write_file 将要求的文件写入 deliverables/。使用相对路径，严格遵循输出格式。",
            )
        return

    names = list(case["expected"])
    planner.generate_plan = AsyncMock(
        return_value=planner.Plan(
            case["request"],
            [planner.PlanStep(str(i), f"生成 {name}") for i, name in enumerate(names)],
        )
    )
    planner.reflect = AsyncMock(return_value=planner.Reflection("continue"))

    async def invoke(*args, **kwargs):
        from runtime_context import current_runtime_context

        step_id = current_runtime_context().step_id
        for name in names if step_id is None else [names[int(step_id)]]:
            if name in case["sample"]:
                result = await writer.ainvoke(
                    {"path": "deliverables/" + name, "content": case["sample"][name]}
                )
                if not result.startswith("Wrote "):
                    raise RuntimeError("evaluation writer failed")
        return {"output": "已生成"}

    agent.agent = SimpleNamespace(ainvoke=invoke)


def prepare_trial(case, policy, route, repeat, live, timeout, max_tokens):
    import agent
    from session_resources import SESSION_RESOURCES

    agent.PLAN_EXECUTE_ENABLED = route == "workflow"
    session = f"{case['id']}-{policy}-{route}-{repeat}"
    SESSION_RESOURCES.put(
        "evaluation", session, {"permission_mode": "restricted", "skills": []}
    )
    configure(case, live, timeout, max_tokens)
    return {
        "user_id": "evaluation",
        "session_id": session,
        "message": case["request"],
        "acceptance_checks": checks(case, policy),
    }


def error_kind(exc):
    # Never persist exception messages, response bodies or signed URLs.
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    if isinstance(exc, httpx.RequestError):
        return "transport"
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "invalid_response"
    return "exception"


def failure_reason(row, exhausted):
    if row["pass"]:
        return None
    if exhausted:
        return "model_call_limit"
    if row.get("error_kind"):
        return row["error_kind"]
    if row["usage"].get("model_errors"):
        return "model_error"
    if row["usage"].get("tool_errors"):
        return "tool_error"
    writes = row["writes"]
    if not writes["attempts"]:
        return "no_write"
    if writes["hits"] < writes["expected"]:
        return "missing_target"
    if row["false_completion"]:
        return "artifact_mismatch"
    return "acceptance_failed" if row["status"] == "waiting_user" else "incomplete"


async def trial(
    client,
    case,
    policy,
    route,
    repeat,
    live,
    timeout,
    max_calls=MAX_CALLS,
    max_tokens=MAX_TOKENS,
):
    row = {
        "id": case["id"],
        "route": route,
        "policy": policy,
        "repeat": repeat,
        "status": "error",
        "claimed": False,
        "pass": False,
        "false_completion": False,
        "issue": None if live else case["issue"],
        "latency_ms": None,
        "usage": {},
        "failure_nodes": [],
    }
    activity = (
        LiveTrial({"deliverables/" + name for name in case["expected"]}, max_calls)
        if live
        else None
    )
    token = _ACTIVE.set(activity)
    try:
        async with asyncio.timeout(timeout):
            payload = prepare_trial(
                case, policy, route, repeat, live, timeout, max_tokens
            )
            start = perf_counter()
            try:
                response = await client.post("/chat", json=payload)
            finally:
                row["latency_ms"] = round(1000 * (perf_counter() - start), 2)
            data = response.raise_for_status().json()
            run = data.get("workflow")
            if bool(run) != (route == "workflow"):
                row["error_kind"] = "wrong_route"
                return row
            status = run["run_status"] if run else data["acceptance"]["status"]
            if status not in _STATUS:
                raise ValueError("Unknown trial outcome")
            row["claimed"] = status == "completed"
            metrics = data["metrics"]
            if any(not isinstance(metrics.get(key, 0), int) for key in USAGE_FIELDS):
                raise ValueError("Invalid usage counters")
            cost = metrics.get("estimated_cost")
            if cost is not None and (not math.isfinite(cost) or cost < 0):
                raise ValueError("Invalid cost")
            row["usage"] = {
                k: v
                for k, v in metrics.items()
                if k
                in (
                    *USAGE_FIELDS,
                    "estimated_cost",
                    "model_errors",
                    "elapsed_ms",
                    "tool_ms",
                    "replayed",
                    "node_count",
                )
                and (isinstance(v, (int, float)) or v is None)
            }
            row["failure_nodes"] = [
                r["node"]
                for r in metrics.get("nodes", [])
                if r.get("error_kind") and r.get("node") in _NODES
            ]
            outputs = {}
            for file in data["artifacts"]:
                content = (
                    (await client.get(file["download_url"])).raise_for_status().content
                )
                outputs[file["path"]] = content.decode("utf-8-sig")
            good = exact(case["expected"], outputs)
            row["status"] = status
            row["pass"] = row["claimed"] and good
            row["false_completion"] = row["claimed"] and not good
    except Exception as exc:  # noqa: BLE001 - record isolated failures, let cancellation propagate
        row["error_kind"] = error_kind(exc)
        row["usage"] = {
            key: value
            for key, value in row["usage"].items()
            if key in (*USAGE_FIELDS, "estimated_cost")
        }
        row["failure_nodes"] = []
    finally:
        _ACTIVE.reset(token)
        if activity is not None:
            row["writes"] = activity.snapshot()
            row["started_model_calls"] = activity.calls
            row["model_limit_reached"] = activity.exhausted
            row["failure_reason"] = failure_reason(row, activity.exhausted)
    return row


def summarize(rows, repeats=1):
    claimed = sum(r["claimed"] for r in rows)
    success = sum(r["pass"] for r in rows)
    false = sum(r["false_completion"] for r in rows)
    unverified = sum(r["claimed"] and "error_kind" in r for r in rows)
    times = sorted(r["latency_ms"] for r in rows if r["latency_ms"] is not None)
    costs = [r["usage"].get("estimated_cost") for r in rows]
    by_id = defaultdict(list)
    for r in rows:
        by_id[r["id"]].append(r["pass"])
    summary = {
        "runs": len(rows),
        "completed": claimed,
        "exact_passes": success,
        "pass_rate": round(success / len(rows), 4),
        "trial_errors": sum("error_kind" in r for r in rows),
        "all_repeats_passed": sum(len(r) == repeats and all(r) for r in by_id.values()),
        "distinct_tasks": len(by_id),
        "unverified_completions": unverified,
        "false_completions": false,
        "false_completion_rate": round(false / claimed, 4)
        if claimed and not unverified
        else None,
        "p50_ms": times[math.ceil(len(times) * 0.5) - 1] if times else None,
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1] if times else None,
        "cost_per_success": round(sum(costs) / success, 8)
        if success and None not in costs
        else None,
        "missing_usage": sum(not r["usage"] for r in rows),
        **{k: sum(r["usage"].get(k, 0) for r in rows) for k in USAGE_FIELDS},
    }
    if all("writes" in r for r in rows):
        writes = [r["writes"] for r in rows]
        attempts = sum(w["attempts"] for w in writes)
        expected = sum(w["expected"] for w in writes)
        hits = sum(w["hits"] for w in writes)
        started = sum(r["started_model_calls"] for r in rows)
        summary.update(
            write_attempts=attempts,
            write_expected=expected,
            write_hits=hits,
            write_precision=round(hits / attempts, 4) if attempts else None,
            write_recall=round(hits / expected, 4) if expected else None,
            write_exact_tasks=sum(w["exact"] for w in writes),
            started_model_calls=started,
            model_limit_hits=sum(r["model_limit_reached"] for r in rows),
            usage_coverage=round(summary["reported_calls"] / started, 4)
            if started
            else None,
            cost_coverage=round(sum(cost is not None for cost in costs) / len(rows), 4),
            total_estimated_cost=round(sum(costs), 8) if None not in costs else None,
            failure_reasons=dict(
                Counter(r["failure_reason"] for r in rows if r["failure_reason"])
            ),
        )
    return summary


def save_report(path, report):
    """Replace only after writing a full snapshot, including the latest trial."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temp = Path(stream.name)
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


async def run_trials(client, args, model):
    source = DATA.read_text(encoding="utf-8")
    cases = json.loads(source)
    if len({r["id"] for r in cases}) != len(cases) or not cases:
        raise ValueError("Missing or duplicate case ID")
    selected = select_cases(cases, args.live, args.limit)
    routes = ["direct", "workflow"] if args.route == "both" else [args.route]
    policies = ["legacy", "strict"] if args.policy == "both" else [args.policy]
    variants = list(product(routes, policies))
    report = {
        "dataset_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "mode": "live" if args.live else "offline-replay",
        "model": model if args.live else None,
        "note": (
            "Synthetic tasks only. Offline replay evaluates fixed delivery candidates, not model quality. "
            "Live trials deduplicate request and expected files, then rotate file, table and bundle tasks. "
            "Latency covers /chat, including failed requests, excluding downloads. Trial errors count as failed runs. "
            "A claim with an unverifiable download suppresses the false completion rate. "
            "Usage totals cover reported metrics only. Cancelling a timeout cannot prevent provider charges."
        ),
        "selection": dict(Counter(stratum(case) for case in selected)),
        "repeat": args.repeat,
        "timeout_seconds": args.timeout,
        "total_trials": len(selected) * len(variants) * args.repeat,
        "finished_trials": 0,
        "complete": False,
        "summary": {},
        "trials": {},
    }
    max_calls = getattr(args, "max_model_calls", MAX_CALLS)
    max_tokens = getattr(args, "max_output_tokens", MAX_TOKENS)
    if args.live:
        report.update(
            max_model_calls=max_calls,
            max_output_tokens=max_tokens,
            sdk_retries=0,
            scoring=(
                "Per trial, count each expected path once on a successful write_file. "
                "Micro precision divides hits by executed writes including duplicates, recall by expected files. "
                "Exact writes require one successful write per expected path and no extras. "
                "pass_rate counts completion with exact downloads independently of the write score. "
                "Usage coverage is per started model call, "
                "cost coverage per trial. A blocked reflection may fall back to the existing plan."
            ),
        )
    for i in range(args.repeat):
        for index, case in enumerate(selected):
            # Rotate which live variant runs first to reduce warm-cache order bias.
            offset = (index + i) % len(variants) if args.live else 0
            for route, policy in variants[offset:] + variants[:offset]:
                row = await trial(
                    client,
                    case,
                    policy,
                    route,
                    i + 1,
                    args.live,
                    args.timeout,
                    max_calls,
                    max_tokens,
                )
                group = route + "_" + policy
                rows = report["trials"].setdefault(group, [])
                rows.append(row)
                report["summary"][group] = summarize(rows, args.repeat)
                report["finished_trials"] += 1
                report["complete"] = report["finished_trials"] == report["total_trials"]
                if args.output:
                    save_report(args.output, report)
    return report


async def run(args):
    import agent
    import checkpoint_service as cp
    from app import app
    from settings import CHAT_MODEL

    await cp.initialize_checkpoint_service(agent.execute_workflow_step)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval"
        ) as c:
            return await run_trials(c, args, CHAT_MODEL)
    finally:
        await cp.close_checkpoint_service()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Use paid model calls with explicit CHAT_API_KEY from environment",
    )
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--max-model-calls",
        type=int,
        default=MAX_CALLS,
        help="Live per-trial cap across planning, execution and reflection",
    )
    parser.add_argument(
        "--max-output-tokens",
        type=int,
        default=MAX_TOKENS,
        help="Live maximum output tokens per model request",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=180,
        help="Per-trial deadline in seconds, including artifact downloads",
    )
    parser.add_argument(
        "--policy", choices=["legacy", "strict", "both"], default="both"
    )
    parser.add_argument(
        "--route", choices=["direct", "workflow", "both"], default="both"
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Save progress after every trial. Live runs default to a unique JSON report in evals/",
    )
    args = parser.parse_args()
    if args.output and (
        args.output.resolve() == DATA.resolve()
        or (args.live and args.output.resolve() == HERE / "agent_results.json")
    ):
        parser.error("Use a separate output path for the dataset and live reports")
    if (
        args.limit < 1
        or args.repeat < 1
        or args.max_model_calls < 1
        or args.max_output_tokens < 1
        or not math.isfinite(args.timeout)
        or args.timeout <= 0
        or (args.live and not os.getenv("CHAT_API_KEY"))
    ):
        parser.error(
            "Use positive counts, a finite positive timeout and an explicit CHAT_API_KEY for --live"
        )
    if args.live and not args.output:
        with tempfile.NamedTemporaryFile(
            prefix="agent_live_", suffix=".json", dir=HERE, delete=False
        ) as stream:
            args.output = Path(stream.name)
        print(f"Saving live progress to {args.output}", file=sys.stderr)
    with isolated_backend(args.live):
        report = asyncio.run(run(args))
    print(report["note"], file=sys.stderr)
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
