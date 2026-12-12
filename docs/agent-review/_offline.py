"""Run each review probe in a fresh process, with no live project data or models."""

import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def offline_workspace():
    """Copy Python sources only. The probe process exits after this context."""
    repo = Path(__file__).resolve().parents[2]
    with TemporaryDirectory(prefix="agent-review-") as directory:
        root = Path(directory)
        backend = root / "backend"
        backend.mkdir()
        for source in (repo / "backend").glob("*.py"):
            shutil.copyfile(source, backend / source.name)
        sys.path.insert(0, str(backend))
        os.environ.update(
            PYTHON_DOTENV_DISABLED="1",
            HF_HUB_OFFLINE="1",
            EMBEDDING_LOCAL_FILES_ONLY="true",
            MEMORY_ENABLED="false",
            LANGSMITH_TRACING="false",
            LANGCHAIN_TRACING_V2="false",
            CHAT_API_KEY="",
            RERANK_API_KEY="",
            DASHSCOPE_MCP_API_KEY="",
            AGENT_SKILLS_DIR=str(root / "skills"),
            BACKEND_TMP_DIR=str(root / "workspaces"),
            WORKFLOW_CHECKPOINT_PATH=str(root / "checkpoints.sqlite"),
            BM25_STATE_PATH=str(root / "bm25.json"),
            ARTIFACT_SIGNING_KEY="offline-fixture-only",
            PLAN_EXECUTE_ENABLED="true",
            WORKFLOW_MAX_RETRIES="1",
            AGENT_TOOL_CALL_LIMIT="250",
        )
        yield root
