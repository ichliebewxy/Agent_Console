"""Select synthetic tasks and score exact downloads and write paths."""

import csv
import hashlib
import io
import json
import math
import tempfile
from collections import Counter, defaultdict
from itertools import zip_longest
from pathlib import Path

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


def summarize(rows, repeats=1):
    """Count every trial and only publish rates and costs with known denominators."""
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


def new_report(source, selected, variants, args, model, max_calls, max_tokens):
    """Record the input digest, trial count and billing limits before execution."""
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
    return report
