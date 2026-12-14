"""Create a temporary backend and bind a paid or scripted file writer to it."""

import os
import shutil
import sys
import tempfile
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from langchain_core.rate_limiters import BaseRateLimiter

HERE = Path(__file__).resolve().parent
_ACTIVE = ContextVar("live_trial", default=None)


@contextmanager
def isolated_backend(live):
    """Use a fresh process and a source-only temporary copy, including SQLite state."""
    with tempfile.TemporaryDirectory(prefix="agent-eval-") as path:
        root = Path(path)
        backend = root / "backend"
        backend.mkdir()
        for src in (HERE.parent / "backend").glob("*.py"):
            shutil.copyfile(src, backend / src.name)
        sys.path.insert(0, str(backend))
        os.environ.update(
            PYTHON_DOTENV_DISABLED="1",
            HF_HUB_OFFLINE="1",
            MEMORY_ENABLED="false",
            LANGSMITH_TRACING="false",
            LANGCHAIN_TRACING_V2="false",
            AGENT_SKILLS_DIR=str(root / "skills"),
            BACKEND_TMP_DIR=str(root / "workspaces"),
            BM25_STATE_PATH=str(root / "bm25.json"),
            WORKFLOW_CHECKPOINT_PATH=str(root / "checks.sqlite"),
            ARTIFACT_SIGNING_KEY="eval-only",
            RERANK_API_KEY="",
            DASHSCOPE_MCP_API_KEY="",
            WORKFLOW_MAX_RETRIES="0",
        )
        if not live:
            os.environ["CHAT_API_KEY"] = ""
        yield


@asynccontextmanager
async def backend_client():
    """Serve a single CLI run in-process with one temporary checkpoint database."""
    import agent
    import checkpoint_service as cp
    from app import app
    from settings import CHAT_MODEL

    await cp.initialize_checkpoint_service(agent.execute_workflow_step)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval"
        ) as c:
            yield c, CHAT_MODEL
    finally:
        await cp.close_checkpoint_service()


@dataclass
class LiveTrial:
    """Count successful writes against expected paths, never retain model text."""

    expected: set[str]
    max_calls: int
    writes: int = 0
    hits: set[str] = field(default_factory=set)
    calls: int = 0
    exhausted: bool = False
    lock: Lock = field(default_factory=Lock)

    def reserve(self):
        with self.lock:
            if self.calls >= self.max_calls:
                self.exhausted = True
                raise RuntimeError("evaluation model call limit")
            self.calls += 1

    def snapshot(self):
        return {
            "expected": len(self.expected),
            "attempts": self.writes,
            "hits": len(self.hits),
            "exact": self.writes == len(self.expected) == len(self.hits),
        }


class CallLimit(BaseRateLimiter):
    """The planner, agent and reflector share one budget across worker threads."""

    def acquire(self, *, blocking=True):
        _ACTIVE.get().reserve()
        return True

    async def aacquire(self, *, blocking=True):
        return self.acquire(blocking=blocking)


def observed_writer(writer):
    async def write(path, content):
        live = _ACTIVE.get()
        live.writes += 1
        result = await writer.ainvoke({"path": path, "content": content})
        name = Path(path).as_posix()
        if result.startswith("Wrote ") and name in live.expected:
            live.hits.add(name)
        return result

    return writer.model_copy(update={"coroutine": write})


def live_model(temperature, timeout, max_tokens):
    from langchain.chat_models import init_chat_model
    from run_metrics import UsageCallback
    from settings import CHAT_API_KEY, CHAT_BASE_URL, CHAT_MODEL

    return init_chat_model(
        model=CHAT_MODEL,
        model_provider="deepseek",
        temperature=temperature,
        api_key=CHAT_API_KEY,
        base_url=CHAT_BASE_URL,
        stream_usage=True,
        max_retries=0,
        timeout=timeout,
        max_tokens=max_tokens,
        rate_limiter=CallLimit(),
        callbacks=[UsageCallback(CHAT_MODEL)],
    )


def configure(case, live, timeout, max_tokens):
    import agent
    import plan_execute as planner
    from core_tools import write_file
    from tool_instrumentation import instrument_tool

    writer = instrument_tool(observed_writer(write_file) if live else write_file)
    planner.set_runtime_tools([writer])
    if live:
        if agent.agent is None:
            from chat_sessions import SessionContext, session_prompt
            from goal_mode import AgentCycleLimitMiddleware

            agent.model = live_model(0.0, timeout, max_tokens)
            planner._PLANNER = live_model(0.2, timeout, max_tokens)
            planner._REFLECTOR = agent.model
            agent.agent = agent.create_agent(
                model=agent.model,
                tools=[writer],
                context_schema=SessionContext,
                middleware=[session_prompt, AgentCycleLimitMiddleware()],
                system_prompt="只用 write_file 将要求的文件写入 deliverables/。使用相对路径，严格遵循输出格式。",
            )
        return

    names = list(case["expected"])
    planner.generate_plan = AsyncMock(
        return_value=planner.Plan(
            case["request"],
            [planner.PlanStep(str(i), f"生成 {name}") for i, name in enumerate(names)],
        )
    )
    planner.reflect = AsyncMock(return_value=planner.Reflection("continue"))

    async def invoke(*args, **kwargs):
        from runtime_context import current_runtime_context

        step_id = current_runtime_context().step_id
        for name in names if step_id is None else [names[int(step_id)]]:
            if name in case["sample"]:
                result = await writer.ainvoke(
                    {"path": "deliverables/" + name, "content": case["sample"][name]}
                )
                if not result.startswith("Wrote "):
                    raise RuntimeError("evaluation writer failed")
        return {"output": "已生成"}

    agent.agent = SimpleNamespace(ainvoke=invoke)
