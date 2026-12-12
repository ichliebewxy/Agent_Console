"""Compare delivery policies against fixed candidates or an opt-in file-only agent."""

import argparse
import asyncio
import json
import math
import os
import sys
import tempfile
from itertools import product
from pathlib import Path

if __package__:
    from . import delivery_http, delivery_runtime, delivery_scoring
else:
    import delivery_http
    import delivery_runtime
    import delivery_scoring

HERE = Path(__file__).resolve().parent
DATA = HERE / "agent_cases.json"
MAX_CALLS = 12
MAX_TOKENS = 4096

# Keep existing imports and the trial setup hook used by offline clients.
_ACTIVE = delivery_runtime._ACTIVE
CallLimit = delivery_runtime.CallLimit
LiveTrial = delivery_runtime.LiveTrial
isolated_backend = delivery_runtime.isolated_backend
live_model = delivery_runtime.live_model
observed_writer = delivery_runtime.observed_writer
configure = delivery_runtime.configure
_STATUS = delivery_http.TRIAL_STATUSES
_NODES = delivery_http._NODES
error_kind = delivery_http.error_kind
USAGE_FIELDS = delivery_scoring.USAGE_FIELDS
stratum = delivery_scoring.stratum
select_cases = delivery_scoring.select_cases
checks = delivery_scoring.checks
exact = delivery_scoring.exact
failure_reason = delivery_scoring.failure_reason
summarize = delivery_scoring.summarize
save_report = delivery_scoring.save_report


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
    """Run one bounded attempt, recording only counters on errors or timeout."""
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
            await delivery_http.evaluate_chat(client, payload, case["expected"], row)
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


async def run_trials(client, args, model):
    """Rotate route order per task and atomically persist each completed trial."""
    source = DATA.read_text(encoding="utf-8")
    cases = json.loads(source)
    if len({r["id"] for r in cases}) != len(cases) or not cases:
        raise ValueError("Missing or duplicate case ID")
    selected = select_cases(cases, args.live, args.limit)
    routes = ["direct", "workflow"] if args.route == "both" else [args.route]
    policies = ["legacy", "strict"] if args.policy == "both" else [args.policy]
    variants = list(product(routes, policies))
    max_calls = getattr(args, "max_model_calls", MAX_CALLS)
    max_tokens = getattr(args, "max_output_tokens", MAX_TOKENS)
    report = delivery_scoring.new_report(
        source, selected, variants, args, model, max_calls, max_tokens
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
    async with delivery_runtime.backend_client() as (client, model):
        return await run_trials(client, args, model)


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
