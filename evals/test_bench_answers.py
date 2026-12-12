"""Keep public answer metrics reproducible without API credentials or a database."""

import json

import answer_dataset as data
import answer_report
import answer_review
import bench_answers
import pytest


@pytest.mark.parametrize("milvus", [False, True])
def test_sdk_replays_exact_rows_without_generation(monkeypatch, milvus):
    def unexpected(*args):
        pytest.fail("Archived answers must never issue a generation request")

    monkeypatch.setattr(bench_answers.answer_models, "create_model", unexpected)
    path = data.LIVE_SNAPSHOT if milvus else data.SNAPSHOT
    expected = answer_report.verify(path, milvus=milvus)
    replay = bench_answers.evaluate(milvus=milvus)
    assert expected["remote_verified"] is True
    assert replay == {**expected, "remote_verified": False}


def test_archive_cannot_be_published_as_live():
    with pytest.raises(ValueError, match="upload"):
        bench_answers.evaluate(upload=True)


def test_changed_answer_and_invalid_citations_are_detected(tmp_path):
    saved = answer_report.verify()
    path = tmp_path / "altered.json"
    first = saved["runs"]["guarded"]["S01"]["output"]
    first["answer"] += "猜测"
    path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(ValueError, match="differs"):
        answer_report.verify(path)
    first["citation_ids"] = [99]
    path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(ValueError, match="citations"):
        answer_report.verify(path)


def test_annotations_are_bound_to_the_original_answers():
    _, cases, _, _ = data.fixture()
    saved = answer_report.verify()
    with pytest.raises(ValueError, match="original generation"):
        answer_review.audited(cases, [saved], {"snapshots": ["unknown"]})
    wrong = {
        "snapshots": [saved["runs_sha256"]],
        "changes": {"baseline/N01": {"previous": "correct", "reason": "changed"}},
    }
    with pytest.raises(ValueError, match="original verdict"):
        answer_review.audited(cases, [saved], wrong)


def test_published_citations_contain_all_annotated_facts():
    cases, sources = data.manual_scoring.inputs()
    first = data.manual_scoring.verify(data.DATA / "results.json")["rankings"]
    outputs = answer_review.load()["lexical"]["outputs"]
    for case in cases:
        key = case["id"]
        output = outputs[key]
        ranked = output.get("ranking", first[key]["merged"])
        cited = [ranked[i - 1] for i in output["citation_ids"]]
        ranks = data.manual_scoring.evidence_ranks(case["evidence"], cited, sources)
        assert all(ranks), key
        if not ranks:
            assert output["answer_status"] == "abstained" and not cited, key


def test_readme_matches_reviewed_counts_and_denominators():
    readme = (data.DATA.parents[1] / "README.md").read_text(encoding="utf-8")
    columns = (
        "answer_correct",
        "correct_refusal",
        "false_refusal",
        "refused",
        "task_success",
    )
    for method, result in answer_review.load().items():
        scores = result["summary"]["metrics"]
        counts = [f"{scores[k]['count']}/{scores[k]['n']}" for k in columns]
        assert "| `" + method + "` | " + " | ".join(counts) + " |" in readme
