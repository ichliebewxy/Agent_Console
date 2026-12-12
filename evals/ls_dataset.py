"""Build a LangSmith dataset only from the versioned public manual benchmark."""

import hashlib
import json
from uuid import NAMESPACE_URL, uuid5

from langsmith import schemas

if __package__:
    from . import manual_scoring
else:
    import manual_scoring


def fixture():
    cases, sources = manual_scoring.inputs()
    archive = manual_scoring.verify(manual_scoring.DATA / "results.json")
    fingerprint = hashlib.sha256(
        json.dumps(archive["sha256"], sort_keys=True).encode()
    ).hexdigest()
    name = f"Agent Console - RAG Manuals - {fingerprint[:12]}"
    rows = []
    for case in cases:
        evidence = case["evidence"]
        rows.append(
            {
                "inputs": {"case_id": case["id"], "question": case["query"]},
                "outputs": {"evidence": evidence},
                "metadata": {"group": ("negative", "single", "multi")[len(evidence)]},
            }
        )
    return name, rows, sources, archive


def write_jsonl(path, rows):
    """Export the UI's flat JSONL input and output columns, with no model traces."""
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            fields = {**row["inputs"], **row["outputs"]}
            stream.write(json.dumps(fields, ensure_ascii=False) + "\n")


def offline_examples(name, rows):
    dataset_id = uuid5(NAMESPACE_URL, name)
    return [
        schemas.Example(
            id=uuid5(dataset_id, row["inputs"]["case_id"]), dataset_id=dataset_id, **row
        )
        for row in rows
    ]


def check_examples(examples, rows):
    """Do not overwrite another dataset or evaluate stale/partial labels."""
    by_id = {ex.inputs["case_id"]: ex for ex in examples}
    if len(examples) != len(rows) or len(by_id) != len(rows):
        raise ValueError("Missing, extra or duplicate LangSmith examples")
    ordered = []
    for row in rows:
        example = by_id.get(row["inputs"]["case_id"])
        if (
            not example
            or example.inputs != row["inputs"]
            or example.outputs != row["outputs"]
        ):
            raise ValueError(
                f"Unexpected LangSmith data for {row['inputs']['case_id']}"
            )
        ordered.append(example)
    return ordered


def remote_examples(client, name, rows, *, description=None):
    from langsmith.utils import LangSmithNotFoundError

    try:
        dataset = client.read_dataset(dataset_name=name)
    except LangSmithNotFoundError:
        dataset = client.create_dataset(
            name,
            metadata={"runtime": {}, "source": "Agent Console / evals/manuals"},
            description=description
            or (
                "Agent Console 技术文档检索。5 份公开文档，16 道单证据、8 道双证据、"
                "8 道无答案题。仅评分检索证据，不调用生成模型。"
            ),
        )
        client.create_examples(dataset_id=dataset.id, examples=rows)
    examples = list(client.list_examples(dataset_id=dataset.id))
    return check_examples(examples, rows)


def target_for(mode, sources, archive=None):
    def retrieve(inputs):
        if archive is None:
            if __package__:
                from .bench_manuals import search_mode
            else:
                from bench_manuals import search_mode
            docs = search_mode(inputs["question"], mode)
            passages = []
            for doc in docs:
                name, text = doc["filename"], doc["text"]
                if name not in sources or text not in sources[name]:
                    raise ValueError("Result is outside the public corpus")
                passages.append(
                    {"filename": name, "text": text, "level": doc["chunk_level"]}
                )
        else:
            spans = archive["rankings"][inputs["case_id"]][mode]
            passages = [
                {"filename": name, "text": sources[name][start:end], "level": level}
                for name, start, end, level in spans
            ]
        return {"passages": passages, "method": mode}

    if mode not in manual_scoring.MODES:
        raise ValueError("Unknown method")
    retrieve.__name__ = f"retrieve_{mode}"
    return retrieve
