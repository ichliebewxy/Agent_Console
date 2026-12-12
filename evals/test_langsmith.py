"""Run the real LangSmith SDK in CI, without a key, model, Milvus or network."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import bench_langsmith as bench
import ls_dataset
import manual_scoring
import pytest

HERE = Path(__file__).resolve().parent


def test_offline_sdk_matches_live_report(tmp_path, monkeypatch):
    out, details = tmp_path / "report.json", tmp_path / "scores.jsonl"
    network = Mock(side_effect=AssertionError("Unexpected HTTP request"))
    monkeypatch.setattr("requests.Session.request", network)
    for key in ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "PYTHON_DOTENV_DISABLED"):
        monkeypatch.setenv(key, "true")
    monkeypatch.setattr(
        sys, "argv", ["bench", "--output", str(out), "--details-jsonl", str(details)]
    )

    bench.main()
    network.assert_not_called()
    local = json.loads(out.read_text(encoding="utf-8"))
    live = json.loads((HERE / "langsmith_results.json").read_text(encoding="utf-8"))
    assert live["source"] == "milvus"
    assert live["remote_verified"] is True
    assert local == {**live, "source": "archive", "remote_verified": False}
    assert list(local["experiments"]) == list(manual_scoring.MODES)
    for summary in local["experiments"].values():
        assert (summary["runs"], summary["feedback"]) == (32, 144)
        assert summary["metrics"]["all_at_5"]["n"] == 24
        assert summary["metrics"]["negative_has_candidates"]["n"] == 8

    rows = [json.loads(s) for s in details.read_text(encoding="utf-8").splitlines()]
    _, expected, sources, archive = ls_dataset.fixture()
    assert len(rows) == len(expected)
    for row, case in zip(rows, expected, strict=True):
        for field, value in {**case["inputs"], **case["outputs"]}.items():
            assert row[field] == value
        for mode in manual_scoring.MODES:
            spans = archive["rankings"][row["case_id"]][mode]
            assert row[mode]["evidence_ranks"] == manual_scoring.evidence_ranks(
                row["evidence"], spans, sources
            )


def test_readme_matches_measured_results():
    readme = (HERE.parent / "README.md").read_text(encoding="utf-8")
    section = readme.split("### LangSmith 检索评测", 1)[1].split("\n### ", 1)[0]
    live = json.loads((HERE / "langsmith_results.json").read_text(encoding="utf-8"))
    for label, method in zip(
        ("纯向量", "混合检索", "混合检索加父块"), manual_scoring.MODES, strict=True
    ):
        summary = live["experiments"][method]
        metrics = summary["metrics"]
        row = [label]
        for key in ("hit_at_5", "all_at_5"):
            n = metrics[key]["n"]
            row.append(f"{round(n * metrics[key]['mean'])}/{n}")
        row.extend(
            [
                f"{metrics['evidence_recall_at_5']['mean']:.2%}",
                f"{metrics['context_chars']['mean']:.1f}",
                "、".join(summary["missing_evidence"]) or "无",
            ]
        )
        assert "| " + " | ".join(row) + " |" in section


def test_jsonl_preserves_arrays_and_excludes_metadata(tmp_path):
    dest = tmp_path / "dataset.jsonl"
    _, rows, _, _ = ls_dataset.fixture()
    ls_dataset.write_jsonl(dest, rows)
    lines = dest.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [
        {**row["inputs"], **row["outputs"]} for row in rows
    ]
    with pytest.raises(FileExistsError):
        ls_dataset.write_jsonl(dest, rows)


def test_upload_requires_fresh_retrieval_and_credentials(monkeypatch):
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    with pytest.raises(ValueError, match="fresh"):
        bench.evaluate(upload=True)
    with pytest.raises(ValueError, match="LANGSMITH_API_KEY"):
        bench.evaluate(live=True, upload=True)


def test_client_uses_only_explicit_settings_without_exporting_them(
    monkeypatch, tmp_path
):
    config = tmp_path / ".env"
    config.write_text(
        "LANGSMITH_API_KEY=example\nLANGSMITH_WORKSPACE_ID=file-value\n"
        "LANGSMITH_ENDPOINT=https://example.invalid\nUNRELATED_SETTING=ignored\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_ENDPOINT", raising=False)
    monkeypatch.delenv("UNRELATED_SETTING", raising=False)
    monkeypatch.setenv("LANGSMITH_WORKSPACE_ID", "env-value")
    constructor = Mock()
    monkeypatch.setattr(bench.ls_client, "Client", constructor)
    bench.ls_client.make_client(True, config)
    kwargs = constructor.call_args.kwargs
    assert kwargs["api_key"] == "example"
    assert kwargs["workspace_id"] == "env-value"
    assert kwargs["api_url"] == "https://example.invalid"
    assert "LANGSMITH_API_KEY" not in os.environ
    assert "UNRELATED_SETTING" not in os.environ


def test_public_document_filter(monkeypatch):
    _, rows, sources, _ = ls_dataset.fixture()
    docs = [{"filename": "runtime.txt", "text": "unrelated", "chunk_level": 3}]
    monkeypatch.setattr(bench.bench_manuals, "search_mode", lambda *_: docs)
    retrieve = ls_dataset.target_for("dense", sources)
    with pytest.raises(ValueError, match="public corpus"):
        retrieve(rows[0]["inputs"])
    docs[0].update(text=sources["runtime.txt"][:20], url="private", user_id="private")
    result = retrieve(rows[0]["inputs"])
    assert set(result["passages"][0]) == {"filename", "text", "level"}


@pytest.mark.parametrize(
    "args",
    [
        ["--output", "same", "--details-jsonl", "same"],
        ["--upload", "--live"],
        ["--dataset-jsonl", "test", "--upload"],
    ],
)
def test_conflicting_cli_arguments_fail_before_work(args, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["bench", *args])
    with pytest.raises(SystemExit) as exc:
        bench.main()
    assert exc.value.code == 2
