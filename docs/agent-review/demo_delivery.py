"""Reproduce a failed delivery and a successful resume over loopback HTTP.

The planner, executor and reflection use scripted responses. Uvicorn serves
only the chat and run routers on a temporary port. No model keys are needed.
"""

import asyncio
import json
import socket
from unittest.mock import AsyncMock

import httpx
import uvicorn
from _offline import offline_workspace
from fastapi import FastAPI


async def demo():
    import agent
    import checkpoint_service
    import plan_execute as p
    import routes_chat
    import routes_runs
    from runtime_context import active_workspace_dir, current_runtime_context

    app = FastAPI()
    app.include_router(routes_chat.router)
    app.include_router(routes_runs.router)
    agent.agent = object()
    calls = []

    async def execute(_):
        step = current_runtime_context().step_id
        calls.append(step)
        if calls.count("write") == 2:
            d = active_workspace_dir() / "deliverables"
            d.mkdir(exist_ok=True)
            (d / "report.md").write_text("# Report", encoding="utf8")
        return {"response": "已生成"}

    p.generate_plan = AsyncMock(
        return_value=p.Plan(
            "report",
            [p.PlanStep("prep", "prepare"), p.PlanStep("write", "生成 report.md")],
        )
    )
    p.reflect = AsyncMock(return_value=p.Reflection("complete"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, lifespan="off", log_level="error", access_log=False)
        )
        await checkpoint_service.initialize_checkpoint_service(execute)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("The local server stopped before startup")
                    await asyncio.sleep(0.02)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=15
            ) as c:
                stream = await c.post(
                    "/chat/stream",
                    json={
                        "message": "请分步生成 report.md",
                        "user_id": "u",
                        "session_id": "s",
                    },
                )
                events = [
                    json.loads(line[6:])
                    for line in stream.text.splitlines()
                    if line.startswith("data: {")
                ]
                if any(event["type"] == "error" for event in events):
                    raise RuntimeError(events)
                last = [e for e in events if e["type"] == "workflow"][-1]
                run = "/runs/" + last["run_id"]
                state0 = (await c.get(run)).raise_for_status().json()["state"]
                skip = await c.post(run + "/resume", json={"action": "skip"})
                payload = {"action": "retry", "checkpoint_id": last["checkpoint_id"]}
                retry = await c.post(run + "/resume", json=payload)
                state = retry.raise_for_status().json()["state"]
                f = await c.get(state["artifacts"][0]["download_url"])
                duplicate = await c.post(run + "/resume", json=payload)
                result = {
                    "sse": stream.status_code,
                    "first": last["status"],
                    "error": state0["last_error"]["kind"],
                    "skip": skip.status_code,
                    "retry": retry.status_code,
                    "after": state["run_status"],
                    "download": f.text,
                    "duplicate": duplicate.status_code,
                    "calls": calls,
                }
                print(json.dumps(result, indent=2))
                return (
                    stream.status_code == retry.status_code == f.status_code == 200
                    and last["status"] == "waiting_user"
                    and result["error"] == "acceptance_failed"
                    and state["run_status"] == "completed"
                    and skip.status_code == duplicate.status_code == 409
                    and calls == ["prep", "write", "write"]
                    and f.text == "# Report"
                )
        finally:
            server.should_exit = True
            try:
                await task
            finally:
                await checkpoint_service.close_checkpoint_service()


if __name__ == "__main__":
    with offline_workspace():
        success = asyncio.run(demo())
    raise SystemExit(0 if success else 1)
