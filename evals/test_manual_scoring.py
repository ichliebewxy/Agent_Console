"""Keep the published retrieval comparison grounded in the uploaded text."""

import json

import manual_scoring as scoring
import pytest


def test_overlapping_windows_and_wrong_source_do_not_inflate_evidence():
    sources = {"a": "alpha beta gamma", "b": "alpha beta gamma"}
    spans = [["a", 0, 10, 3], ["a", 0, 16, 3]]
    gold = [["a", "alpha"], ["b", "beta"]]
    assert scoring.evidence_ranks(gold, spans, sources) == [1, None]
    assert scoring.evidence_ranks(gold, spans + [["b", 0, 10, 3]], sources) == [1, 3]


def test_partial_hit_is_not_full_coverage_and_no_answer_is_separate():
    sources = {"guide": "early later"}
    cases = [
        {"id": "m", "evidence": [["guide", "early"], ["guide", "later"]]},
        {"id": "n", "evidence": []},
    ]
    rankings = {
        c["id"]: {m: [["guide", 0, 5, 3]] for m in scoring.MODES} for c in cases
    }
    summary = scoring.score(cases, sources, rankings)["merged"]
    assert summary["hits_at_5"] == 1
    assert summary["all_at_5"] == summary["multi_all_at_5"] == 0
    assert summary["negatives_with_candidates"] == 1


@pytest.mark.parametrize(
    "span", [["missing", 0, 1, 3], ["a", 0, 4, 3], ["a", -1, 1, 3], ["a", 0, 1, 1]]
)
def test_cannot_credit_missing_text_or_parent_as_leaf(span):
    with pytest.raises(ValueError, match="Invalid source span"):
        scoring.validate([span], {"a": "doc"}, "dense", "S01")


@pytest.mark.parametrize("field", ["sha256", "rankings", "summary", "leaves"])
def test_corrupted_or_incomplete_report_fails_offline(tmp_path, field):
    original = scoring.verify(scoring.DATA / "results.json")
    original[field].pop(next(iter(original[field])))
    target = tmp_path / "corrupt.json"
    target.write_text(json.dumps(original), encoding="utf-8")
    with pytest.raises(ValueError):
        scoring.verify(target)


def test_live_check_detects_regression_on_only_the_second_phrase():
    report = scoring.verify(scoring.DATA / "results.json")
    cases, sources = scoring.inputs()
    spans = report["rankings"]["M02"]["hybrid"]
    report["rankings"]["M02"]["hybrid"] = spans[:1]
    report["summary"] = scoring.score(cases, sources, report["rankings"])
    with pytest.raises(ValueError, match="hybrid all_at_5"):
        scoring.check_run(report)


def test_live_check_detects_unrelated_duplicate_even_if_all_evidence_is_found():
    report = scoring.verify(scoring.DATA / "results.json")
    cases, sources = scoring.inputs()
    spans = report["rankings"]["N01"]["merged"]
    spans[-1] = spans[0]
    report["summary"] = scoring.score(cases, sources, report["rankings"])
    with pytest.raises(ValueError, match="Repeated source span: N01 merged"):
        scoring.check_run(report)
