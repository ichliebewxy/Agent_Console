"""Audit stored model answers without ever using a provider key."""

import json

if __package__:
    from . import answer_dataset as data
    from . import answer_metrics, answer_models
else:
    import answer_dataset as data
    import answer_metrics
    import answer_models


def report(name, cases, passages, runs, verified, *, milvus=False):
    allowed = ({"adaptive"}, {"lexical"}) if milvus else (set(data.METHODS),)
    if set(runs) not in allowed:
        raise ValueError("Missing answer strategy")
    summary = {}
    for method, records in runs.items():
        outputs = {}
        for key, row in records.items():
            out, review = row["output"], row["review"]
            if out.get("method") != method:
                raise ValueError("Unexpected strategy")
            status = out.get("answer_status")
            if status == "unavailable":
                if review["verdict"] != "unavailable":
                    raise ValueError("Service failure cannot be a refusal")
            else:
                answer_models.Review.model_validate(review)
            if method != "baseline":
                if "ranking" in out:
                    _, sources = data.manual_scoring.inputs()
                    data.manual_scoring.validate(out["ranking"], sources, "merged", key)
                ids = out["citation_ids"]
                if status not in {"answered", "abstained", "unavailable"}:
                    raise ValueError("Missing guarded decision")
                if (status == "answered") != bool(ids) or any(
                    type(i) is not int
                    or not 1 <= i <= len(out.get("ranking", passages[key]))
                    or f"[{i}]" not in out["answer"]
                    for i in ids
                ):
                    raise ValueError("Invalid citations")
            outputs[key] = {**out, **review}
        summary[method] = answer_metrics.summarize(cases, outputs)
    return {
        "dataset": name,
        "model": "deepseek-flash",
        "judge": "deepseek-flash",
        "retrieval": "milvus" if milvus else "merged",
        "remote_verified": verified,
        "summary": summary,
        "runs": runs,
        "runs_sha256": data.digest(runs),
    }


def verify(path=data.SNAPSHOT, *, milvus=False):
    loaded = json.loads(path.read_text(encoding="utf-8"))
    name, cases, _, passages = data.fixture()
    expected = report(
        name, cases, passages, loaded["runs"], loaded["remote_verified"], milvus=milvus
    )
    if loaded != expected:
        raise ValueError("Answer snapshot differs from the verified results")
    return expected
