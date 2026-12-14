"""Check scoped mem0 retrieval and history compaction offline via FastAPI routes."""

import argparse
import asyncio
import hashlib
import json
import os
import socket
from contextlib import nullcontext
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

import httpx

if __package__:
    from .delivery_runtime import isolated_backend
    from .memory_scoring import require, score
else:
    from delivery_runtime import isolated_backend
    from memory_scoring import require, score

DATA = Path(__file__).with_name("memory_cases.json")
SUMMARY = "Earlier work was discussed."


async def chat(client, capture, user, session, query):
    capture.messages = None
    response = await client.post(
        "/chat",
        json={
            "user_id": user,
            "session_id": session,
            "message": query,
            "acceptance_checks": [],
        },
    )
    response.raise_for_status()
    require(capture.messages and capture.messages[-1].content == query, session)
    return "\n".join(m.content for m in capture.messages)


async def history_trial(client, capture, case, mode):
    import agent
    from langchain_core.messages import AIMessage, HumanMessage

    session = f"{mode}-{case['id']}"
    transcript = []
    for index in range(case["turns"]):
        text = f"继续处理第 {index} 项。"
        if index == case["at"]:
            text = case["text"] + "x" * case.get("extra_user_chars", 0)
        transcript.extend(
            [
                HumanMessage(content=text),
                AIMessage(
                    content="ok"
                    + ("x" * case.get("assistant_chars", 0) if index == 0 else "")
                ),
            ]
        )
    agent.storage.save("history", session, transcript)
    prompt = await chat(client, capture, "history", session, "继续处理下一项。")
    require(SUMMARY in prompt, f"summary not triggered for {session}")
    saved = agent.storage.load("history", session)
    require([m.content for m in saved[:-2]] == [m.content for m in transcript], session)
    return case["text"] in prompt


async def scoped_trials(client, capture, cases):
    facts = cases["facts"]
    ids = {}
    sessions = cases["sessions"]
    for user, session, project, scopes in sessions.values():
        response = await client.put(
            f"/sessions/{user}/{session}/resources",
            json={
                "project_id": project,
                "memory_read_scopes": scopes,
                "skills": [],
                "permission_mode": "restricted",
            },
        )
        response.raise_for_status()

    rows = {}
    for step in cases["steps"]:
        user, session, *_ = sessions[step["session"]]
        op, fact = step["op"], step.get("fact")
        name = step["id"]
        if op == "chat":
            prompt = await chat(client, capture, user, session, cases["query"])
            rows[name] = [key for key, text in facts.items() if text in prompt]
            history = (
                (await client.get(f"/sessions/{user}/{session}"))
                .raise_for_status()
                .json()
            )
            require(
                all(
                    text not in msg["content"]
                    for msg in history["messages"]
                    for text in facts.values()
                ),
                f"persisted injected data at {name}",
            )
            continue
        url = f"/memory/session/{user}/{session}/{step['scope']}"
        if op == "add":
            response = await client.post(
                url, json={"memory": facts[fact], "infer": False}
            )
            ids[fact] = response.raise_for_status().json()["results"][0]["id"]
        elif op == "update":
            key = step["replace"]
            response = await client.put(
                f"{url}/{ids[fact]}", json={"memory": facts[key]}
            )
            if response.is_success:
                ids[key] = ids[fact]
        elif op == "delete":
            response = await client.delete(f"{url}/{ids[fact]}")
        elif op == "list":
            response = await client.get(url)
        else:
            raise ValueError(f"Unknown operation {op}")
        rows[name] = response.status_code
    return rows


async def run(cases):
    import agent
    import memory_service
    from app import app
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    class Capture(FakeListChatModel):
        """Observe the model input after the supervisor's prompt middleware."""

        messages: list | None = None

        def bind_tools(self, tools, **kwargs):
            return self

        def _call(self, messages, **kwargs):
            self.messages = messages
            return "ok"

    capture = Capture(responses=["ok"])
    with patch.object(agent, "_create_chat_model", return_value=capture):
        await agent.init_agent_async()
    # Deliberately omit every user constraint. Both policies see this summary.
    agent.model = FakeListChatModel(responses=[SUMMARY])
    agent.PLAN_EXECUTE_ENABLED = False
    history = {}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://eval"
    ) as client:
        # Keep history trials free of any memory retrieval.
        for mode, policy in (
            (
                "summary_only",
                patch("context_compaction._quoted_user_turns", return_value=[]),
            ),
            ("with_excerpts", nullcontext()),
        ):
            with policy:
                history[mode] = {
                    c["id"]: await history_trial(client, capture, c, mode)
                    for c in cases["history"]
                }

        memory_service.MEMORY_ENABLED = True
        memory = memory_service.init_memory()
        try:
            # Disable optional FastEmbed BM25 (may fetch a sparse model on first use).
            with patch.object(
                type(memory.vector_store), "_get_bm25_encoder", return_value=None
            ):
                steps = await scoped_trials(client, capture, cases)
        finally:
            memory.close()
            memory.vector_store.client.close()
    return {"history": history, "steps": steps}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--verify", type=Path)
    options.add_argument("--output", type=Path)
    args = parser.parse_args()
    source = DATA.read_text(encoding="utf-8")
    cases = json.loads(source)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    if args.verify:
        report = json.loads(args.verify.read_text(encoding="utf-8"))
        require(report["dataset_sha256"] == digest, "dataset digest")
        require(score(cases, report["observed"]) == report["summary"], "summary")
    else:
        # Fail before spaCy tries downloading a missing model.
        version("en-core-web-sm")
        with (
            isolated_backend(False),
            asyncio.Runner() as runner,  # Windows creates a socketpair here.
            patch.object(
                socket.socket, "connect", side_effect=RuntimeError("Offline evaluation")
            ),
        ):
            root = Path(os.environ["BACKEND_TMP_DIR"]).parent
            os.environ.update(
                CHAT_API_KEY="offline",
                CHAT_BASE_URL="http://127.0.0.1:1",
                MEM0_DIR=str(root / "mem0"),
                MEM0_TOP_K="5",
                MEM0_TELEMETRY="False",
                EMBEDDING_LOCAL_FILES_ONLY="true",
                EMBEDDING_MODEL="BAAI/bge-m3",
                EMBEDDING_DIM="1024",
                EMBEDDING_DEVICE="cpu",
                OMP_NUM_THREADS="4",
                HF_HUB_DISABLE_PROGRESS_BARS="1",
            )
            observed = runner.run(run(cases))
        report = {
            "dataset_sha256": digest,
            "protocol": "Synthetic, scripted lossy summary and model input capture. Local mem0/Qdrant + BAAI/bge-m3 CPU, no BM25, manual writes with infer=false.",
            "packages": {
                name: version(name)
                for name in ("mem0ai", "qdrant-client", "sentence-transformers")
            },
            "summary": score(cases, observed),
            "observed": observed,
        }
        if args.output:
            require(
                args.output.resolve() != DATA.resolve(), "refuse to overwrite inputs"
            )
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    summary = report["summary"]
    print(json.dumps(summary, indent=2))
    require(not summary["failures"], "regression")


if __name__ == "__main__":
    main()
