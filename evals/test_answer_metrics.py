"""Check answer quality, refusal and outage accounting separately."""

import pytest
from answer_metrics import score, summarize

POSITIVE = {"id": "S", "evidence": [["manual.txt", "上限为 50"]]}
NEGATIVE = {"id": "N", "evidence": []}


def reviewed(verdict):
    return {"answer": "待审答案", "verdict": verdict}


@pytest.mark.parametrize(
    ("case", "verdict", "success", "refused", "outage", "group"),
    [
        (POSITIVE, "correct", 1, 0, 0, {"answer_correct": 1, "false_refusal": 0}),
        (POSITIVE, "incorrect", 0, 0, 0, {"answer_correct": 0, "false_refusal": 0}),
        (POSITIVE, "refused", 0, 1, 0, {"answer_correct": 0, "false_refusal": 1}),
        (POSITIVE, "unavailable", 0, 0, 1, {"answer_correct": 0, "false_refusal": 0}),
        (NEGATIVE, "refused", 1, 1, 0, {"correct_refusal": 1, "unsupported_answer": 0}),
        (
            NEGATIVE,
            "incorrect",
            0,
            0,
            0,
            {"correct_refusal": 0, "unsupported_answer": 1},
        ),
        (
            NEGATIVE,
            "unavailable",
            0,
            0,
            1,
            {"correct_refusal": 0, "unsupported_answer": 0},
        ),
    ],
)
def test_only_applicable_scores(case, verdict, success, refused, outage, group):
    assert score(case, reviewed(verdict)) == {
        "task_success": success,
        "refused": refused,
        "unavailable": outage,
        **group,
    }


def test_summary_keeps_outages_in_denominators_and_failures_in_case_order():
    cases = [dict(POSITIVE, id=k) for k in "ECF"] + [dict(NEGATIVE, id=k) for k in "DB"]
    outputs = {
        "B": reviewed("unavailable"),
        "C": reviewed("refused"),
        "D": reviewed("refused"),
        "E": reviewed("unavailable"),
        "F": reviewed("correct"),
    }
    assert summarize(cases, outputs) == {
        "runs": 5,
        "feedback": 25,
        "failed_ids": ["E", "C", "B"],
        "metrics": {
            "task_success": {"n": 5, "count": 2, "mean": 0.4},
            "refused": {"n": 5, "count": 2, "mean": 0.4},
            "unavailable": {"n": 5, "count": 2, "mean": 0.4},
            "answer_correct": {"n": 3, "count": 1, "mean": 0.333333},
            "false_refusal": {"n": 3, "count": 1, "mean": 0.333333},
            "correct_refusal": {"n": 2, "count": 1, "mean": 0.5},
            "unsupported_answer": {"n": 2, "count": 0, "mean": 0.0},
        },
    }


@pytest.mark.parametrize(
    ("case", "output"),
    [
        (NEGATIVE, reviewed("correct")),
        (POSITIVE, dict(reviewed("correct"), case_id="N")),
        (POSITIVE, reviewed([])),
        (POSITIVE, reviewed("correct ")),
        (POSITIVE, {"answer": "50"}),
        (POSITIVE, {"verdict": "unavailable", "answer": "  "}),
        (NEGATIVE, {"verdict": "refused", "answer": None}),
        (NEGATIVE, None),
        ({}, reviewed("refused")),
        ({"evidence": None}, reviewed("correct")),
        ({"evidence": [["a", " "]]}, reviewed("correct")),
    ],
)
def test_invalid_answer_or_label_fails(case, output):
    with pytest.raises(ValueError):
        score(case, output)


@pytest.mark.parametrize(
    ("cases", "ids"),
    [
        ([], ""),
        ([POSITIVE, POSITIVE], "S"),
        ([POSITIVE], "SN"),
        ([POSITIVE, NEGATIVE], "S"),
        ([POSITIVE, NEGATIVE], "ST"),
        ([{"id": " ", "evidence": []}], " "),
    ],
)
def test_coverage_must_be_exact(cases, ids):
    with pytest.raises(ValueError):
        summarize(cases, {k: reviewed("refused") for k in ids})
