"""Exercise the ASGI routes without starting the model or external services."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from _offline import offline_workspace


async def check_fork():
    import agent
    import checkpoint_service as checkpoints
    import plan_execute as planner
    import runtime_context as runtime
    from app import app

    agent.agent = object()  # The graph uses the fixture executor below.
    planner.generate_plan = AsyncMock(
        return_value=planner.Plan("write", [planner.PlanStep("s1", "write test.txt")])
    )
    planner.reflect = AsyncMock(return_value=planner.Reflection("complete"))
    output = Path("deliverables") / "test.txt"
    versions = iter(["new-1", "new-2"])

    async def execute(_instruction):
        value = next(versions)
        (runtime.active_workspace_dir() / output).write_text(value, encoding="utf-8")
        return {"response": value}

    def visible():
        return runtime.session_files_dir("u", "s") / output

    visible().parent.mkdir(exist_ok=True)
    visible().write_text("baseline", encoding="utf-8")
    await checkpoints.initialize_checkpoint_service(execute)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            stream = await client.post(
                "/chat/stream",
                json={
                    "user_id": "u",
                    "session_id": "s",
                    "message": "生成 test.txt",
                    "acceptance_checks": [{"kind": "file_exists", "path": output.name}],
                },
            )
            stream.raise_for_status()
            events = [
                json.loads(line[6:])
                for line in stream.text.splitlines()
                if line.startswith("data: {")
            ]
            if any(e["type"] == "error" for e in events):
                raise RuntimeError(events)
            last = [e for e in events if e["type"] == "workflow"][-1]
            if last["status"] != "completed" or visible().read_text() != "new-1":
                raise RuntimeError("Initial write failed")
            run = "/runs/" + last["run_id"]
            initial = (await client.get(run)).raise_for_status().json()["state"]
            first_url = initial["artifacts"][0]["download_url"]
            history = (await client.get(run + "/checkpoints")).raise_for_status().json()
            checkpoint = next(
                row
                for row in history["checkpoints"]
                if row["next"] == ["begin_step_transaction"]
            )
            response = await client.post(
                run + "/fork",
                json={
                    "checkpoint_id": checkpoint["checkpoint_id"],
                    "continue_run": True,
                },
            )
            fork = response.raise_for_status().json()["state"]
            link = fork["artifacts"][0]["download_url"]
            downloaded = (await client.get(link)).raise_for_status().text
            original = (await client.get(first_url)).raise_for_status().text
            current = visible().read_text(encoding="utf-8")
            reply = fork["steps"][0]["result"]
            passed = fork["steps"][0]["check_results"][0]["passed"]
            status = fork["run_status"]
            print(
                json.dumps(
                    {
                        "status": status,
                        "check_passed": passed,
                        "reply": reply,
                        "session_file": current,
                        "run_artifact": downloaded,
                        "original_artifact": original,
                    }
                )
            )
            return (
                status == "completed"
                and passed
                and original == "new-1"
                and reply == current == downloaded == "new-2"
            )
    finally:
        await checkpoints.close_checkpoint_service()


if __name__ == "__main__":
    with offline_workspace():
        success = asyncio.run(check_fork())
    raise SystemExit(0 if success else 1)
