# tests/support/glm_coding_fixture.py
# Purpose: The GLM Coding Plan for the tests: the pinned Claude Code run by Haskap against the stand-in Z.ai endpoint.
# Used by: tests/subscriptions/test_glm_coding_runtime.py, tests/delegation/test_glm_delegation_coding.py,
#   tests/delegation/test_delegation_routes.py, tests/execution/test_pause_panel_ui.py,
#   tests/execution/test_paused_recovery_run.py and 38 other test modules.
# The pinned Claude Code is run by Haskap's own claude_runtime, broker and plan_role with a saved
# stand-in key, against tests.support.zai_coding_world. Nothing leaves this machine: the stand-in's
# proxy is the only way out of Claude Code's sandbox, and Haskap refuses to start Claude Code in a
# local-only process without a stand-in. All state is in the test's own directories: the GLM
# Coding Plan's home, the Anthropic connection's home, the provider key store, the account record
# and every XDG_* directory. The `glm` fixture fails the test when a Claude Code process it started
# is still running at its end.

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path

import pytest

from tests.support import procs, testroot
from tests.support.claude_fixture import (  # noqa: F401
    _ROOT,
    REQUIRED,
    needs_claude,
    running,
)
from tests.support.claude_mcp import Mcp
from tests.support.zai_coding_world import KEY, ZaiCodingWorld

ADAPTER = "glm-coding"
CONFIG = Path(__file__).resolve().parents[2] / "config/pipeline.yaml"
MODEL = "glm-5.3"
SPEC_MODEL = "glm-coding/glm-5.3"
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


# What a test of the GLM Coding Plan holds: the stand-in endpoint, the key it was saved with, the
# plan's and Claude Code's homes, and the ways to run Claude Code against it.
class Glm:
    # Keeps the world and the test folder and reads the two homes from harness.paths.
    def __init__(self, world: ZaiCodingWorld, tmp: Path):
        from harness import paths

        self.world, self.key, self.tmp = world, world.key, tmp
        self.home = paths.glm_coding_home()
        self.claude_home = paths.claude_code_home()

    # A ClaudeRuntime on the GLM Coding Plan profile with the saved key (`kw` goes to the runtime).
    def runtime(self, *, socket=None, instructions: str = "ROLE: the builder.", **kw):
        from harness.subscription import claude_code, claude_runtime, glm_coding

        credential, _ = glm_coding.key()
        return claude_runtime.ClaudeRuntime(
            instructions=instructions, tools_socket=socket, profile=claude_code.GLM_CODING,
            credential=credential or "", **kw)

    # Runs one turn of one role as the plan path runs it; `session` resumes that Claude Code session.
    # Returns: (runtime, session id, turn result).
    def turn(self, text: str = "Do the task.", *, schema=None, model: str = MODEL, socket=None,
             session: str | None = None, rt=None, **kw):
        rt = rt or self.runtime(socket=socket)
        rt.start()
        sid = (rt.resume_thread(session, model=model, instructions=rt.instructions)["id"]
               if session else rt.start_thread(model=model, instructions=rt.instructions)["id"])
        out = rt.run_turn(sid, [{"type": "text", "text": text}], output_schema=schema, **kw)
        return rt, sid, out

    # Makes a builder's call (or `role`'s) through plan_role.run_role_on_plan on the GLM Coding Plan.
    # Returns: (result, conversation).
    # Errors: whatever the call raises is left to the test.
    def role(self, *, role=None, message: str = "Do the task.", workspace=None, store=None,
             model: str = SPEC_MODEL, **kw):
        import asyncio

        from harness.agents import schemas
        from harness.config import ModelSpec, load_config
        from harness.models import Role
        from harness.subscription import plan_role

        config = load_config(CONFIG).model_copy(update={"runs_root": self.tmp / "runs",
                                                        "repo_path": self.tmp})
        ws = workspace or (self.tmp / "ws")
        Path(ws).mkdir(exist_ok=True)
        spec = ModelSpec(model=model, api_key_env="ZAI_CODING_API_KEY")
        from tests.support.call_scope import call_scope

        # In its call's scope, as sdk_stages makes every call (a test's own when it set one).
        with call_scope(self.tmp / "call-run", (role or Role.BUILDER).value):
            return asyncio.run(plan_role.run_role_on_plan(
                role=role or Role.BUILDER, spec=spec, message=message,
                response_schema=kw.pop("response_schema", schemas.BuilderOut), config=config,
                config_path=CONFIG, workspace=ws, hook_log=self.tmp / "hooks.jsonl",
                provider="glm-coding",
                resume_dir=(self.tmp / "store") if store is None else store, **kw))


# Fixture (function scope): the stand-in Z.ai coding endpoint, the pinned Claude Code found where
# it is installed, and a stand-in key saved for the GLM Coding Plan, all state in `tmp_path`, in
# local-only mode with the provider keys removed from the environment.
# Returns: yields a Glm.
# Errors: AssertionError at teardown when Claude Code processes it started are still running after
#   10 seconds.
@pytest.fixture
def glm(monkeypatch, tmp_path):
    from harness.runtime import provider_keys

    before = running()
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(_ROOT))
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ZAI_API_KEY", "ZAI_CODING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    world = ZaiCodingWorld(tmp_path / "zai-world")
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    provider_keys.save(ADAPTER, KEY)
    try:
        yield Glm(world, tmp_path)
    finally:
        world.close()
        deadline = time.monotonic() + 10
        while running() - before and time.monotonic() < deadline:
            time.sleep(0.05)
        left = running() - before
        assert not left, f"Claude Code processes left running: {sorted(left)}"


# tests.support.claude_mcp.Mcp whose one tool takes `delay` seconds, so a test can look at the
# processes of a turn while it is in a tool call.
class Tools(Mcp):
    # Keeps the delay and starts the server.
    def __init__(self, path: Path, delay: float = 0.0):
        self.delay = delay
        super().__init__(path)

    # Mcp._one with the delay before each tools/call answer.
    def _one(self, conn) -> None:
        f = conn.makefile("rw")
        with contextlib.suppress(OSError, ValueError):
            for line in f:
                m = json.loads(line)
                if "id" not in m:
                    continue
                method, result = m.get("method"), {}
                if method == "initialize":
                    result = {"protocolVersion": m["params"].get("protocolVersion"),
                              "capabilities": {"tools": {}},
                              "serverInfo": {"name": "haskap", "version": "0"}}
                elif method == "tools/list":
                    result = {"tools": [{"name": "terminal", "description": "Run a command",
                                         "inputSchema": {"type": "object", "properties": {
                                             "command": {"type": "string"}},
                                             "required": ["command"]}}]}
                elif method == "tools/call":
                    self.calls.append(m["params"])
                    time.sleep(self.delay)
                    result = {"content": [{"type": "text", "text": "ran: " + str(
                        (m["params"].get("arguments") or {}).get("command", ""))}]}
                f.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}) + "\n")
                f.flush()


# A tool socket's path, as the plan path makes them: in /tmp (and removed with the run's root,
# tests/support/testroot.py).
def tools_socket(name: str) -> Path:
    return testroot.tools_socket(f"{os.getpid()}-{name}")


# A context manager that watches what the processes of a Claude Code turn hold, read from /proc
# every 30 ms while they run: for each kind of process (bwrap, forward, claude, bridge, anything
# else) the names in its environment, whether any value or argument holds `secret`, and the
# environment it had. Only this test process's descendants are looked at.
class Watch:
    # Stores the secret; the watching thread starts on enter.
    def __init__(self, secret: str):
        self.secret = secret.encode()
        self.seen: dict[str, dict] = {}
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    # The kind of a process by its argv: bwrap, forward, claude, bridge or other.
    @staticmethod
    def kind(argv: list[str]) -> str:
        if argv and argv[0].endswith("bwrap"):
            return "bwrap"
        if any(a.endswith("haskap-forward.py") for a in argv[:4]):
            return "forward"
        if argv and "claude-code" in argv[0] and "--model" in argv:
            return "claude"
        if len(argv) > 2 and argv[2].endswith("mcp_bridge.py"):
            return "bridge"
        return "other"

    # The watching loop (see the class comment), until stopped.
    def _run(self) -> None:
        mine = os.getpid()
        while not self._stop.is_set():
            argvs = procs.commands()
            for pid in procs.descendants(mine):
                argv = argvs.get(pid)
                if not argv:
                    continue
                try:
                    env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                except OSError:
                    continue
                entry = self.seen.setdefault(self.kind(argv), {
                    "names": set(), "env": {}, "holds_secret": False, "argv_secret": False,
                    "argv": argv[:3]})
                for e in env:
                    if b"=" in e:
                        k, v = e.split(b"=", 1)
                        entry["names"].add(k.decode())
                        entry["env"][k.decode()] = v.decode(errors="replace")
                entry["holds_secret"] |= any(self.secret in e for e in env)
                entry["argv_secret"] |= any(self.secret in a.encode() for a in argv)
            time.sleep(0.03)

    # Starts watching.
    def __enter__(self):
        self._t.start()
        return self

    # Stops watching (waits up to 5 s for the thread).
    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._t.join(5)
