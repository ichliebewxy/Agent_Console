"""Keep SDK settings separate from the Agent runtime and its model credentials."""

import os
from unittest.mock import patch

from langsmith import Client, schemas

if __package__:
    from . import ls_dataset, ls_results
else:
    import ls_dataset
    import ls_results


def make_client(upload, env_file=None):
    options = {"omit_traced_runtime_info": True, "tracing_sampling_rate": 1.0}
    if not upload:
        return Client(
            api_url="http://127.0.0.1:1",
            info=schemas.LangSmithInfo(),
            auto_batch_tracing=False,
            **options,
        )
    configured = {}
    if env_file is not None:
        from dotenv import dotenv_values

        configured = dotenv_values(env_file, interpolate=False)

    def setting(name):
        return (os.environ.get(name) or configured.get(name) or "").strip() or None

    key = setting("LANGSMITH_API_KEY")
    if not key:
        raise ValueError("Set LANGSMITH_API_KEY to upload runs to your workspace")
    return Client(
        api_key=key,
        api_url=setting("LANGSMITH_ENDPOINT"),
        workspace_id=setting("LANGSMITH_WORKSPACE_ID"),
        **options,
    )


def run_method(client, examples, mode, sources, archive, upload):
    # The SDK can otherwise attach Git author metadata to the experiment.
    with patch("langsmith.env.get_git_info", return_value={}):
        results = client.evaluate(
            ls_dataset.target_for(mode, sources, archive),
            data=examples,
            evaluators=[ls_results.evaluator],
            experiment_prefix=f"agent-console-rag-{mode}",
            description="Agent Console · BGE-M3 / Milvus · Top 5 技术文档证据覆盖",
            metadata={
                "method": mode,
                "top_k": 5,
                "source": "archive" if archive else "milvus",
            },
            max_concurrency=0,
            blocking=True,
            upload_results=upload,
        )
        checked = ls_results.collect(results, examples, mode)
    if upload:
        ls_results.confirm_upload(client, results.experiment_id, checked)
        print(f"Verified {results.experiment_name} · {results.url}", flush=True)
    return checked
