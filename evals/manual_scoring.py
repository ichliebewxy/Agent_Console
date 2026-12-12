"""Rescore retrieval from source spans. No model, database or network is required."""

import hashlib
import json
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parent / "manuals"
MODES = ("dense", "hybrid", "merged")


def inputs():
    cases = json.loads((DATA / "cases.json").read_text(encoding="utf-8"))
    sources = {
        p.name: p.read_text(encoding="utf-8") for p in sorted(DATA.glob("*.txt"))
    }
    if len(sources) != 5 or len({x["id"] for x in cases}) != len(cases):
        raise ValueError("Expected five manuals and unique question IDs")
    if Counter(len(x["evidence"]) for x in cases) != {0: 8, 1: 16, 2: 8}:
        raise ValueError("Unexpected number of annotations")
    for case in cases:
        gold = case["evidence"]
        if (
            len({tuple(pair) for pair in gold}) != len(gold)
            or not case["query"].strip()
        ):
            raise ValueError(case["id"])
        for file, text in gold:
            if not text or sources.get(file, "").count(text) != 1:
                raise ValueError(f"Missing or ambiguous evidence for {case['id']}")
    return cases, sources


def digests(sources):
    texts = {**sources, "cases.json": (DATA / "cases.json").read_text(encoding="utf-8")}
    return {
        key: hashlib.sha256(text.encode()).hexdigest() for key, text in texts.items()
    }


def evidence_ranks(gold, spans, sources):
    """Give each labeled phrase at most one hit, including overlapping windows."""
    results = []
    for file, phrase in gold:
        rank = next(
            (
                i
                for i, (name, start, end, _) in enumerate(spans, 1)
                if file == name and phrase in sources[name][start:end]
            ),
            None,
        )
        results.append(rank)
    return results


def validate(spans, sources, mode, key):
    if not isinstance(spans, list) or len(spans) > 5:
        raise ValueError(f"Invalid Top5 for {key}")
    for name, start, end, level in spans:
        if not (
            name in sources
            and all(type(n) is int for n in (start, end, level))
            and 0 <= start < end <= len(sources[name])
            and level in ((1, 2, 3) if mode == "merged" else (3,))
            and end - start <= {1: 1200, 2: 600, 3: 300}[level]
        ):
            raise ValueError(f"Invalid source span for {key}")


def score(cases, sources, rows):
    if set(rows) != {c["id"] for c in cases} or any(
        set(r) != set(MODES) for r in rows.values()
    ):
        raise ValueError("Missing or extra questions or retrieval modes")
    results = {}
    for mode in MODES:
        hits = complete = multi = parents = negatives = chars = 0
        for item in cases:
            spans = rows[item["id"]][mode]
            validate(spans, sources, mode, item["id"])
            chars += sum(end - start for _, start, end, _level in spans)
            parents += any(level < 3 for *_, level in spans)
            ranks = evidence_ranks(item["evidence"], spans, sources)
            if ranks:
                hits += any(ranks)
                complete += all(ranks)
                multi += len(ranks) > 1 and all(ranks)
            else:
                negatives += bool(spans)
        results[mode] = {
            "hits_at_5": hits,
            "all_at_5": complete,
            "multi_all_at_5": multi,
            "negatives_with_candidates": negatives,
            "queries_with_parents": parents,
            "mean_chars": round(chars / len(cases), 1),
        }
    return results


def verify(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    cases, sources = inputs()
    if report["sha256"] != digests(sources):
        raise ValueError("Manuals or labels differ from the recorded run")
    counts = report["leaves"]
    if set(counts) != set(sources) or not all(
        type(v) is int and v > 0 for v in counts.values()
    ):
        raise ValueError("Missing or invalid upload counts")
    if report["summary"] != score(cases, sources, report["rankings"]):
        raise ValueError("Cannot reproduce the document retrieval summary")
    return report


def check_run(report):
    """Compare an opt-in local rerun with the committed evidence coverage."""
    baseline = verify(DATA / "results.json")
    if report["leaves"] != baseline["leaves"]:
        raise ValueError("Unexpected chunk counts. Review the document splitter.")
    for mode in MODES:
        for key in ("hits_at_5", "all_at_5", "multi_all_at_5"):
            if report["summary"][mode][key] < baseline["summary"][mode][key]:
                raise ValueError(f"Manual retrieval regression: {mode} {key}")
        for question, row in report["rankings"].items():
            positions = [tuple(span[:3]) for span in row[mode]]
            if len(set(positions)) != len(positions):
                raise ValueError(f"Repeated source span: {question} {mode}")
