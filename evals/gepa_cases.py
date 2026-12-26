"""Build disjoint relevance-grading splits from the verified public manual run."""

from dataclasses import dataclass
from typing import Literal

from backend.rag_state import format_docs
from evals import ls_dataset, ls_metrics


@dataclass(frozen=True)
class GradeCase:
    case_id: str
    question: str
    context: str
    expected: Literal["yes", "no"]
    feedback: str


def load_cases() -> tuple[list[GradeCase], list[GradeCase], list[GradeCase]]:
    """Assign each S/M/N quartet to train, train, validation, test by question ID."""
    _, rows, sources, archive = ls_dataset.fixture()
    retrieve = ls_dataset.target_for("merged", sources, archive)
    train, validation, test = [], [], []
    splits = (train, train, validation, test)
    for row in rows:
        inputs = row["inputs"]
        case_id = inputs["case_id"]
        outputs = retrieve(inputs)
        metrics = ls_metrics.score(inputs, outputs, row["outputs"])
        # 'no' discards the original passages, so even partial evidence is useful.
        hit = metrics.get("hit_at_5", 0)
        if hit:
            facts = " | ".join(phrase for _, phrase in row["outputs"]["evidence"])
            feedback = f"Keep passages supporting even one of these facts: {facts}"
        else:
            feedback = "No labeled evidence in these passages. Topic overlap alone is insufficient."
        split = splits[(int(case_id[1:]) - 1) % 4]
        split.append(
            GradeCase(
                case_id=case_id,
                question=inputs["question"],
                context=format_docs(outputs["passages"]),
                expected="yes" if hit else "no",
                feedback=feedback,
            )
        )
    return train, validation, test
