"""Exercise LangSmith verification and dataset reuse without any remote calls."""

from types import SimpleNamespace
from unittest.mock import Mock

import ls_dataset
import ls_results
import pytest
from langsmith.utils import LangSmithNotFoundError


@pytest.fixture
def batch():
    name, data, sources, archive = ls_dataset.fixture()
    samples = [data[0], data[-1]]
    examples = ls_dataset.offline_examples(name, samples)
    target = ls_dataset.target_for("merged", sources, archive)
    rows = []
    for ex in examples:
        output = target(ex.inputs)
        run = SimpleNamespace(
            id=f"run-{ex.id}",
            inputs=ex.inputs,
            outputs=output,
            reference_example_id=ex.id,
            error=None,
        )
        scores = ls_results.evaluator(ex.inputs, output, ex.outputs)
        feedback = [SimpleNamespace(run_id=run.id, **item) for item in scores]
        rows.append(
            {"run": run, "example": ex, "evaluation_results": {"results": feedback}}
        )
    return SimpleNamespace(name=name, data=samples, examples=examples, rows=rows)


@pytest.mark.parametrize(
    "problem", ["error", "missing", "duplicate", "method", "score"]
)
def test_collect_rejects_unreliable_rows(batch, problem):
    rows = batch.rows
    if problem == "error":
        rows[0]["run"].error = "failed"
    elif problem == "missing":
        rows.pop()
    elif problem == "duplicate":
        rows.append(rows[0])
    elif problem == "method":
        rows[0]["run"].outputs["method"] = "dense"
    else:
        rows[0]["evaluation_results"]["results"][0].score = -1
    with pytest.raises(ValueError):
        ls_results.collect(rows, batch.examples, "merged")


@pytest.fixture
def upload(batch, monkeypatch):
    monkeypatch.setattr(ls_results, "time", SimpleNamespace(sleep=Mock()))
    checked = ls_results.collect(batch.rows, batch.examples, "merged")
    runs = [row["run"] for row in batch.rows]
    scores = [v for row in batch.rows for v in row["evaluation_results"]["results"]]
    return Mock(), checked, runs, scores


def test_indexing_delays_only_retry_readback(upload):
    client, checked, runs, scores = upload
    client.list_runs.side_effect = [runs[:1], runs, runs[::-1]]
    client.list_feedback.side_effect = [scores[:-1], scores[::-1]]
    ls_results.confirm_upload(client, "experiment", checked)
    client.flush.assert_called_once()
    client.list_runs.assert_called_with(project_id="experiment", is_root=True)
    client.list_feedback.assert_called_with(run_ids=list(checked))
    client.evaluate.assert_not_called()


def test_indexed_root_can_precede_its_output_patch(upload):
    client, checked, runs, scores = upload
    initial = SimpleNamespace(**{**vars(runs[0]), "outputs": None})
    client.list_runs.side_effect = [[initial, runs[1]], runs]
    client.list_feedback.return_value = scores
    ls_results.confirm_upload(client, "experiment", checked)
    assert client.list_runs.call_count == 2
    client.evaluate.assert_not_called()


def test_wrong_remote_score_cannot_pass_even_with_expected_count(upload):
    client, checked, runs, scores = upload
    scores[0].score = -1
    client.list_runs.return_value = runs
    client.list_feedback.return_value = scores
    with pytest.raises(RuntimeError, match="experiment"):
        ls_results.confirm_upload(client, "experiment", checked)


def test_run_points_at_wrong_example(upload):
    client, checked, runs, _ = upload
    runs[0].reference_example_id = runs[1].reference_example_id
    client.list_runs.return_value = runs
    with pytest.raises(ValueError):
        ls_results.confirm_upload(client, "experiment", checked)


def test_only_create_once_and_restore_case_order_on_reuse(batch):
    client = Mock()
    dataset = SimpleNamespace(id=batch.examples[0].dataset_id)
    client.read_dataset.side_effect = [LangSmithNotFoundError("missing"), dataset]
    client.create_dataset.return_value = dataset
    client.list_examples.return_value = batch.examples[::-1]
    for _ in range(2):
        result = ls_dataset.remote_examples(client, batch.name, batch.data)
        assert result == batch.examples
    client.create_dataset.assert_called_once()
    client.create_examples.assert_called_once_with(
        dataset_id=dataset.id, examples=batch.data
    )


@pytest.mark.parametrize("problem", ["duplicate", "incomplete", "changed"])
def test_reject_modified_dataset_without_overwriting(batch, problem):
    client = Mock()
    if problem == "duplicate":
        batch.examples[1] = batch.examples[0]
    elif problem == "incomplete":
        batch.examples.pop()
    else:
        batch.examples[0].outputs["evidence"] = []
    client.list_examples.return_value = batch.examples
    with pytest.raises(ValueError):
        ls_dataset.remote_examples(client, batch.name, batch.data)
    client.create_dataset.assert_not_called()
    client.create_examples.assert_not_called()
