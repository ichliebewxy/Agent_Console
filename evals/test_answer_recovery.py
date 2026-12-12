"""Resuming a LangSmith baseline must not mutate or rerun an experiment."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import answer_dataset
import answer_metrics
import answer_recovery
import answer_report
import answer_review
import ls_dataset
import pytest


@pytest.fixture
def remote():
    source = answer_report.verify()
    name, cases, rows, _ = answer_dataset.fixture()
    examples = ls_dataset.offline_examples(name, rows)
    runs = []
    feedback = []
    for case, ex in zip(cases, examples, strict=True):
        row = source["runs"]["baseline"][case["id"]]
        run_id = uuid4()
        runs.append(
            SimpleNamespace(
                id=run_id,
                trace_id=run_id,
                reference_example_id=ex.id,
                error=None,
                inputs=ex.inputs,
                outputs=row["output"],
            )
        )
        values = answer_metrics.score(case, {**row["output"], **row["review"]})
        for metric, value in values.items():
            feedback.append(
                SimpleNamespace(
                    run_id=run_id,
                    key=metric,
                    score=value,
                    comment=row["review"]["reason"],
                )
            )
    client = Mock()
    client.read_project.return_value = SimpleNamespace(
        name="agent-console-answers-baseline-test",
        reference_dataset_id=examples[0].dataset_id,
    )
    client.list_runs.return_value = runs[::-1]
    client.list_feedback.return_value = feedback
    client.list_feedback.side_effect = lambda run_ids: [
        item for item in feedback if item.run_id in run_ids
    ]
    return client, examples, source


def test_restores_completed_pairs_without_repeating_calls(remote):
    client, examples, source = remote
    result = answer_recovery.restore(client, "id", examples, "baseline")
    assert result == source["runs"]["baseline"]
    assert [len(c.kwargs["run_ids"]) for c in client.list_feedback.call_args_list] == [
        8
    ] * 4
    client.evaluate.assert_not_called()


@pytest.mark.parametrize("issue", ["dataset", "run", "feedback", "score", "comment"])
def test_resume_rejects_incomplete_or_changed_work(remote, issue):
    client, examples, _ = remote
    feedback = client.list_feedback.return_value
    if issue == "dataset":
        client.read_project.return_value.reference_dataset_id = uuid4()
    elif issue == "run":
        client.list_runs.return_value.pop()
    elif issue == "feedback":
        feedback.append(feedback[0])
    elif issue == "score":
        feedback[0].score = -1
    else:
        feedback[0].comment = None
    with pytest.raises(ValueError):
        answer_recovery.restore(client, "id", examples, "baseline")
    client.evaluate.assert_not_called()


def test_secondary_feedback_is_idempotent_and_preserves_automatic_labels(
    remote, monkeypatch
):
    client, examples, source = remote
    feedback = client.list_feedback.return_value
    original = list(feedback)

    def insert(run_id, key, **data):
        feedback.append(SimpleNamespace(run_id=run_id, key=key, **data))

    client.create_feedback.side_effect = insert
    monkeypatch.setattr(
        answer_review,
        "load",
        lambda: {
            "baseline": {
                "outputs": {
                    key: {**row["output"], **row["review"]}
                    for key, row in source["runs"]["baseline"].items()
                }
            }
        },
    )
    for _ in range(2):
        assert answer_review.publish(client, examples, "baseline", "id") == 96
    assert client.create_feedback.call_count == 96
    assert feedback[:160] == original
    assert len({f.feedback_id for f in feedback[160:]}) == 96
    feedback[-1].score = -1
    with pytest.raises(ValueError, match="Conflicting"):
        answer_review.publish(client, examples, "baseline", "id")
    assert client.create_feedback.call_count == 96
