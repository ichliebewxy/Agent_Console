"""Keep evaluation references separate from the model-facing Top 5."""

import hashlib
import json

if __package__:
    from . import ls_dataset, manual_scoring
else:
    import ls_dataset
    import manual_scoring

METHODS = ("baseline", "guarded")
DATA = manual_scoring.DATA
SNAPSHOT = DATA.parent / "answer_results.json"
PILOT = DATA.parent / "answer_pilot_results.json"
LIVE_SNAPSHOT = DATA.parent / "answer_live_results.json"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def fixture():
    _, examples, sources, archive = ls_dataset.fixture()
    cases, _ = manual_scoring.inputs()
    keys = json.loads((DATA / "answer_keys.json").read_text(encoding="utf-8"))
    retrieve = ls_dataset.target_for("merged", sources, archive)
    passages = {}
    for row, key in zip(examples, keys, strict=True):
        inputs, reference = row["inputs"], row["outputs"]
        gold, required = reference["evidence"], key["required"]
        if (
            key["id"] != inputs["case_id"]
            or not isinstance(required, list)
            or len(required) != len(gold)
            or not all(isinstance(f, str) and f.strip() for f in required)
            or (gold and not (isinstance(key["answer"], str) and key["answer"].strip()))
            or (not gold and key["answer"] is not None)
        ):
            raise ValueError("Invalid answer rubric")
        reference.update(answer=key["answer"], required=required)
        passages[key["id"]] = retrieve(inputs)["passages"]
    fingerprint = digest([examples, passages])
    return (
        f"Agent Console - Final Answers - {fingerprint[:12]}",
        cases,
        examples,
        passages,
    )
