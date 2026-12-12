"""By default replay saved answers. Paid generation requires --live or --upload."""

import argparse
import json
import os
from contextlib import nullcontext
from pathlib import Path

if __package__:
    from . import answer_dataset as data
    from . import (
        answer_experiment,
        answer_models,
        answer_recovery,
        answer_report,
        ls_client,
        ls_dataset,
    )
else:
    import answer_dataset as data
    import answer_experiment
    import answer_models
    import answer_recovery
    import answer_report
    import ls_client
    import ls_dataset

ENV = Path(__file__).resolve().parents[1] / ".env"


def evaluate(*, live=False, upload=False, resume_baseline=None, milvus=False):
    if resume_baseline and (not upload or milvus):
        raise ValueError("Resuming requires --upload")
    if upload and not live:
        raise ValueError("Refusing to upload saved answers as fresh runs")
    name, cases, rows, passages = data.fixture()
    if live:
        if __package__:
            from .delivery_runtime import isolated_backend
        else:
            from delivery_runtime import isolated_backend
        model = answer_models.create_model(ENV)
        if milvus:
            if __package__:
                from .answer_live import live_index
            else:
                from answer_live import live_index
            backend = live_index()
        else:
            backend = isolated_backend(False)
        saved = None
    else:
        model, backend = None, nullcontext()
        saved = answer_report.verify(
            data.LIVE_SNAPSHOT if milvus else data.SNAPSHOT, milvus=milvus
        )
    client = ls_client.make_client(upload, ENV if upload else None)
    try:
        with backend:
            examples = (
                ls_dataset.remote_examples(
                    client,
                    name,
                    rows,
                    description="32 道技术文档问答。24 道有标准答案，8 道应拒答。仅公开材料。",
                )
                if upload
                else ls_dataset.offline_examples(name, rows)
            )
            runs = {
                method: answer_recovery.restore(
                    client, resume_baseline, examples, method
                )
                if resume_baseline and method == "baseline"
                else answer_experiment.run(
                    client,
                    examples,
                    method,
                    passages,
                    model=model,
                    archive=saved["runs"][method] if saved else None,
                    upload=upload,
                )
                for method in (("lexical",) if milvus else data.METHODS)
            }
        result = answer_report.report(
            name, cases, passages, runs, upload, milvus=milvus
        )
        if saved and result != {**saved, "remote_verified": False}:
            raise ValueError("Cannot reproduce the saved answer scores")
        return result
    finally:
        client.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--live", action="store_true", help="Paid generation and judging"
    )
    group.add_argument(
        "--upload", action="store_true", help="Paid run with LangSmith verification"
    )
    parser.add_argument(
        "--milvus", action="store_true", help="Evaluate the full /kb pipeline"
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--resume-baseline",
        help="Reuse a completed baseline experiment ID with --upload",
    )
    args = parser.parse_args()
    live = args.live or args.upload
    if live != bool(args.output) or (args.output and args.output.exists()):
        parser.error("Use a new --output file for a paid run only")
    os.environ.update(
        LANGSMITH_TRACING="false",
        LANGCHAIN_TRACING_V2="false",
        PYTHON_DOTENV_DISABLED="1",
    )
    result = evaluate(
        live=live,
        upload=args.upload,
        resume_baseline=args.resume_baseline,
        milvus=args.milvus,
    )
    if live:
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
            out.write("\n")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
