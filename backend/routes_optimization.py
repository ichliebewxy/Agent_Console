"""A single opt-in GEPA job for the local, single-process console."""

from dataclasses import asdict, dataclass, field
from importlib.util import find_spec
from threading import Lock, Thread
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from grade_rules import active_rule, optimize_grader, save_rule
from pydantic import BaseModel, ConfigDict, Field
from rag_state import DEFAULT_GRADE_RULE
from settings import CHAT_API_KEY, GEPA_REFLECTION_MODEL, GRADE_MODEL

router = APIRouter(prefix="/prompt-optimization")


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartRun(Action):
    rounds: int = Field(strict=True, ge=1, le=10)


@dataclass
class Job:
    rounds: int
    id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "running"
    calls: int = 0
    error: str = ""
    result: dict | None = None

    @property
    def max_calls(self) -> int:
        # Seed validation + two holdouts. Per round: parent, child, reflection, validation.
        return 8 + 2 * 8 + self.rounds * (2 * 4 + 1 + 8)

    def before_call(self) -> None:
        with _lock:
            if self.status != "running" or self.calls >= self.max_calls:
                raise RuntimeError("Optimization stopped")
            self.calls += 1


_lock = Lock()
_job: Job | None = None


def _unavailable_reason() -> str:
    if find_spec("gepa") is None:
        return "请使用 Python 3.12–3.14 运行 uv sync --frozen 并重启服务。"
    if not CHAT_API_KEY or not GRADE_MODEL or not GEPA_REFLECTION_MODEL:
        return "请检查 CHAT_API_KEY、GRADE_MODEL 和 GEPA_REFLECTION_MODEL 并重启服务。"
    return ""


def _snapshot() -> dict:
    reason = _unavailable_reason()
    rule = active_rule()
    return {
        "available": not reason,
        "unavailable_reason": reason,
        "grade_model": GRADE_MODEL,
        "reflection_model": GEPA_REFLECTION_MODEL,
        "active_prompt": rule,
        "is_default": rule == DEFAULT_GRADE_RULE,
        "job": {**asdict(_job), "max_calls": _job.max_calls} if _job else None,
    }


def _optimize(seed, rounds, before_call):
    from chat_models import build_chat_model
    from langsmith import tracing_context

    with tracing_context(enabled=False):
        grader = build_chat_model(GRADE_MODEL, timeout=90, max_retries=0)
        reflector = build_chat_model(GEPA_REFLECTION_MODEL, timeout=90, max_retries=0)

        def invoke(model, prompt):
            before_call()
            return model.invoke([{"role": "user", "content": prompt}])

        return optimize_grader(
            seed,
            rounds,
            grade=lambda prompt: invoke(grader, prompt),
            reflect=lambda prompt: invoke(reflector, prompt).text,
        )


def _run(job: Job, seed: str) -> None:
    try:
        result = _optimize(seed, job.rounds, job.before_call)
    except Exception as exc:  # noqa: BLE001 - terminate the background job on any provider failure
        # Provider messages can contain credentials, request data and endpoints.
        with _lock:
            if job.status == "cancelling":
                job.status = "cancelled"
            else:
                job.status = "failed"
                job.error = f"请检查模型配置和评测数据（{type(exc).__name__}）。"
        return
    with _lock:
        if job.status == "cancelling":
            job.status = "cancelled"
        else:
            job.result = result
            job.status = "completed"


def _require_idle() -> None:
    if _job and _job.status in {"running", "cancelling"}:
        raise HTTPException(409, "优化任务尚未结束。")


def _current(run_id: str) -> Job:
    if not _job or run_id != _job.id:
        raise HTTPException(409, "任务已变更，请刷新。")
    return _job


@router.get("")
def status():
    with _lock:
        return _snapshot()


@router.post("/runs", status_code=202)
def start(request: StartRun):
    global _job
    with _lock:
        _require_idle()
        if reason := _unavailable_reason():
            raise HTTPException(503, reason)
        job = Job(request.rounds)
        Thread(target=_run, args=(job, active_rule()), daemon=True).start()
        _job = job
        return _snapshot()


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: str, request: Action):
    with _lock:
        job = _current(run_id)
        if job.status == "running":
            job.status = "cancelling"
        return _snapshot()


def _publish(rule: str) -> dict:
    try:
        save_rule(rule)
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "无法保存判分提示词。") from exc
    return _snapshot()


@router.post("/runs/{run_id}/apply")
def apply_best(run_id: str, request: Action):
    with _lock:
        job = _current(run_id)
        result = job.result
        if job.status != "completed" or not result:
            raise HTTPException(409, "该任务没有可用结果。")
        seed = result["candidates"][0]
        best = result["candidates"][result["best_index"]]
        if (
            best["validation_score"] <= seed["validation_score"]
            or result["best_test_score"] < result["baseline_test_score"]
            or best["prompt"] == seed["prompt"]
        ):
            raise HTTPException(409, "验证集未提升或留出集准确率下降。")
        if active_rule() != seed["prompt"]:
            raise HTTPException(409, "起始提示词已变更，请刷新。")
        return _publish(best["prompt"])


@router.post("/reset")
def reset(request: Action):
    with _lock:
        _require_idle()
        return _publish(DEFAULT_GRADE_RULE)
