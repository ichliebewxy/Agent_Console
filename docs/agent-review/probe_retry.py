"""Retry one logical action after a timeout, with and without an extra read."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from _offline import offline_workspace


async def check_retries():
    import agent
    import checkpoint_service as checkpoints
    import plan_execute as planner
    import workflow_graph
    from langchain_core.tools import tool
    from tool_instrumentation import instrument_tool
    from workflow_state import initial_workflow_state

    planner.reflect = AsyncMock(return_value=planner.Reflection("complete"))
    workflow_graph._sleep_retry = AsyncMock()

    @tool("submit_sample")
    def submit_sample(value: str) -> str:
        """Simulate a non-idempotent write without touching any external system."""
        writes.append(value)
        return "submitted"

    @tool("read_file")
    def read_file(value: str) -> str:
        """Return a fixed fixture."""
        return value

    submit = instrument_tool(submit_sample)
    read = instrument_tool(read_file)

    async def invoke(_messages, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 2 and extra_read:
            await read.ainvoke({"value": "fixed context"})
        await submit.ainvoke({"value": "same-id"})
        if attempts == 1:
            raise TimeoutError("timeout after tool response")
        return {"output": "done"}

    agent.agent = SimpleNamespace(ainvoke=invoke)
    passed = True
    await checkpoints.initialize_checkpoint_service(agent.execute_workflow_step)
    try:
        for extra_read in (False, True):
            attempts = 0
            writes = []
            run = "extra-read" if extra_read else "same-order"
            planner.generate_plan = AsyncMock(
                return_value=planner.Plan("test", [planner.PlanStep("s1", "submit")])
            )
            initial = initial_workflow_state(run, "user", run, "submit once")
            result = await checkpoints.get_workflow().ainvoke(
                initial, checkpoints.workflow_config(run), durability="sync"
            )
            status = result["run_status"]
            events = result["results"]["s1"]["tool_events"]
            replayed = any(
                e.get("replayed") for e in events if e["tool_name"] == "submit_sample"
            )
            print(
                json.dumps(
                    {
                        "case": run,
                        "status": status,
                        "attempts": attempts,
                        "writes": len(writes),
                        "replayed": replayed,
                    }
                )
            )
            passed &= status == "completed" and attempts == 2 and writes == ["same-id"]
    finally:
        await checkpoints.close_checkpoint_service()
    return passed


if __name__ == "__main__":
    with offline_workspace():
        success = asyncio.run(check_retries())
    raise SystemExit(0 if success else 1)
