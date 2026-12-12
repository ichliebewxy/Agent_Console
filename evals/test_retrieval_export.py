"""Check that public samples can reconstruct the original retrieval inputs."""

import csv

import bench_retrieval
import export_retrieval
import pytest


def test_questions_and_text_round_trip(tmp_path):
    export_retrieval.publish(tmp_path, check=False)
    samples, documents = bench_retrieval.dataset()
    texts = (tmp_path / "synthetic.txt").read_text(encoding="utf-8").splitlines()
    assert texts == list(documents.values())
    with (tmp_path / "questions.csv").open(encoding="utf-8", newline="") as stream:
        for row, case in zip(csv.DictReader(stream), samples, strict=True):
            assert all(row[key] == case[key] for key in ("id", "group", "query"))
            assert row["gold_chunk_ids"].split() == case["gold"]
            assert [texts[int(i) - 1] for i in row["gold_lines"].split()] == case[
                "evidence"
            ]


def test_page_shows_missed_evidence_and_unanswerable_candidates():
    page = export_retrieval.exports()["README.md"]
    rows = {
        line.split("|", 2)[1].strip(): line
        for line in page.splitlines()
        if line.startswith("| ")
    }
    assert "synthetic.txt#L20" in rows["SEM05"]
    assert rows["SEM05"].endswith("| 1 | 未命中 |")
    assert rows["MULTI01"].endswith("| 1、2 | 1、2 |")
    assert "混合 v2 首条候选" in page
    assert "[MULTI01-1](synthetic.txt#L31)" in rows["NEG03"]


def test_check_detects_drift_without_overwriting(tmp_path):
    export_retrieval.publish(tmp_path, check=False)
    export_retrieval.publish(tmp_path, check=True)
    path = tmp_path / "synthetic.txt"
    path.write_text("modified", encoding="utf-8")
    with pytest.raises(ValueError, match="synthetic.txt"):
        export_retrieval.publish(tmp_path, check=True)
    assert path.read_text(encoding="utf-8") == "modified"
