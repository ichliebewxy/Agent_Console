"""Measure /chat latency and verify signed downloads with redacted error reports."""

import math
from time import perf_counter

import httpx

if __package__:
    from .delivery_scoring import USAGE_FIELDS, exact
else:
    from delivery_scoring import USAGE_FIELDS, exact

TRIAL_STATUSES = {"completed", "failed", "waiting_user", "fused"}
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


def _read_usage(metrics, row):
    """Retain only numeric counters and known workflow node identifiers."""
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


async def evaluate_chat(client, payload, expected, row):
    """Keep the completion claim and usage even if a later download fails."""
    start = perf_counter()
    try:
        response = await client.post("/chat", json=payload)
    finally:
        row["latency_ms"] = round(1000 * (perf_counter() - start), 2)
    data = response.raise_for_status().json()
    run = data.get("workflow")
    if bool(run) != (row["route"] == "workflow"):
        row["error_kind"] = "wrong_route"
        return
    status = run["run_status"] if run else data["acceptance"]["status"]
    if status not in TRIAL_STATUSES:
        raise ValueError("Unknown trial outcome")
    row["claimed"] = status == "completed"
    _read_usage(data["metrics"], row)
    outputs = {}
    for file in data["artifacts"]:
        content = (await client.get(file["download_url"])).raise_for_status().content
        outputs[file["path"]] = content.decode("utf-8-sig")
    good = exact(expected, outputs)
    row["status"] = status
    row["pass"] = row["claimed"] and good
    row["false_completion"] = row["claimed"] and not good
