"""Exercise the installed GEPA engine with deterministic model responses."""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

if sys.version_info >= (3, 15):
    pytest.skip("GEPA 0.1.4 supports Python <3.15", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from grade_rules import optimize_grader
from prompt_optimizer import optimize_text
from rag_state import DEFAULT_GRADE_RULE, grade_prompt

from evals.gepa_cases import load_cases

REVISED = "Require evidence for at least one fact."


def test_gepa_uses_training_feedback_then_compares_on_unseen_questions():
    train, validation, holdout = load_cases()
    seen = []
    reflections = []

    def grade(prompt):
        case = next(c for c in train + validation + holdout if c.question in prompt)
        rule = DEFAULT_GRADE_RULE if DEFAULT_GRADE_RULE in prompt else REVISED
        assert prompt == grade_prompt(case.question, case.context, rule)
        seen.append(case.case_id)
        return "yes" if rule == DEFAULT_GRADE_RULE else case.expected

    def reflect(prompt):
        reflections.append(prompt)
        return f"```\n{REVISED}\n```"

    report = optimize_grader(DEFAULT_GRADE_RULE, 1, grade, reflect)
    assert len(reflections) == 1
    trace = reflections[0]
    assert DEFAULT_GRADE_RULE in trace
    assert sum(c.question in trace for c in train) == 4
    assert any(c.feedback in trace for c in train if c.expected == "no")
    assert all(c.question not in trace for c in validation + holdout)
    assert seen[:8] == seen[16:24] == [c.case_id for c in validation]
    assert seen[8:12] == seen[12:16]
    assert seen[24:] == [c.case_id for c in holdout] * 2
    assert len(seen) + len(reflections) == 41
    assert report == {
        "candidates": [
            {"prompt": DEFAULT_GRADE_RULE, "validation_score": 0.75, "parent": None},
            {"prompt": REVISED, "validation_score": 1.0, "parent": 0},
        ],
        "best_index": 1,
        "baseline_test_score": 0.75,
        "best_test_score": 1.0,
    }


def test_no_improvement_retains_seed_and_does_not_rescore_same_holdout():
    grade, reflect = Mock(return_value="yes"), Mock(return_value=REVISED)
    report = optimize_grader(DEFAULT_GRADE_RULE, 1, grade, reflect)
    assert len(report["candidates"]) == 1
    assert report["best_index"] == 0
    assert report["baseline_test_score"] == report["best_test_score"] == 0.75
    assert grade.call_count == 8 + 4 + 4 + 8


def test_bad_output_scores_zero_and_bad_rules_never_reach_grader():
    grade = Mock(return_value="yesterday")
    report = optimize_grader(DEFAULT_GRADE_RULE, 1, grade, lambda prompt: REVISED)
    assert report["candidates"][0]["validation_score"] == 0
    grade.reset_mock()
    for rule in ("", "x" * 2001, "invalid\0rule"):
        with pytest.raises(ValueError):
            optimize_grader(rule, 1, grade, lambda prompt: REVISED)
    grade.assert_not_called()


def test_reflection_failure_is_fatal_without_retries_or_trace_dump(capsys):
    reflect = Mock(side_effect=RuntimeError("private failure"))
    with pytest.raises(RuntimeError, match="private failure"):
        optimize_grader(DEFAULT_GRADE_RULE, 3, lambda prompt: "yes", reflect)
    reflect.assert_called_once()
    output = capsys.readouterr()
    assert "private failure" not in output.out + output.err


def test_empty_reflection_does_not_trigger_a_second_model_request():
    reflect = Mock(return_value="")
    with pytest.raises(ValueError, match="non-empty reflection"):
        optimize_grader(DEFAULT_GRADE_RULE, 2, lambda prompt: "yes", reflect)
    reflect.assert_called_once()


def test_custom_text_objective_and_disjoint_feedback():
    reflect = Mock(return_value="local csv export")

    def coverage(text, required):
        return float(required in text), {"Missing keyword": required}

    report = optimize_text(
        "local",
        train=["csv"],
        validation=["export"],
        test=["local"],
        evaluate=coverage,
        reflect=reflect,
        rounds=1,
    )
    assert report["best_index"] == 1
    assert report["candidates"][1]["prompt"] == "local csv export"
    assert "Missing keyword" in reflect.call_args.args[0]
    assert "export" not in reflect.call_args.args[0]
