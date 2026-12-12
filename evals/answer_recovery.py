"""Read a completed experiment after interruption without repeating paid calls."""

from collections import defaultdict

if __package__:
    from . import answer_metrics, ls_results
else:
    import answer_metrics
    import ls_results


def restore(client, project_id, examples, method):
    project = client.read_project(project_id=project_id)
    if (
        not project.name.startswith(f"agent-console-answers-{method}-")
        or project.reference_dataset_id != examples[0].dataset_id
    ):
        raise ValueError("Experiment does not match this method and dataset")
    runs = list(client.list_runs(project_id=project_id, is_root=True))
    if len(runs) != len(examples):
        raise ValueError("Incomplete experiment")
    by_run = defaultdict(dict)
    for item in ls_results.feedback_for(client, (r.id for r in runs)):
        if item.key.startswith("reviewed_"):
            continue
        if item.key in by_run[item.run_id]:
            raise ValueError("Duplicate feedback")
        by_run[item.run_id][item.key] = item

    expected = {ex.id: ex for ex in examples}
    restored = {}
    for run in runs:
        ex = expected.pop(run.reference_example_id, None)
        if not ex or run.error or run.inputs != ex.inputs or not run.outputs:
            raise ValueError("Missing or failed run")
        key = ex.inputs["case_id"]
        if run.outputs.get("method") != method:
            raise ValueError("Wrong method")
        feedback = by_run.pop(run.id, {})
        scores = {k: v.score for k, v in feedback.items()}
        verdict = "incorrect"
        for metric, label in [
            ("unavailable", "unavailable"),
            ("refused", "refused"),
            ("answer_correct", "correct"),
        ]:
            if scores.get(metric) == 1:
                verdict = label
                break
        case = {"id": key, "evidence": ex.outputs["evidence"]}
        if scores != answer_metrics.score(case, {**run.outputs, "verdict": verdict}):
            raise ValueError("Inconsistent feedback")
        reason = feedback["task_success"].comment
        if not reason:
            raise ValueError("Missing review rationale")
        restored[key] = {
            "output": run.outputs,
            "review": {"verdict": verdict, "reason": reason},
        }
    if by_run or expected:
        raise ValueError("Unexpected feedback or missing examples")
    return {ex.inputs["case_id"]: restored[ex.inputs["case_id"]] for ex in examples}
