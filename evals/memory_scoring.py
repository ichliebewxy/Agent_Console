"""Compare observed history markers and scoped memory operations against a fixed dataset."""


def require(condition, label):
    if not condition:
        raise ValueError(f"Memory evaluation check failed: {label}")


def score(cases, observed):
    keys = {case["id"] for case in cases["history"]}
    history = observed["history"]
    scores = {}
    for mode in ("summary_only", "with_excerpts"):
        require(set(history[mode]) == keys and len(keys) == len(cases["history"]), mode)
        require(all(type(v) is bool for v in history[mode].values()), mode)
        scores[mode] = sum(history[mode].values())
    scores["history_cases"] = len(keys)
    rows = observed["steps"]
    require(
        len(rows) == len(cases["steps"])
        and set(rows) == {s["id"] for s in cases["steps"]},
        "steps",
    )
    expected, misses, unexpected, chats, passed = 0, 0, 0, 0, 0
    failures = [
        f"history/{case['id']}"
        for case in cases["history"]
        if case.get("required", True) and not history["with_excerpts"][case["id"]]
    ]
    for step in cases["steps"]:
        result = rows[step["id"]]
        if step["op"] == "chat":
            truth = set(step["expected"])
            chats += 1
            expected += len(truth)
            misses += len(truth - set(result))
            unexpected += len(set(result) - truth)
            ok = len(result) == len(truth) and set(result) == truth
            passed += int(ok)
        else:
            ok = result == step.get("status", 200)
        if not ok:
            failures.append(step["id"])
    return {
        **scores,
        "steps": len(rows),
        "chat_checks": chats,
        "exact_chats": passed,
        "expected_facts": expected,
        "missing": misses,
        "unexpected": unexpected,
        "failures": failures,
    }
