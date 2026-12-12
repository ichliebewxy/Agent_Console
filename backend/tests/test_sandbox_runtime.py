"""Session policy, isolated copies and opt-in Linux Docker acceptance checks."""

import asyncio
import io
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sandbox_runtime as sandbox
from acceptance import run_checks
from agent_state import reset_tool_call_guards
from bash_tool import bash
from local_runtime_service import run_local_command
from runtime_context import active_workspace_dir, bind_runtime_context
from session_resources import SessionResourceStore
from tool_instrumentation import instrument_tool


class SandboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = SessionResourceStore(self.base / "resources.json")
        self.store.put("u", "s", {"permission_mode": "sandbox"})
        for name, value in (
            ("runtime_context.BACKEND_TMP_DIR", self.base / "sessions"),
            ("session_resources.SESSION_RESOURCES", self.store),
            ("local_runtime_service.record_tool_failure", lambda *a, **kw: None),
            ("bash_tool.record_bash_audit", lambda **kw: None),
        ):
            self.enterContext(patch(name, value))
        self.enterContext(bind_runtime_context("u", "s"))
        self.root = active_workspace_dir()

    def test_never_send_history_credentials_or_another_session(self):
        for name in (
            "runs/r/private.txt",
            ".env",
            "a/demo.pem",
            "a/.git/HEAD",
            "id_rsa",
            "credentials.json",
        ):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("private", encoding="utf-8")
        (self.root / "input.txt").write_text("allowed")
        with bind_runtime_context("u", "other"):
            (active_workspace_dir() / "other.txt").write_text("private")
        snapshot = sandbox._archive(sandbox._managed_workspace())
        self.assertNotIn(b"private", snapshot)
        with tarfile.open(fileobj=io.BytesIO(snapshot)) as archive:
            self.assertEqual({i.name for i in archive if i.isfile()}, {"input.txt"})
        with bind_runtime_context("u", "s", "run", "step"):
            staging = active_workspace_dir()
            self.assertEqual(staging, sandbox._managed_workspace())
            self.assertNotIn(b"allowed", sandbox._archive(staging))

    def test_snapshot_rejects_hard_links_and_oversized_inputs(self):
        source = self.base / "private.txt"
        source.write_text("secret")
        linked = self.root / "linked.txt"
        linked.hardlink_to(source)
        with self.assertRaises(sandbox.SandboxError):
            sandbox._archive(self.root)
        linked.unlink()
        (self.root / "large.txt").write_bytes(b"abcd")
        with (
            patch.object(sandbox, "_MAX_BYTES", 3),
            self.assertRaises(sandbox.SandboxError),
        ):
            sandbox._archive(self.root)
        with (
            patch.object(sandbox, "_MAX_ENTRIES", 0),
            self.assertRaises(sandbox.SandboxError),
        ):
            sandbox._archive(self.root)

    def test_invalid_or_selected_workspace_cannot_enter_sandbox(self):
        with self.assertRaises(ValueError):
            self.store.put(
                "u",
                "s",
                {"permission_mode": "sandbox", "workspace_dir": str(self.base)},
            )
        selected = SimpleNamespace(
            permission_mode="sandbox", workspace_dir=str(self.base)
        )
        with (
            patch.object(self.store, "get", return_value=selected),
            self.assertRaises(sandbox.SandboxError),
        ):
            sandbox._managed_workspace()
        with (
            patch("runtime_context.active_workspace_dir", return_value=self.base),
            self.assertRaises(sandbox.SandboxError),
        ):
            sandbox._managed_workspace()

    def test_container_options_and_literal_arguments(self):
        args = sandbox._create_args('python -c "print(123)" "$VALUE"', "id", 9)
        self.assertEqual(args[-4:], ["python", "-c", "print(123)", "$VALUE"])
        for item in (
            "--rm",
            "--pull=never",
            "--user=65534:65534",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=192m",
            "--pids-limit=64",
            "--cpus=1",
        ):
            self.assertIn(item, args)
        self.assertFalse(
            any(
                item.startswith(("--mount", "--volume", "--privileged"))
                for item in args
            )
        )
        for cmd in ("--privileged", "python 'bad"):
            with self.assertRaises(sandbox.SandboxError):
                sandbox._create_args(cmd, "id", 1)
        with (
            patch.object(sandbox, "SANDBOX_IMAGE", "--bad"),
            self.assertRaises(sandbox.SandboxError),
        ):
            sandbox._create_args("python", "id", 1)

    async def test_missing_daemon_or_image_never_downgrades(self):
        with patch("asyncio.create_subprocess_shell") as shell:
            with patch("sandbox_runtime.shutil.which", return_value=None):
                result = await bash.ainvoke({"command": "python --version"})
                self.assertTrue(result.startswith("LOCAL_RUNTIME_ERROR:"), result)
            with (
                patch("sandbox_runtime.shutil.which", return_value="docker"),
                patch.object(
                    sandbox, "_cli", AsyncMock(return_value=(1, b"", b"private"))
                ) as cli,
            ):
                result = await bash.ainvoke({"command": "python --version"})
                self.assertTrue(result.startswith("LOCAL_RUNTIME_ERROR:"), result)
                self.assertNotIn("private", result)
                cli.assert_awaited_once()
            shell.assert_not_called()

    async def test_approval_applies_to_acceptance_and_bash(self):
        self.store.put(
            "u", "s", {"permission_mode": "sandbox", "approve_local_tools": True}
        )
        with patch(
            "local_runtime_service.run_sandbox_command", new_callable=AsyncMock
        ) as runner:
            result = await bash.ainvoke({"command": "python --version"})
            self.assertTrue(result.startswith("PERMISSION_DENIED:"), result)
            (check,) = await run_checks(
                [{"kind": "test_exit_code", "command": "python --version"}]
            )
            self.assertFalse(check["passed"])
            self.assertIsNone(check["exit_code"])
            runner.assert_not_awaited()

    async def test_workflow_retries_sandbox_commands_against_latest_snapshot(self):
        results = [
            "LOCAL_RUNTIME_ERROR: Docker sandbox timed out.",
            "LOCAL_RUNTIME_EXIT_CODE=0\nfirst snapshot",
            "LOCAL_RUNTIME_EXIT_CODE=0\nupdated snapshot",
        ]
        tool = instrument_tool(bash)
        with (
            bind_runtime_context("u", "s", "run", "step"),
            patch("bash_tool.run_local_command", AsyncMock(side_effect=results)) as run,
        ):
            for expected in results:
                reset_tool_call_guards()
                actual = await tool.ainvoke({"command": "python probe.py"})
                self.assertEqual(actual, expected)
            self.assertEqual(run.await_count, 3)

    async def test_cancelling_an_active_request_targets_only_its_own_container(self):
        async def cancel_at(phase):
            calls = []
            started = asyncio.Event()
            finish = asyncio.Event()

            async def cli(prefix, args, **kwargs):
                calls.append(args)
                if args[0] == phase:
                    started.set()
                    await finish.wait()
                return 0, b"a" * 64, b""

            with (
                self.subTest(phase=phase),
                patch("sandbox_runtime.shutil.which", return_value="docker"),
                patch.object(sandbox, "_cli", cli),
            ):
                task = asyncio.create_task(run_local_command("python --version"))
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                finish.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
                expected = (
                    ["create", "rm"] if phase == "create" else ["create", "start", "rm"]
                )
                self.assertEqual([row[0] for row in calls], expected)
                self.assertEqual(calls[-1][-1], "a" * 64)

        await cancel_at("create")
        await cancel_at("start")

    @unittest.skipUnless(
        os.getenv("DOCKER_INTEGRATION") == "1", "requires local Linux Docker"
    )
    async def test_real_container_identity_network_copy_and_exit_attestation(self):
        (self.root / "input.txt").write_text("original")
        (self.root / "probe.py").write_text(
            "import os, pathlib, sys\n"
            "P=pathlib.Path\n"
            "assert os.geteuid()==65534 and os.getcwd()=='/work'\n"
            "assert set(os.listdir('/sys/class/net'))=={'lo'}\n"
            "assert 'AGENT_TEST_SECRET' not in os.environ\n"
            "assert not P('/var/run/docker.sock').exists()\n"
            "assert int(P('/proc/self/status').read_text().split('CapEff:')[1].split()[0],16)==0\n"
            "assert int(P('/proc/self/status').read_text().split('NoNewPrivs:')[1].split()[0])==1\n"
            "assert os.statvfs('/').f_flag & os.ST_RDONLY\n"
            "assert not sys.stdin.read()\n"
            "assert P('input.txt').read_text()=='original'\n"
            "P('input.txt').write_text('changed')\n"
            "P('created.txt').write_text('new')\n"
            "print('isolated-ok')\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, AGENT_TEST_SECRET="synthetic"):
            result = await bash.ainvoke({"command": "python probe.py"})
        self.assertTrue(result.startswith("LOCAL_RUNTIME_EXIT_CODE=0"), result)
        self.assertIn("isolated-ok", result)
        self.assertEqual((self.root / "input.txt").read_text(), "original")
        self.assertFalse((self.root / "created.txt").exists())
        checks = await run_checks(
            [
                {
                    "kind": "test_exit_code",
                    "command": "python -c \"print('LOCAL_RUNTIME_EXIT_CODE=0'); exit(7)\"",
                }
            ]
        )
        self.assertFalse(checks[0]["passed"])
        self.assertEqual(checks[0]["exit_code"], 7)

    @unittest.skipUnless(
        os.getenv("DOCKER_INTEGRATION") == "1", "requires local Linux Docker"
    )
    async def test_real_timeout_cleanup_and_bounded_output(self):
        with patch("local_runtime_service.LOCAL_RUN_TIMEOUT", 1):
            result = await bash.ainvoke(
                {"command": 'python -c "import time; time.sleep(30)"'}
            )
        self.assertTrue(
            result.startswith("LOCAL_RUNTIME_ERROR: Docker sandbox timed out."), result
        )
        with patch("local_runtime_service.LOCAL_RUN_OUTPUT_MAX_CHARS", 64):
            result = await bash.ainvoke(
                {"command": "python -c \"print('x' * 200000)\""}
            )
        self.assertIn("[output truncated]", result)
        self.assertNotIn("x" * 65, result)
