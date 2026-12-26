"""Run a single-component GEPA search with an application-supplied evaluator."""

from collections.abc import Callable
from statistics import mean
from typing import Any

import gepa
from gepa.utils.stop_condition import MaxCandidateProposalsStopper

Evaluator = Callable[[str, Any], tuple[float, dict]]


class _QuietLogger:
    def log(self, message):
        # GEPA's default logger can include raw model exceptions and traces.
        pass


class _TextAdapter(gepa.GEPAAdapter):
    def __init__(self, evaluate: Evaluator):
        self.evaluate_one = evaluate

    def evaluate(self, batch, candidate, capture_traces=False):
        text = candidate["text"]
        if not text.strip():
            raise ValueError("Empty candidate")
        outputs, scores = [], []
        for case in batch:
            score, trace = self.evaluate_one(text, case)
            if not 0 <= score <= 1 or not isinstance(trace, dict):
                raise ValueError("Expected a score in [0, 1] and a feedback dictionary")
            scores.append(float(score))
            outputs.append(trace)
        return gepa.EvaluationBatch(
            outputs=outputs,
            scores=scores,
            trajectories=outputs if capture_traces else None,
        )

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        return {"text": eval_batch.trajectories}


def optimize_text(
    seed: str,
    *,
    train: list,
    validation: list,
    test: list,
    evaluate: Evaluator,
    reflect: Callable[[str], str],
    rounds: int = 3,
    reflection_template: str | None = None,
) -> dict:
    """Score each (candidate, example) with evaluate and reflect on training feedback.

    Supply disjoint datasets. Only training traces go into the reflection prompt.
    Callers own any model budget and deployment of the selected candidate.
    """
    if not train or not validation or not test or type(rounds) is not int or rounds < 1:
        raise ValueError(
            "Three non-empty splits and a positive round count are required"
        )
    adapter = _TextAdapter(evaluate)
    reflection_failure = None

    def reflect_once(prompt):
        # GEPA retries failed batch reflection per item and may otherwise skip
        # the failed proposal. Do not retry a paid call or report a false success.
        nonlocal reflection_failure
        if reflection_failure is not None:
            raise reflection_failure
        try:
            proposal = reflect(prompt)
            if not isinstance(proposal, str) or not proposal.strip():
                raise ValueError("Expected a non-empty reflection")
            return proposal
        except Exception as exc:
            reflection_failure = exc
            raise

    result = gepa.optimize(
        seed_candidate={"text": seed},
        trainset=train,
        valset=validation,
        adapter=adapter,
        reflection_lm=reflect_once,
        reflection_prompt_template=reflection_template,
        reflection_minibatch_size=min(4, len(train)),
        candidate_selection_strategy="pareto",
        stop_callbacks=[
            MaxCandidateProposalsStopper(rounds),
            lambda state: reflection_failure is not None,
        ],
        logger=_QuietLogger(),
        track_best_outputs=False,
        seed=7,
    )
    if reflection_failure is not None:
        raise reflection_failure

    # The holdout is never passed to the search or used to pick a runner-up.
    best = result.best_idx
    baseline_score = mean(adapter.evaluate(test, result.candidates[0]).scores)
    best_score = (
        mean(adapter.evaluate(test, result.candidates[best]).scores)
        if best
        else baseline_score
    )
    return {
        "candidates": [
            {
                "prompt": candidate["text"],
                "validation_score": result.val_aggregate_scores[i],
                "parent": result.parents[i][0] if i else None,
            }
            for i, candidate in enumerate(result.candidates)
        ],
        "best_index": best,
        "baseline_test_score": baseline_score,
        "best_test_score": best_score,
    }
