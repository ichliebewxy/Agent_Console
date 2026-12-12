"""Recompute archived metrics and optionally run regressions selected by the Git diff."""

import argparse
import csv
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import date
from pathlib import Path

import bench_agent as agent
import bench_retrieval as retrieval

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def sha(path):
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def verify_delivery(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = json.loads(agent.DATA.read_text(encoding="utf-8"))
    labels = {r["id"]: agent.exact(r["expected"], r["sample"]) for r in cases}
    require(
        len(labels) == len(cases) == 30 and sum(labels.values()) == 12,
        "Delivery case mix changed",
    )
    require(
        data["mode"] == "offline-replay"
        and data["complete"]
        and data["finished_trials"] == data["total_trials"] == 120,
        "Expected 120 completed replays",
    )
    require(data["dataset_sha256"] == sha(agent.DATA), "Stale delivery data")
    for route in ("direct", "workflow"):
        errors = {}
        for policy in ("strict", "legacy"):
            key = f"{route}_{policy}"
            rows = data["trials"][key]
            stats = agent.summarize(rows)
            failures = [(r["id"], r["error_kind"]) for r in rows if "error_kind" in r]
            require(not failures, f"{key} replay errors: {failures}")
            require(stats == data["summary"][key] and not stats["trial_errors"], key)
            require(
                len(rows) == len(cases) and {r["id"] for r in rows} == set(labels), key
            )
            errors[policy] = set()
            for r in rows:
                good = labels[r["id"]]
                require(
                    r["route"] == route and r["policy"] == policy and r["repeat"] == 1,
                    key,
                )
                require(
                    r["status"] in ("completed", "waiting_user")
                    and r["claimed"] == (r["status"] == "completed"),
                    (key, r["id"]),
                )
                require(
                    r["pass"] == good
                    and r["false_completion"] == (r["claimed"] and not good),
                    (key, r["id"]),
                )
                if r["false_completion"]:
                    errors[policy].add(r["id"])
        require(
            errors["strict"] <= errors["legacy"] and len(errors["strict"]) <= 4,
            f"{route} delivery regression: {errors}",
        )
        print(
            route,
            "false accepts",
            len(errors["legacy"]),
            "->",
            len(errors["strict"]),
            "valid",
            sum(labels.values()),
        )


def verify_live(path):
    """Recalculate both routes from the archived trials without calling a provider."""
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = json.loads(agent.DATA.read_text(encoding="utf-8"))
    tasks = agent.select_cases(cases, live=True, limit=len(cases))
    targets = {case["id"]: len(case["expected"]) for case in tasks}
    routes = {"direct_strict", "workflow_strict"}
    require(
        data["mode"] == "live"
        and data["model"].strip()
        and data["dataset_sha256"] == sha(agent.DATA)
        and data["selection"] == dict(Counter(map(agent.stratum, tasks)))
        and len(tasks) == len(targets) == 24
        and data["repeat"] == 1
        and data["complete"] is True
        and data["total_trials"] == data["finished_trials"] == 48
        and set(data["trials"]) == set(data["summary"]) == routes,
        "Expected 24 distinct live tasks per strict route on the current dataset",
    )
    require(
        data["sdk_retries"] == 0
        and 0 < data["timeout_seconds"] < math.inf
        and all(
            type(data[k]) is int and data[k] > 0
            for k in ("max_model_calls", "max_output_tokens")
        ),
        "Invalid live evaluation limits",
    )
    for key in sorted(routes):
        rows = data["trials"][key]
        require(
            len(rows) == len(targets) and {r["id"] for r in rows} == targets.keys(),
            f"{key} missing or duplicate live task",
        )
        for row in rows:
            task = (key, row["id"])
            error = "error_kind" in row
            completed = row["status"] == "completed"
            require(
                row["route"] == key.removesuffix("_strict")
                and row["policy"] == "strict"
                and row["repeat"] == 1
                and row["issue"] is None
                and all(
                    isinstance(row[k], bool)
                    for k in (
                        "pass",
                        "claimed",
                        "false_completion",
                        "model_limit_reached",
                    )
                )
                and (
                    row["status"] == "error"
                    if error
                    else row["status"] in agent._STATUS
                )
                # An artifact download can fail after the endpoint claimed success.
                and (error or row["claimed"] == completed)
                and row["pass"] + row["false_completion"] == int(completed),
                (*task, "outcome"),
            )
            writes = row["writes"]
            expected = targets[row["id"]]
            attempts, hits = writes["attempts"], writes["hits"]
            require(
                writes["expected"] == expected
                and type(attempts) is type(hits) is int
                and 0 <= hits <= min(attempts, expected)
                and writes["exact"] is (hits == attempts == expected),
                (*task, "write counts"),
            )
            started = row["started_model_calls"]
            exhausted = row["model_limit_reached"]
            usage = row["usage"]
            reported = usage.get("reported_calls", 0)
            cost = usage.get("estimated_cost")
            latency = row["latency_ms"]
            require(
                all(
                    type(usage[k]) is int and usage[k] >= 0
                    for k in agent.USAGE_FIELDS
                    if k in usage
                )
                and (cost is None or 0 <= cost < math.inf)
                and (error if latency is None else 0 <= latency < math.inf)
                and type(started) is int
                and reported <= started <= data["max_model_calls"]
                and (not exhausted or started == data["max_model_calls"])
                and row["failure_reason"] == agent.failure_reason(row, exhausted),
                (*task, "usage, model calls or failure classification"),
            )
        stats = agent.summarize(rows, data["repeat"])
        require(stats == data["summary"][key], f"{key} live summary mismatch")
        print("Live", key, "exact passes", stats["exact_passes"], "/", len(rows))


def verify_retrieval(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    protocol = data["protocol"]
    require(
        not protocol["fixture"]
        and protocol["dataset_sha256"] == sha(retrieval.DATASET),
        "Fixture or stale retrieval report",
    )
    samples, documents = retrieval.dataset()
    rows = data["cases"]
    for sample, row in zip(samples, rows, strict=True):
        require(
            all(row[k] == sample[k] for k in ("id", "query", "gold", "group")),
            row["id"],
        )
        gold = set(sample["gold"])
        for mode in retrieval.MODES:
            result = row["results"][mode]
            ids = set(result["top5"])
            require(
                len(ids) == len(result["top5"]) <= 5 and ids <= documents.keys(),
                row["id"],
            )
            matches = len(ids & gold)
            require(
                result["matched"] == matches
                and result["recall_at_5"] == (matches / len(gold) if gold else None),
                row["id"],
            )
    for group in ("overall", *retrieval.GROUPS):
        subset = [r for r in rows if group == "overall" or r["group"] == group]
        for mode in retrieval.MODES:
            require(
                retrieval.summarize(subset, mode) == data["summary"][group][mode],
                (group, mode),
            )
    results = {m: v["hits_at_5"] for m, v in data["summary"]["overall"].items()}
    print("Retrieval Hit@5 counts", results)
    require(
        results["sparse_v2"] >= 36 and results["hybrid_v2"] >= 44,
        "Retrieval regression on frozen synthetic inputs",
    )


def run(*args, cwd=ROOT, env=None):
    subprocess.run([sys.executable, "-B", *args], cwd=cwd, env=env, check=True)


def changed():
    paths = set()
    for args in (
        ("diff", "--name-only", "--no-renames", "HEAD"),
        ("ls-files", "--others", "--exclude-standard"),
    ):
        output = subprocess.check_output(["git", *args, "-z"], cwd=ROOT)
        paths.update(os.fsdecode(p) for p in output.split(b"\0") if p)
    return paths


def regression(files, milvus, docker=False):
    backend = (
        milvus
        or docker
        or any(
            f.startswith(
                ("backend/", "evals/", "agent_workspace/skills/", "docs/agent-review/")
            )
            or f
            in {
                "pyproject.toml",
                "uv.lock",
                ".env.example",
                "docker-compose.yml",
                "main.py",
            }
            for f in files
        )
    )
    if any(f.startswith("frontend/") for f in files):
        subprocess.run(
            [shutil.which("npm") or "npm", "test"], cwd=ROOT / "frontend", check=True
        )
    if not backend:
        return
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHON_DOTENV_DISABLED": "1",
        "HF_HUB_OFFLINE": "1",
        "EMBEDDING_LOCAL_FILES_ONLY": "true",
        "MILVUS_INTEGRATION": "1" if milvus else "0",
        "DOCKER_INTEGRATION": "1" if docker else "0",
        "MILVUS_HOST": "127.0.0.1",
        "MILVUS_PORT": "19530",
        "MEMORY_ENABLED": "false",
        "CHAT_API_KEY": "",
        "RERANK_API_KEY": "",
        "DASHSCOPE_MCP_API_KEY": "",
        "LANGSMITH_TRACING": "false",
        "LANGCHAIN_TRACING_V2": "false",
        "OMP_NUM_THREADS": "4",
        "HF_HUB_DISABLE_PROGRESS_BARS": "1",
    }
    with tempfile.TemporaryDirectory(prefix="agent-console-check-") as directory:
        tmp = Path(directory)
        # Tests may create sessions, caches and checkpoints. Never copy a real
        # .env, session, knowledge base or data directory into this test project.
        for folder in ("backend", "agent_workspace/skills"):
            for path in (ROOT / folder).rglob("*"):
                if path.is_file() and path.suffix in {".py", ".md", ".yaml"}:
                    target = tmp / path.relative_to(ROOT)
                    target.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(path, target)
        for name in (
            "pyproject.toml",
            "README.md",
            "agent_workspace/README.md",
            ".env.example",
        ):
            shutil.copyfile(ROOT / name, tmp / name)
        run("-m", "unittest", "discover", "-s", "backend/tests", cwd=tmp, env=env)
        run("-m", "pytest", "-q", "evals", env=env)
        run(HERE / "bench_agent.py", "--output", tmp / "replay.json", env=env)
        verify_delivery(tmp / "replay.json")
        if milvus:
            run(
                HERE / "bench_retrieval.py", "--output", tmp / "retrieval.json", env=env
            )
            verify_retrieval(tmp / "retrieval.json")
            run(HERE / "bench_memory.py", "--output", tmp / "memory.json", env=env)


def verify_candidates():
    folder = ROOT / "docs/interviews"
    with (folder / "edge_candidates.csv").open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        rows = list(csv.DictReader(stream))
    slots = {(int(r["page"]), int(r["card"])) for r in rows}
    urls = {r["original_url"] for r in rows}
    require(
        len(rows) == len(slots) == len(urls) == 140, "Unexpected candidate snapshot"
    )
    for row in rows:
        require(
            1 <= int(row["page"]) <= 8 and 1 <= int(row["card"]) <= 20,
            "Card outside search snapshot",
        )
        require(
            date(2026, 11, 13)
            <= date.fromisoformat(row["display_date"])
            <= date(2026, 12, 12),
            "Display date outside the candidate window",
        )
    reviewed = json.loads((folder / "nowcoder.json").read_text(encoding="utf-8"))
    dates = {r["url"].split("?")[0]: r["date"] for r in reviewed}
    indexed = {
        r["original"]
        for r in json.loads((folder / "mianstack.json").read_text(encoding="utf-8"))
    }
    for row in rows:
        url = row["original_url"]
        require(
            row["verified_publish_date"] == dates.get(url, ""),
            "Publication date mismatch",
        )
        expected = "及".join(
            label
            for label, source in (("逐篇", dates), ("面栈", indexed))
            if url in source
        )
        require(row["coverage"] == (expected or "仅候选") and row["topic"].strip(), url)
    covered = urls.intersection(dates)
    print("Search candidates", len(rows), "also in reviewed sample", len(covered))


def main():
    os.environ["PYTHONIOENCODING"] = "utf-8"
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument(
        "--changed",
        action="store_true",
        help="Include changed tracked and new files vs HEAD",
    )
    flags.add_argument(
        "--all",
        action="store_true",
        help="Run frontend and isolated backend regressions",
    )
    parser.add_argument(
        "--milvus",
        action="store_true",
        help="Also run local Milvus tests and fresh retrieval and memory benchmarks",
    )
    parser.add_argument(
        "--docker",
        action="store_true",
        help="Also run the sandbox integration tests with the local Docker daemon",
    )
    args = parser.parse_args()
    verify_delivery(HERE / "agent_results.json")
    verify_live(HERE / "live_results.json")
    verify_retrieval(HERE / "retrieval_results.json")
    run(HERE / "bench_memory.py", "--verify", HERE / "memory_results.json")
    verify_candidates()
    run(ROOT / "docs/interviews/verify_nowcoder.py")
    regression(
        changed() if args.changed else (["backend/", "frontend/"] if args.all else []),
        args.milvus,
        args.docker,
    )
    print("Verified")


if __name__ == "__main__":
    main()
