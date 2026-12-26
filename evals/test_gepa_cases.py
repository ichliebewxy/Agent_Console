"""Check the grading contract and the public data used by GEPA."""

from collections import Counter

from backend.rag_state import DEFAULT_GRADE_RULE, grade_prompt, parse_grade
from evals import manual_scoring
from evals.gepa_cases import load_cases


def test_default_prompt_matches_original_and_treats_braces_as_text():
    original = (
        "You are a grader assessing relevance of a retrieved document to a user question.\n"
        "Here is the retrieved document:\n\n{context}\n\n"
        "Here is the user question: {question}\n"
        "If the document contains keywords or semantic meaning related to the question, "
        "grade it as relevant. Give a binary score 'yes' or 'no'.\n"
        "Return exactly one word: yes or no."
    )
    question, context = "What is {x}?", '{"x": 1}'
    expected = original.format(question=question, context=context)
    assert grade_prompt(question, context, DEFAULT_GRADE_RULE) == expected
    rule = "Consider {context} and {question}."
    assert grade_prompt(question, context, rule) == expected.replace(
        DEFAULT_GRADE_RULE, rule
    )


def test_only_explicit_binary_grades_are_valid():
    assert parse_grade([{"text": " YES"}, "。", None]) == "yes"
    assert parse_grade(" NO！ ") == "no"
    for response in ("not sure", "yes or no", None, [{"text": 1}]):
        assert parse_grade(response) == "unknown"


def test_splits_are_disjoint_stratified_and_reproducible():
    splits = load_cases()
    assert splits == load_cases()
    for group, size in zip(splits, (16, 8, 8), strict=True):
        assert len(group) == size
        assert Counter(c.case_id[0] for c in group) == {
            "S": size // 2,
            "M": size // 4,
            "N": size // 4,
        }
    assert len({c.case_id for group in splits for c in group}) == 32


def test_labels_match_verified_merged_spans_including_partial_hits():
    cases, sources = manual_scoring.inputs()
    archive = manual_scoring.verify(manual_scoring.DATA / "results.json")
    examples = {c.case_id: c for split in load_cases() for c in split}
    for case in cases:
        example = examples[case["id"]]
        spans = archive["rankings"][case["id"]]["merged"]
        ranks = manual_scoring.evidence_ranks(case["evidence"], spans, sources)
        assert example.expected == ("yes" if any(ranks) else "no")
        assert example.question == case["query"]
        assert example.feedback and example.feedback not in example.context
        for name, start, end, _ in spans:
            assert sources[name][start:end] in example.context
    assert examples["M04"].expected == "yes"
