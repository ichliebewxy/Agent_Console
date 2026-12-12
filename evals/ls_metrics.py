"""Deterministic per-example metrics for LangSmith retrieval experiments."""


def _nonblank(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _items(payload: dict, field: str) -> list:
    if field not in payload or not isinstance(payload[field], list):
        raise ValueError(f"Expected {field} as a list")
    return payload[field]


def _evidence(reference_outputs: dict) -> list[tuple[str, str]]:
    gold = []
    for pair in _items(reference_outputs, "evidence"):
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(map(_nonblank, pair))
        ):
            raise ValueError("Each evidence item must be [filename, phrase]")
        gold.append((pair[0], pair[1]))
    if len(set(gold)) != len(gold):
        raise ValueError("Duplicate evidence would distort recall")
    return gold


def _top5(outputs: dict) -> list[tuple[str, str]]:
    top = []
    for item in _items(outputs, "passages")[:5]:
        if not isinstance(item, dict) or not all(
            _nonblank(item.get(field)) for field in ("filename", "text")
        ):
            raise ValueError("Each passage needs a nonempty filename and text")
        top.append((item["filename"], item["text"]))
    return top


def score(
    inputs: dict, outputs: dict, reference_outputs: dict
) -> dict[str, int | float]:
    """Return only applicable metrics, keeping the two query populations separate.

    On the single-page manuals a duplicate is identical text in the same file.
    Context length includes duplicate text because it still consumes the budget.
    A candidate on an unanswerable query says nothing about a later refusal.
    """
    if not all(isinstance(x, dict) for x in (inputs, outputs, reference_outputs)):
        raise ValueError("Expected inputs, outputs and reference_outputs as objects")
    if not all(_nonblank(inputs.get(field)) for field in ("case_id", "question")):
        raise ValueError("Expected nonempty case_id and question")

    gold = _evidence(reference_outputs)
    top = _top5(outputs)
    metrics: dict[str, int | float] = {
        "context_chars": sum(len(text) for _, text in top),
        "distinct_top5": int(len(set(top)) == len(top)),
    }
    if not gold:
        metrics["negative_has_candidates"] = int(bool(top))
        return metrics

    matched = sum(
        any(filename == source and phrase in text for filename, text in top)
        for source, phrase in gold
    )
    metrics.update(
        hit_at_5=int(matched > 0),
        all_at_5=int(matched == len(gold)),
        evidence_recall_at_5=matched / len(gold),
    )
    return metrics
