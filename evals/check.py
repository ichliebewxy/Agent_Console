"""Recompute archived metrics and optionally run regressions selected by the Git diff."""

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

if __package__:
    from . import manual_scoring, verify_snapshots
else:
    import manual_scoring
    import verify_snapshots

require = verify_snapshots.require
sha = verify_snapshots.sha
verify_delivery = verify_snapshots.verify_delivery
verify_live = verify_snapshots.verify_live
verify_retrieval = verify_snapshots.verify_retrieval
agent = verify_snapshots.agent
retrieval = verify_snapshots.retrieval

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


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
    """Use only source files and temporary state for backend regression runs."""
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
            run(HERE / "bench_manuals.py", "--output", tmp / "manuals.json", env=env)
            manual_scoring.check_run(manual_scoring.verify(tmp / "manuals.json"))
            run(HERE / "bench_memory.py", "--output", tmp / "memory.json", env=env)


def verify_candidates():
    """Cross-check saved candidate URLs, publish dates and deduplicated sources."""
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
    run(HERE / "export_retrieval.py", "--check")
    run(HERE / "manual_report.py", "--check")
    manuals = manual_scoring.verify(manual_scoring.DATA / "results.json")
    print(
        "Document retrieval full coverage",
        {k: v["all_at_5"] for k, v in manuals["summary"].items()},
    )
    run(HERE / "bench_memory.py", "--verify", HERE / "memory_results.json")
    run(HERE / "answer_review.py")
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
