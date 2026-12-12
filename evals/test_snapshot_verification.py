"""Catch corrupted or incomplete benchmark reports before trusting their summaries."""

import json

import check
import pytest


def load_report(filename):
    return json.loads((check.HERE / filename).read_text(encoding="utf-8"))


def save_report(folder, report):
    path = folder / "copy.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def test_replay_error_names_the_variant_and_case(tmp_path):
    report = load_report("agent_results.json")
    row = report["trials"]["workflow_strict"][0]
    row["error_kind"] = "timeout"
    with pytest.raises(ValueError, match=f"workflow_strict.*{row['id']}.*timeout"):
        check.verify_delivery(save_report(tmp_path, report))


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("calls", "usage, model calls"),
        ("hits", "write counts"),
        ("pass_rate", "live summary mismatch"),
    ],
)
def test_live_counts_are_checked_before_publishing_rates(tmp_path, field, message):
    report = load_report("live_results.json")
    row = report["trials"]["direct_strict"][0]
    if field == "calls":
        row["started_model_calls"] = report["max_model_calls"] + 1
    elif field == "hits":
        row["writes"]["hits"] = row["writes"]["expected"] + 1
    else:
        report["summary"]["direct_strict"]["pass_rate"] = -1
    with pytest.raises(ValueError, match=message):
        check.verify_live(save_report(tmp_path, report))


def test_retrieval_evidence_must_exist_in_the_corpus(tmp_path):
    report = load_report("retrieval_results.json")
    row = report["cases"][0]
    row["results"]["dense"]["top5"] = ["missing-document"]
    with pytest.raises(ValueError, match=row["id"]):
        check.verify_retrieval(save_report(tmp_path, report))
