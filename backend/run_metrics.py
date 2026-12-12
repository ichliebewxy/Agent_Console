"""Request-local accounting. Only identifiers, counts and timings are persisted."""

import json
import math
import os
import threading
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

from langchain_core.callbacks import BaseCallbackHandler

_CURRENT = ContextVar("current_usage", default=None)
_COUNTERS = (
    "model_calls",
    "model_errors",
    "reported_calls",
    "input_tokens",
    "output_tokens",
    "tool_calls",
    "tool_errors",
    "replayed",
    "tool_ms",
    "approval_ms",
    "approvals_granted",
    "approvals_denied",
)
_MAX_ROWS = 128


def _price(name, usage):
    # User-supplied rates use a single currency per deployment.
    try:
        rates = json.loads(os.getenv("MODEL_PRICES_PER_MILLION", "{}"))[name]
        pair = [float(rates[key]) for key in ("input", "output")]
        if not all(math.isfinite(x) and x >= 0 for x in pair):
            return None
        cost = (usage[0] * pair[0] + usage[1] * pair[1]) / 1_000_000
        return cost if math.isfinite(cost) else None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


class Meter:
    def __init__(self):
        self.started = perf_counter()
        self.lock = threading.Lock()
        self.counts = Counter()
        self.models = Counter()
        self.tools = Counter()
        self.timers = {}
        self.waits = []
        self.cost = 0.0

    def approval(self, decision, start, end):
        with self.lock:
            self.counts[
                "approvals_granted" if decision == "approved" else "approvals_denied"
            ] += 1
            # Parallel tool requests can wait for the same person concurrently.
            while self.waits and self.waits[-1][1] >= start:
                start = min(start, self.waits.pop()[0])
            self.waits.append((start, end))
            self.counts["approval_ms"] = round(1000 * sum(b - a for a, b in self.waits))

    def model(self, name, usage=None, *, failed=False):
        with self.lock:
            self.models[name] += 1
            self.counts["model_calls"] += 1
            self.counts["model_errors"] += int(failed)
            if usage:
                self.counts["reported_calls"] += 1
                self.counts["input_tokens"] += usage[0]
                self.counts["output_tokens"] += usage[1]
            charge = _price(name, usage) if usage else None
            self.cost = (
                None if charge is None or self.cost is None else self.cost + charge
            )

    def tool(self, event):
        with self.lock:
            key = event.get("call_id")
            phase = event["phase"]
            if phase == "start":
                self.timers[key] = perf_counter()
                self.counts["tool_calls"] += 1
                self.tools[event["tool_name"]] += 1
            else:
                start = self.timers.pop(key, None)
                if start is not None:
                    self.counts["tool_ms"] += round(1000 * (perf_counter() - start))
                self.counts["replayed"] += int(bool(event.get("replayed")))
                self.counts["tool_errors"] += int(phase in ("limit", "error"))

    def snapshot(self):
        with self.lock:
            return {
                **{k: self.counts[k] for k in _COUNTERS},
                "elapsed_ms": max(
                    0,
                    round((perf_counter() - self.started) * 1000)
                    - self.counts["approval_ms"],
                ),
                "models": dict(self.models),
                "tools": dict(self.tools),
                "estimated_cost": round(self.cost, 9)
                if self.cost is not None and self.models
                else None,
            }


@contextmanager
def measure():
    meter = Meter()
    token = _CURRENT.set(meter)
    try:
        yield meter
    finally:
        _CURRENT.reset(token)


def record_approval(decision, start, end):
    meter = _CURRENT.get()
    if meter is not None:
        meter.approval(decision, start, end)


def track_tool_event(event):
    meter = _CURRENT.get()
    if meter is not None:
        meter.tool(event)


def current_metrics():
    meter = _CURRENT.get()
    return meter.snapshot() if meter is not None else {}


class UsageCallback(BaseCallbackHandler):
    """One callback per model. No prompts or generated text enter the meter."""

    run_inline = True

    def __init__(self, model):
        self.name = model

    def on_llm_end(self, response, **kwargs):
        meter = _CURRENT.get()
        if meter is None:
            return
        rows = response.generations
        msg = getattr(rows[0][0], "message", None) if rows and rows[0] else None
        raw = (
            getattr(msg, "usage_metadata", None)
            or (response.llm_output or {}).get("token_usage")
            or {}
        )
        pair = (
            raw.get("input_tokens", raw.get("prompt_tokens")),
            raw.get("output_tokens", raw.get("completion_tokens")),
        )
        meter.model(
            self.name,
            pair if all(isinstance(x, int) and x >= 0 for x in pair) else None,
        )

    def on_llm_error(self, error, **kwargs):
        meter = _CURRENT.get()
        if meter is not None:
            meter.model(self.name, failed=True)


def accumulate(previous, row):
    total = {k: previous.get(k, 0) + row.get(k, 0) for k in (*_COUNTERS, "elapsed_ms")}
    for group in ("tools", "models"):
        total[group] = dict(Counter(previous.get(group, {})) + Counter(row[group]))
    costs = [
        item.get("estimated_cost")
        for item in (previous, row)
        if item.get("model_calls")
    ]
    total["estimated_cost"] = (
        round(sum(costs), 9) if costs and None not in costs else None
    )
    total["nodes"] = [*previous.get("nodes", []), row][-_MAX_ROWS:]
    total["node_count"] = previous.get("node_count", 0) + 1
    return total


def measured_node(name, node):
    """Sequential workflow nodes return usage with their checkpointed state."""

    async def run(state):
        with measure() as meter:
            update = await node(state)
            step = state.get("current_step_id")
            attempts = update.get("attempts") or state.get("attempts") or {}
            row = {
                **meter.snapshot(),
                "node": name,
                "step_id": step,
                "attempt": attempts.get(step, 0),
            }
            if update.get("last_error"):
                row["error_kind"] = update["last_error"].get("kind")
            update["metrics"] = accumulate(state.get("metrics") or {}, row)
            return update

    return run
