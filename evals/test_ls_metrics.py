"""Confirm feedback matches the local top-five benchmark for every query."""

import manual_scoring
import pytest
from ls_metrics import score

INPUTS = {"case_id": "M", "question": "Which limits apply?"}
REFERENCE = {"evidence": [["a.txt", "one"], ["b.txt", "two"]]}
ONE = {"filename": "a.txt", "text": "one"}
TWO = {"filename": "b.txt", "text": "two"}


@pytest.mark.parametrize("mode", manual_scoring.MODES)
def test_feedback_matches_all_archived_queries(mode):
    cases, sources = manual_scoring.inputs()
    report = manual_scoring.verify(manual_scoring.DATA / "results.json")
    answerable, negatives, multi = [], [], []
    for case in cases:
        spans = report["rankings"][case["id"]][mode]
        passages = [
            {"filename": name, "text": sources[name][start:end], "level": level}
            for name, start, end, level in spans
        ]
        gold = case["evidence"]
        feedback = score(
            {"case_id": case["id"], "question": case["query"]},
            {"passages": passages},
            {"evidence": gold},
        )
        assert feedback["context_chars"] == sum(
            end - start for _, start, end, _ in spans
        )
        assert feedback["distinct_top5"] == 1
        if gold:
            ranks = manual_scoring.evidence_ranks(gold, spans, sources)
            assert feedback["hit_at_5"] == int(any(ranks))
            assert feedback["all_at_5"] == int(all(ranks))
            assert feedback["evidence_recall_at_5"] == sum(map(bool, ranks)) / len(gold)
            assert "negative_has_candidates" not in feedback
            answerable.append(feedback)
            if len(gold) > 1:
                multi.append(feedback)
        else:
            negatives.append(feedback)

    assert (len(answerable), len(multi), len(negatives)) == (24, 8, 8)
    summary = report["summary"][mode]
    assert sum(row["hit_at_5"] for row in answerable) == summary["hits_at_5"]
    assert sum(row["all_at_5"] for row in answerable) == summary["all_at_5"]
    assert sum(row["all_at_5"] for row in multi) == summary["multi_all_at_5"]
    assert (
        sum(row["negative_has_candidates"] for row in negatives)
        == summary["negatives_with_candidates"]
    )
    mean = sum(row["context_chars"] for row in answerable + negatives) / len(cases)
    assert round(mean, 1) == summary["mean_chars"]


def test_first_five_keep_duplicate_cost_without_inflating_evidence():
    passages = [
        ONE,
        {**ONE, "chunk_id": "second-parent"},
        {"filename": "a.txt", "text": "two"},
        {"filename": "b.txt", "text": "tw"},
        {"filename": "b.txt", "text": "o"},
        TWO,
    ]
    assert score(INPUTS, {"passages": passages}, REFERENCE) == {
        "hit_at_5": 1,
        "all_at_5": 0,
        "evidence_recall_at_5": 0.5,
        "context_chars": 12,
        "distinct_top5": 0,
    }


def test_one_passage_can_supply_several_phrases_and_sources_remain_distinct():
    passages = [{"filename": name, "text": "甲乙"} for name in ("a.txt", "b.txt")]
    feedback = score(
        INPUTS,
        {"passages": passages},
        {"evidence": [["a.txt", "甲"], ["a.txt", "乙"], ["b.txt", "甲"]]},
    )
    assert feedback["distinct_top5"] == 1
    assert feedback["context_chars"] == 4
    assert feedback["all_at_5"] == feedback["evidence_recall_at_5"] == 1


def test_no_retrieval_counts_as_a_miss_for_labeled_questions():
    feedback = score(INPUTS, {"passages": []}, REFERENCE)
    assert (
        feedback["all_at_5"]
        == feedback["hit_at_5"]
        == feedback["evidence_recall_at_5"]
        == 0
    )
    assert "negative_has_candidates" not in feedback


@pytest.mark.parametrize("passages", [[], [ONE]])
def test_unanswerable_questions_never_contribute_to_hit_rate(passages):
    assert score(INPUTS, {"passages": passages}, {"evidence": []}) == {
        "negative_has_candidates": int(bool(passages)),
        "context_chars": 3 * len(passages),
        "distinct_top5": 1,
    }


@pytest.mark.parametrize(
    ("inputs", "outputs", "reference"),
    [
        (None, {"passages": []}, REFERENCE),
        ({"case_id": "M", "question": " "}, {"passages": []}, REFERENCE),
        (INPUTS, {}, REFERENCE),
        (INPUTS, {"passages": "failed"}, REFERENCE),
        (INPUTS, {"passages": [{"filename": "a.txt", "text": ""}]}, REFERENCE),
        (INPUTS, {"passages": []}, {}),
        (INPUTS, {"passages": []}, {"evidence": ["ab"]}),
        (INPUTS, {"passages": []}, {"evidence": [["x", " "]]}),
        (INPUTS, {"passages": []}, {"evidence": [["x", "a"], ["x", "a"]]}),
    ],
)
def test_malformed_input_is_not_marked_as_a_valid_result(inputs, outputs, reference):
    with pytest.raises(ValueError):
        score(inputs, outputs, reference)
