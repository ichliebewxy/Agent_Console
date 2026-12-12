"""Compare three retrieval strategies with LangSmith. Network upload is opt-in."""

import argparse
import json
import os
from contextlib import nullcontext
from pathlib import Path

if __package__:
    from . import bench_manuals, ls_client, ls_dataset, ls_results, manual_scoring
else:
    import bench_manuals
    import ls_client
    import ls_dataset
    import ls_results
    import manual_scoring


def evaluate(*, live=False, upload=False, details=None, env_file=None):
    if upload and not live:
        raise ValueError("Only fresh Milvus runs can be uploaded")
    name, rows, sources, archive = ls_dataset.fixture()
    client = ls_client.make_client(upload, env_file)
    try:
        index = bench_manuals.manual_index(sources) if live else nullcontext(None)
        with index as counts:
            if live and counts != archive["leaves"]:
                raise ValueError(
                    "Upload count changed. Review the corpus before evaluation."
                )
            examples = (
                ls_dataset.remote_examples(client, name, rows)
                if upload
                else ls_dataset.offline_examples(name, rows)
            )
            checked = {}
            for mode in manual_scoring.MODES:
                checked[mode] = ls_client.run_method(
                    client, examples, mode, sources, None if live else archive, upload
                )
        if details:
            comparisons = ls_results.comparisons(examples, checked, sources)
            ls_dataset.write_jsonl(details, comparisons)
        return {
            "dataset": name,
            "source": "milvus" if live else "archive",
            "remote_verified": upload,
            "experiments": {m: ls_results.summarize(v) for m, v in checked.items()},
        }
    finally:
        client.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--dataset-jsonl", type=Path, help="Export public examples for the LangSmith UI"
    )
    group.add_argument(
        "--live", action="store_true", help="Query local Milvus, without uploading"
    )
    group.add_argument(
        "--upload", action="store_true", help="Query Milvus, upload and read back runs"
    )
    parser.add_argument(
        "--output", type=Path, help="Write aggregate metrics only to a new file"
    )
    parser.add_argument(
        "--details-jsonl",
        type=Path,
        help="Write per-question scores and evidence ranks",
    )
    args = parser.parse_args()
    if args.dataset_jsonl:
        if args.output or args.details_jsonl or args.dataset_jsonl.exists():
            parser.error("Choose a new dataset path and omit report options")
        name, rows, _, _ = ls_dataset.fixture()
        ls_dataset.write_jsonl(args.dataset_jsonl, rows)
        print(name, len(rows))
        return
    paths = [p.resolve() for p in (args.output, args.details_jsonl) if p]
    if len(paths) != len(set(paths)) or any(p.exists() for p in paths):
        parser.error("Choose distinct new report paths")
    os.environ.update(
        LANGSMITH_TRACING="false",
        LANGCHAIN_TRACING_V2="false",
        PYTHON_DOTENV_DISABLED="1",
    )
    result = evaluate(
        live=args.live or args.upload,
        upload=args.upload,
        details=args.details_jsonl,
        env_file=Path(__file__).resolve().parents[1] / ".env" if args.upload else None,
    )
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload + "\n")
    print(payload)


if __name__ == "__main__":
    main()
