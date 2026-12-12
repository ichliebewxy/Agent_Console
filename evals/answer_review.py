"""Apply published second-pass decisions only to the exact reviewed generations."""

import json
import time
from uuid import uuid5

if __package__:
    from . import answer_dataset as data
    from . import answer_metrics, answer_recovery, answer_report, ls_results
else:
    import answer_dataset as data
    import answer_metrics
    import answer_recovery
    import answer_report
    import ls_results

REVIEWS = data.DATA / "answer_reviews.json"


def audited(cases, snapshots, decisions):
    if decisions["snapshots"] != [s["runs_sha256"] for s in snapshots]:
        raise ValueError("Review only applies to the original generation snapshots")
    changes = dict(decisions["changes"])
    results = {}
    for snapshot in snapshots:
        for method, rows in snapshot["runs"].items():
            if method in results:
                raise ValueError("Duplicate answer strategy")
            outputs = {}
            for key, row in rows.items():
                review = row["review"]
                change = changes.pop(f"{method}/{key}", None)
                if change:
                    if (
                        review["verdict"] != change["previous"]
                        or not change["reason"].strip()
                    ):
                        raise ValueError("Review does not match the original verdict")
                    review = change
                outputs[key] = {**row["output"], **review}
            results[method] = {
                "outputs": outputs,
                "summary": answer_metrics.summarize(cases, outputs),
            }
    if changes:
        raise ValueError("Unmatched review decisions")
    return results


def load():
    _, cases, _, _ = data.fixture()
    snapshots = [
        answer_report.verify(),
        answer_report.verify(data.PILOT, milvus=True),
        answer_report.verify(data.LIVE_SNAPSHOT, milvus=True),
    ]
    decisions = json.loads(REVIEWS.read_text(encoding="utf-8"))
    return audited(cases, snapshots, decisions)


def publish(client, examples, method, project_id):
    """Leave the original judge scores intact. Resume missing feedback only."""
    path = {"adaptive": data.PILOT, "lexical": data.LIVE_SNAPSHOT}.get(method)
    snapshot = (
        answer_report.verify(path, milvus=True) if path else answer_report.verify()
    )
    remote = answer_recovery.restore(client, project_id, examples, method)
    if remote != snapshot["runs"][method]:
        raise ValueError("Remote answers differ from the reviewed set")
    outputs = load()[method]["outputs"]
    runs = list(client.list_runs(project_id=project_id, is_root=True))
    expected = {}
    gold = {ex.id: ex.outputs["evidence"] for ex in examples}
    traces = {run.id: run.trace_id for run in runs}
    for run in runs:
        key = run.inputs["case_id"]
        item = outputs[key]
        metrics = answer_metrics.score(
            {"evidence": gold[run.reference_example_id]}, item
        )
        for metric in ("task_success", "refused", "answer_correct", "correct_refusal"):
            if metric in metrics:
                expected[run.id, "reviewed_" + metric] = metrics[metric], item["reason"]

    def read():
        entries = [
            f
            for f in ls_results.feedback_for(client, traces)
            if f.key.startswith("reviewed_")
        ]
        values = {(f.run_id, f.key): (f.score, f.comment) for f in entries}
        if len(entries) != len(values) or not values.items() <= expected.items():
            raise ValueError("Conflicting reviewed scores")
        return values

    existing = read()
    for (run_id, key), (score, reason) in expected.items():
        if (run_id, key) not in existing:
            client.create_feedback(
                run_id,
                key,
                score=score,
                comment=reason,
                trace_id=traces[run_id],
                feedback_id=uuid5(run_id, key),
            )
    client.flush()
    for delay in (0, 1, 2, 4, 8):
        time.sleep(delay)
        if read() == expected:
            return len(expected)
    raise RuntimeError("Incomplete secondary feedback")


if __name__ == "__main__":
    for method, result in load().items():
        metrics = result["summary"]["metrics"]
        counts = [f"{key}={item['count']}/{item['n']}" for key, item in metrics.items()]
        print(method, *counts, "failed_ids=", result["summary"]["failed_ids"])
