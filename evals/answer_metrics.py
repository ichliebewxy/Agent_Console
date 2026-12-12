"""Score independently reviewed final answers, never the retrieved passages."""

from collections import Counter

VERDICTS = ("correct", "incorrect", "refused", "unavailable")


def _nonblank(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_evidence(items) -> bool:
    return isinstance(items, list) and all(
        isinstance(pair, list) and len(pair) == 2 and all(map(_nonblank, pair))
        for pair in items
    )


def score(case: dict, output: dict) -> dict[str, int]:
    """Keep unavailable runs in each applicable denominator without credit."""
    if not isinstance(case, dict) or not _valid_evidence(case.get("evidence")):
        raise ValueError("Expected a case with an evidence list")
    if not isinstance(output, dict) or not _nonblank(output.get("answer")):
        raise ValueError("Expected a nonempty final answer")
    if "case_id" in output and output["case_id"] != case.get("id"):
        raise ValueError("Review does not match its case ID")
    verdict = output.get("verdict")
    if verdict not in VERDICTS:
        raise ValueError("Unknown answer verdict")
    answerable = bool(case["evidence"])
    if not answerable and verdict == "correct":
        raise ValueError("An unanswerable question cannot be marked correct")

    refused = int(verdict == "refused")
    metrics = {
        "task_success": int(verdict == ("correct" if answerable else "refused")),
        "refused": refused,
        "unavailable": int(verdict == "unavailable"),
    }
    if answerable:
        metrics.update(answer_correct=int(verdict == "correct"), false_refusal=refused)
    else:
        metrics.update(
            correct_refusal=refused, unsupported_answer=int(verdict == "incorrect")
        )
    return metrics


def summarize(cases: list[dict], outputs: dict[str, dict]) -> dict:
    """Validate full coverage and preserve input order for failed case IDs."""
    if not isinstance(cases, list) or not cases or not isinstance(outputs, dict):
        raise ValueError("Expected a nonempty case list and outputs keyed by case ID")
    ids = [case.get("id") for case in cases if isinstance(case, dict)]
    if len(ids) != len(cases) or not all(map(_nonblank, ids)):
        raise ValueError("Expected nonempty case IDs")
    if len(set(ids)) != len(ids) or set(ids) != outputs.keys():
        raise ValueError("Duplicate, missing or unexpected case IDs")

    counts, sizes = Counter(), Counter()
    failed = []
    for case in cases:
        case_id = case["id"]
        row = score(case, outputs[case_id])
        counts.update(row)
        sizes.update(row.keys())
        if not row["task_success"]:
            failed.append(case_id)
    return {
        "runs": len(cases),
        "feedback": sum(sizes.values()),
        "metrics": {
            key: {"n": n, "count": counts[key], "mean": round(counts[key] / n, 6)}
            for key, n in sorted(sizes.items())
        },
        "failed_ids": failed,
    }
