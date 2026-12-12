"""Verify LangSmith's row-level feedback before aggregating different populations."""

import time
from collections import defaultdict
from statistics import fmean

if __package__:
    from . import manual_scoring
    from .ls_metrics import score
else:
    import manual_scoring
    from ls_metrics import score


def evaluator(inputs, outputs, reference_outputs):
    return [
        {"key": key, "score": value}
        for key, value in score(inputs, outputs, reference_outputs).items()
    ]


def collect(rows, examples, method, score_fn=score):
    expected = {ex.id: ex for ex in examples}
    checked = {}
    for row in rows:
        run = row["run"]
        example = expected.pop(row["example"].id, None)
        if example is None or run is None or run.error or run.inputs != example.inputs:
            raise ValueError("Missing, failed, unexpected or duplicate target run")
        if not run.outputs or run.outputs.get("method") != method:
            raise ValueError(f"Unexpected method for {example.inputs['case_id']}")
        feedback = row["evaluation_results"]["results"]
        values = {item.key: item.score for item in feedback}
        metrics = score_fn(example.inputs, run.outputs, example.outputs)
        if len(feedback) != len(values) or values != metrics:
            raise ValueError(
                f"Missing or inconsistent feedback for {example.inputs['case_id']}"
            )
        checked[run.id] = (example, run.outputs, metrics)
    if expected or len(checked) != len(examples):
        raise ValueError("Incomplete evaluation")
    return checked


def summarize(checked):
    observations = defaultdict(list)
    misses = []
    for example, _, metrics in checked.values():
        for key, value in metrics.items():
            observations[key].append(value)
        if metrics.get("all_at_5") == 0:
            misses.append(example.inputs["case_id"])
    return {
        "runs": len(checked),
        "feedback": sum(map(len, observations.values())),
        "missing_evidence": sorted(misses),
        "metrics": {
            key: {"n": len(values), "mean": round(fmean(values), 6)}
            for key, values in sorted(observations.items())
        },
    }


def comparisons(examples, methods, sources):
    """One row per question. Preserve evidence ranks without copying full passages."""
    by_id = {
        ex.id: {"inputs": ex.inputs, "outputs": dict(ex.outputs)} for ex in examples
    }
    for mode, checked in methods.items():
        for example, output, metrics in checked.values():
            spans = []
            for doc in output["passages"]:
                name, text = doc["filename"], doc["text"]
                start = sources[name].index(text)
                spans.append([name, start, start + len(text), doc["level"]])
            manual_scoring.validate(spans, sources, mode, example.inputs["case_id"])
            ranks = manual_scoring.evidence_ranks(
                example.outputs["evidence"], spans, sources
            )
            by_id[example.id]["outputs"][mode] = {**metrics, "evidence_ranks": ranks}
    return list(by_id.values())


def feedback_for(client, run_ids):
    """Keep each request under one SDK page, even with all eight scores per run."""
    ids = list(run_ids)
    for start in range(0, len(ids), 8):
        yield from client.list_feedback(run_ids=ids[start : start + 8])


def confirm_upload(client, experiment_id, checked):
    """Account for indexing delay without launching an experiment twice."""
    client.flush()
    expected = {
        (run_id, key): value
        for run_id, (_, _, metrics) in checked.items()
        for key, value in metrics.items()
    }
    for delay in (0, 1, 2, 4, 8, 12):
        time.sleep(delay)
        runs = list(client.list_runs(project_id=experiment_id, is_root=True))
        if len(runs) < len(checked):
            continue
        if {r.id for r in runs} != checked.keys() or len(runs) != len(checked):
            raise ValueError("Unexpected runs in LangSmith")
        # A root can be indexed before the final output patch becomes visible.
        if any(not run.outputs and not run.error for run in runs):
            continue
        for run in runs:
            ex, output, _ = checked[run.id]
            if (
                run.error
                or run.reference_example_id != ex.id
                or run.inputs != ex.inputs
                or run.outputs != output
            ):
                raise ValueError("LangSmith target did not match its local example")
        feedback = list(feedback_for(client, checked))
        actual = {(item.run_id, item.key): item.score for item in feedback}
        if len(feedback) == len(expected) and actual == expected:
            return
    raise RuntimeError(f"Could not verify all traces and scores for {experiment_id}")
