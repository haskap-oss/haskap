# tests/journeys/test_prelive_runtime_interrupts.py
# Purpose: Pre-live checks of what a subscription runtime does when it is stopped
#   part-way, on the real pinned runtimes against their stand-ins.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# The runtimes: the pinned Claude Code for the Claude subscription
# (tests/support/claude_standin.py) and for the GLM Coding Plan
# (tests/support/zai_coding_world.py), the pinned Codex for the ChatGPT plan
# (tests/support/standin_openai_auth.py, tests/support/standin_responses.py),
# and the pinned Kimi Code CLI signed in to the stand-in Kimi account
# (tests/support/kimi_world.py; never the membership key, whose client route is
# restricted). A provider that never answers is ended by the role's own time
# limit (role_timeout_seconds), not by a cancel: the role ends within the limit
# and the runtime's stopping grace, no runtime process is left, the completed
# step is kept, nothing is taken for an answer, and without an approved
# allowance the chain does not move to its API entry. A run killed while a tool
# call runs, then resumed from its record: the runtime's own thread continues,
# the started command is not run again, the completed call is not replayed,
# and the resumed turn finishes. (Kimi Code through the pinned CLI in a whole `harness run`
# went with that command, M13 S5.) Nothing leaves 127.0.0.1.

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.runtime import confine
from tests.support import procs
from tests.support.claude_fixture import needs_claude, toolchains_root
from tests.support.claude_standin import needs_claude_code
from tests.support.kimi_fixture import needs_real_cli
from tests.support.plan_standin import needs_codex

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
pytestmark = [pytest.mark.toolchain]
NS = "mcp__haskap"
ANSWER = {"implemented": True, "what_changed": "wrote step.log", "test_added": "none"}
# The step the role completes before the provider stops answering, and the
# command that is running when the run is killed: each counts its executions.
DONE_STEP = "echo done >> step.log && echo step-one-ok"
WAITING = ("echo started >> started.log; while [ ! -f release ]; do sleep 0.1; done; "
           "echo finished >> finished.log")


# ------------------------------------------------------------------ the four routes

# One subscription connection on its pinned runtime and stand-in, scripted in one
# vocabulary for all routes: decide(results, n) sees the tool results the request
# carries (dicts with "text" and "error") and returns ("tool", command), ("answer",
# fields) or ("hang",).
# State: id, provider, model and key_env name the route; api_backup is the API entry a
#   chain would move to; released ends a hang.
class Route:
    id = provider = model = key_env = ""
    api_backup: tuple[str, str] = ("", "")

    # Sets the scratch directory and the default script, which answers ANSWER at once.
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.released = threading.Event()
        self.decide = lambda results, n: ("answer", ANSWER)

    # Returns: The route's chain entry.
    @property
    def entry(self) -> dict:
        return {"route": self.id, "model": self.model}

    # Returns: The chain entry of the route's API backup.
    @property
    def api_entry(self) -> dict:
        return {"route": self.api_backup[0], "model": self.api_backup[1]}

    # What the stand-in saw, read the same way for every route (bodies, results, calls).
    # Returns: The model request bodies the stand-in saw. Defined by each route.
    # Errors: NotImplementedError here.
    def bodies(self) -> list[dict]:
        raise NotImplementedError

    # Returns: The tool results a request body carries. Defined by each route.
    # Errors: NotImplementedError here.
    def results(self, body: dict) -> list[dict]:
        raise NotImplementedError

    # Returns: The terminal commands of the tool calls in the request's history. Defined
    #   by each route.
    # Errors: NotImplementedError here.
    def calls(self, body: dict) -> list[str]:
        raise NotImplementedError

    # Blocks a hung answer until the route is closed (at most 300 seconds).
    def _hold(self) -> None:
        self.released.wait(300)

    # Releases any hung answer.
    def close(self) -> None:
        self.released.set()


# Returns: The text of a message content in any shape (a string, a list of parts, or
#   anything else as JSON).
def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text") or "") if isinstance(c, dict) else str(c)
                         for c in content)
    return json.dumps(content)


# A route whose runtime is Claude Code against an Anthropic-shaped stand-in (the Claude
# subscription, and the GLM Coding Plan's Z.ai endpoint).
class _Anthropic(Route):
    # Answers one model request from decide: a Haskap terminal tool call, a hang, or the
    # answer filled to the request's schema.
    def _reply(self, body: dict, n: int):
        from tests.support.claude_standin import answer_schema, minimal

        step = self.decide(self.results(body), n)
        if step[0] == "tool":
            return {"tool": f"{NS}__terminal", "input": {"command": step[1]}}
        if step[0] == "hang":
            return {"hang": True}
        return {"structured": minimal(answer_schema(body), value=step[1])}

    # Returns: The model request bodies the stand-in world saw.
    def bodies(self) -> list[dict]:
        return [m["body"] for m in self.world.messages]

    # Returns: The tool_result blocks of the request, as text and error flag.
    def results(self, body: dict) -> list[dict]:
        return [{"text": _text(b.get("content")), "error": bool(b.get("is_error"))}
                for m in body.get("messages") or [] if isinstance(m.get("content"), list)
                for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]

    # Returns: The commands of the request's Haskap terminal tool_use blocks.
    def calls(self, body: dict) -> list[str]:
        return [str((b.get("input") or {}).get("command"))
                for m in body.get("messages") or [] if isinstance(m.get("content"), list)
                for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_use"
                and b.get("name") == f"{NS}__terminal"]


# The Claude subscription on the pinned Claude Code, signed in on the stand-in, with an
# OpenAI API backup.
class Claude(_Anthropic):
    id, provider, model, key_env = ("claude-code", "claude-code", "anthropic/claude-sonnet-5",
                                    "ANTHROPIC_API_KEY")
    api_backup = ("openai", "openai/gpt-5.6-terra")

    # Starts the Claude stand-in world and signs in through Haskap's relay.
    # Errors: AssertionError when the sign-in does not complete.
    # Side effects: Sets the world's environment and briefly lifts the sign-in relay
    #   restriction, which this local-only process honours.
    def __init__(self, tmp: Path, monkeypatch):
        from harness.subscription import claude_signin
        from tests.support.claude_fixture import code_from_page, reset_state
        from tests.support.claude_standin import ClaudeWorld

        super().__init__(tmp)
        self.world = ClaudeWorld(tmp / "claude-world", answer=self._reply)
        for k, v in self.world.env().items():
            monkeypatch.setenv(k, v)
        # Signing in is the person's own step in Claude Code; the page's relay of it
        # is restricted (harness.providers.route_policy), and lifted here only for
        # the stand-in, in this local-only process.
        monkeypatch.setenv("HASKAP_POLICY_LIFT", "claude-code:signin_relay")
        reset_state()
        view = claude_signin.start()
        assert view["status"] == "waiting", view
        assert claude_signin.submit(code_from_page(self.world, view["url"]))["status"] == "signed_in"
        monkeypatch.delenv("HASKAP_POLICY_LIFT")
        self._reset = reset_state

    # Releases hangs, resets the sign-in state and closes the world.
    def close(self) -> None:
        super().close()
        self._reset()
        self.world.close()


# The GLM Coding Plan on the pinned Claude Code against the Z.ai coding stand-in, with
# an Anthropic API backup.
class Glm(_Anthropic):
    id, provider, model, key_env = "glm-coding", "glm-coding", "glm-coding/glm-5.3", "ZAI_CODING_API_KEY"
    api_backup = ("anthropic", "anthropic/claude-sonnet-5")

    # Starts the Z.ai coding stand-in world and saves its key.
    def __init__(self, tmp: Path, monkeypatch):
        from harness.runtime import provider_keys
        from tests.support.zai_coding_world import KEY, ZaiCodingWorld

        super().__init__(tmp)
        self.world = ZaiCodingWorld(tmp / "zai-world", answer=self._reply)
        for k, v in self.world.env().items():
            monkeypatch.setenv(k, v)
        provider_keys.save("glm-coding", KEY)

    # Releases hangs and closes the world.
    def close(self) -> None:
        super().close()
        self.world.close()


# The ChatGPT plan on the pinned Codex against the stand-in sign-in and Responses API,
# with an Anthropic API backup.
class ChatGPT(Route):
    id, provider, model, key_env = "chatgpt", "openai", "openai/gpt-5.6-terra", "OPENAI_API_KEY"
    api_backup = ("anthropic", "anthropic/claude-sonnet-5")

    # Starts the sign-in and Responses stand-ins and signs in.
    # Errors: AssertionError when the sign-in does not complete.
    def __init__(self, tmp: Path, monkeypatch):
        import urllib.request

        from harness.subscription import openai_signin
        from tests.support.standin_openai_auth import OpenAIAuth
        from tests.support.standin_responses import Responses

        super().__init__(tmp)
        self.auth = OpenAIAuth()
        self.api = Responses(self._reply)
        monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp / "subs"))
        monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", self.auth.base)
        monkeypatch.setenv("HASKAP_OPENAI_API_BASE", self.api.base_url)
        a = openai_signin.Attempt()
        urllib.request.urlopen(a.authorize_url, timeout=10).read()
        assert a.status == "done", a.message

    # Answers one Responses request from decide: a terminal function call, a hang that
    # ends in a 500 error once released, or the answer as text filled to the schema.
    def _reply(self, body: dict, n: int):
        from tests.support.plan_standin import fill
        from tests.support.standin_responses import call, text

        step = self.decide(self.results(body), n)
        if step[0] == "tool":
            return call("terminal", {"command": step[1]}, namespace=NS)
        if step[0] == "hang":
            self._hold()
            return {"status": 500, "error": {"message": "stand-in: released"}}
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        return text(json.dumps(fill(dict(step[1]), schema)))

    # Returns: The Responses request bodies the stand-in saw.
    def bodies(self) -> list[dict]:
        return [r["body"] for r in self.api.responses()]

    # Returns: The function_call_output items of the request.
    def results(self, body: dict) -> list[dict]:
        return [{"text": _text(it.get("output")), "error": False}
                for it in body.get("input") or [] if it.get("type") == "function_call_output"]

    # Returns: The commands of the request's terminal function calls.
    def calls(self, body: dict) -> list[str]:
        out = []
        for it in body.get("input") or []:
            if it.get("type") == "function_call" and it.get("name") == "terminal":
                with contextlib.suppress(ValueError, TypeError):
                    out.append(str(json.loads(it.get("arguments") or "{}").get("command")))
        return out

    # Releases hangs and stops the stand-ins.
    def close(self) -> None:
        super().close()
        self.api.close()
        self.auth.close()


_SCHEMA = re.compile(r"matches this JSON schema:\n(\{.*\})", re.DOTALL)


# Kimi Code through the Kimi sign-in, on the pinned Kimi Code CLI, with an Anthropic API
# backup.
class Kimi(Route):
    id, provider, model, key_env = ("kimi-code", "kimi-code-signin", "kimi-code/kimi-for-coding",
                                    "KIMI_CODE_API_KEY")
    api_backup = ("anthropic", "anthropic/claude-sonnet-5")

    # Starts the Kimi account stand-in and signs in, then stops the account's server (a
    # run needs only the sign-in).
    def __init__(self, tmp: Path, monkeypatch):
        from harness.subscription import kimi_server
        from tests.support.kimi_fixture import reset_state, sign_in
        from tests.support.kimi_world import KimiWorld

        super().__init__(tmp)
        self.world = KimiWorld(script=self._reply)
        for k, v in self.world.env().items():
            monkeypatch.setenv(k, v)
        monkeypatch.delenv(kimi_server.STANDIN_ENV, raising=False)
        reset_state()
        sign_in(self.world)
        kimi_server.stop()           # a run needs the sign-in, not the account's server
        self._reset = reset_state

    # Answers one chat request from decide: a Haskap terminal tool call, a hang that
    # ends in a 500 error once released, or the answer filled to the JSON schema the CLI
    # put in the messages.
    def _reply(self, body: dict, n: int):
        from tests.support.kimi_world import reply_call, reply_text
        from tests.support.plan_standin import fill

        step = self.decide(self.results(body), n)
        if step[0] == "tool":
            return reply_call(f"{NS}__terminal", {"command": step[1]})
        if step[0] == "hang":
            self._hold()
            return {"status": 500, "error": {"error": {"message": "stand-in: released"}}}
        found = _SCHEMA.search("\n".join(_text(m.get("content")) for m in body.get("messages") or []))
        schema = json.JSONDecoder().raw_decode(found.group(1))[0] if found else {}
        return reply_text(json.dumps(fill(dict(step[1]), schema)))

    # Returns: The chat request bodies the Kimi stand-in saw.
    def bodies(self) -> list[dict]:
        return [r["body"] for r in self.world.chat_requests()]

    # Returns: The tool messages of the request.
    def results(self, body: dict) -> list[dict]:
        return [{"text": _text(m.get("content")), "error": False}
                for m in body.get("messages") or [] if m.get("role") == "tool"]

    # Returns: The commands of the request's tool calls.
    def calls(self, body: dict) -> list[str]:
        out = []
        for m in body.get("messages") or []:
            for tc in m.get("tool_calls") or []:
                with contextlib.suppress(ValueError, TypeError):
                    out.append(str(json.loads(tc["function"]["arguments"]).get("command")))
        return out

    # Asserts that every request came from the pinned CLI, then releases hangs, stops
    # the Kimi server, resets the sign-in state and closes the world.
    def close(self) -> None:
        from harness.subscription import kimi_server

        if self.world.chat_requests():
            _pinned_cli_only(self.world)
        super().close()
        kimi_server.stop()
        self._reset()
        self.world.close()


ROUTES = [
    pytest.param(Claude, id="claude-code", marks=needs_claude_code()),
    pytest.param(Glm, id="glm-coding", marks=needs_claude()),
    pytest.param(ChatGPT, id="chatgpt", marks=[needs_codex(), pytest.mark.skipif(
        confine.abi() < 1, reason="no Landlock on this kernel")]),
    pytest.param(Kimi, id="kimi-code", marks=needs_real_cli()),
]


# Every API provider a chain's backup entry could reach, on one loopback listener that
# records each request and answers 500.
class Silent:
    # Starts the listener on a free port in a daemon thread.
    def __init__(self):
        seen = self.seen = []

        # Request handler that records each GET and POST and refuses it.
        class H(BaseHTTPRequestHandler):
            # Silences the default request log.
            def log_message(self, *a):
                return

            # Records the method, path and the first 2000 bytes of the body, then
            # answers 500.
            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                seen.append({"method": self.command, "path": self.path,
                             "body": self.rfile.read(n)[:2000].decode(errors="replace")})
                data = b'{"error": {"message": "stand-in: no API request was expected"}}'
                self.send_response(500)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _any

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    # Stops the listener.
    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


# Returns: This process's running (not zombie) descendants that procs.commands() lists:
#   a turn's runtime (Claude Code, Codex, the Kimi Code CLI, their sandboxes and
#   Haskap's MCP bridge) or the tool's shell.
def _runtime_processes() -> set[int]:
    cmds = procs.commands()
    out = set()
    for pid in procs.descendants():
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if state != "Z" and pid in cmds:
            out.add(pid)
    return out


# Waits up to seconds for the runtime processes started since before to end.
# Returns: Those still running.
def _settled(before: set[int], seconds: float = 15) -> set[int]:
    deadline = time.monotonic() + seconds
    left = _runtime_processes() - before
    while left and time.monotonic() < deadline:
        time.sleep(0.1)
        left = _runtime_processes() - before
    return left


# Function-scoped fixture, parametrized over the four routes: one Route with scratch XDG
# and runtime homes, local-only mode, no plan retries and no API keys in the
# environment.
# Errors: AssertionError at teardown when a runtime process the test started is still
#   running.
@pytest.fixture(params=ROUTES)
def route(request, tmp_path, monkeypatch):
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "ZAI_API_KEY",
                 "ZAI_CODING_API_KEY", "KIMI_API_KEY", "KIMI_CODE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    from harness.subscription import plan_role

    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})
    before = _runtime_processes()
    r = request.param(tmp_path, monkeypatch)
    try:
        yield r
    finally:
        r.close()
        left = _settled(before)
        assert not left, {p: procs.commands().get(p) for p in left}


# ------------------------------------------------------------------ 1. a provider that never answers

# Returns: The pipeline configuration with runs_root and repo_path under tmp, plus
#   update.
def _config(tmp: Path, **update):
    from harness.config import load_config

    (tmp / "repo").mkdir(exist_ok=True)
    return load_config(CONFIG).model_copy(update={"runs_root": tmp / "runs",
                                                  "repo_path": tmp / "repo", **update})


# Returns: The rows of run_dir/audit.jsonl, or [] when it does not exist.
def _audit(run_dir: Path) -> list[dict]:
    path = run_dir / "audit.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# Returns: The rows of a hook log, or [] when it does not exist.
def _hooks(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# Returns: The scripted terminal commands (DONE_STEP, WAITING) the path guard saw before
#   each ran, in order.
def _commands_run(hooks: list[dict]) -> list[str]:
    out = []
    for h in hooks:
        blob = json.dumps(h)
        for cmd in (DONE_STEP, WAITING):
            if json.dumps(cmd)[1:-1] in blob:
                out.append(cmd)
    return out


CEILING = 12


# Function-scoped fixture: a Silent listener standing in for every API; closed
# afterwards.
@pytest.fixture
def api():
    s = Silent()
    yield s
    s.close()


# On each route, a builder whose provider answers one tool call and then hangs is ended
# by role_timeout_seconds within its grace: the step and its record are kept, nothing
# counts as an answer, and with no allowance approved no API is asked and nothing is
# spent.
def test_a_provider_that_never_answers_is_ended_by_the_role_time_limit(route, api, tmp_path,
                                                                       monkeypatch):
    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.audit import AuditLog
    from harness.record.budget import Ledger
    from harness.record.observability import TraceLog, Tracer
    from harness.runtime import provider_keys
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy

    route.decide = lambda results, n: ("tool", DONE_STEP) if not results else ("hang",)
    for slot in list(proxy_mod.UPSTREAM):
        monkeypatch.setitem(proxy_mod.UPSTREAM, slot, api.base + "/v1")
    # The backup's key is connected: only the missing approval keeps it unused.
    provider_keys.save("anthropic", "sk-ant-standin-not-a-key-000000000000")
    provider_keys.save("openai", "sk-standin-not-a-key-0000000000000000")
    run_id = "run-timeout"
    run_dir = tmp_path / "runs" / run_id
    audit = AuditLog(tmp_path / "runs", run_id)
    tracer = Tracer(TraceLog(tmp_path / "runs", run_id))
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    prices=prices.snapshot_for([route.api_entry["model"]]))
    agents = {"builder-a": {"profile": "builder", "parent": None,
                            "chain": [route.entry, route.api_entry]}}
    billing = policy.RunBilling.from_definition(
        {"parameters": {"agents": agents, "run_usd": 3.0, "allowance_approved": False}}, run_dir)
    billing.audit, billing.kimi_via = audit, "signin" if route.id == "kimi-code" else ""
    assert billing.allowance_usd == 0.0
    ws = tmp_path / "ws"
    ws.mkdir()
    config = _config(tmp_path, role_timeout_seconds=CEILING)
    hooks = tmp_path / "hooks.jsonl"

    # Runs the builder's traced role under the run's billing and the egress proxy.
    # Returns: The role's result (the test expects RoleTimeout instead).
    async def go():
        tok = policy.BILLING.set(billing)
        try:
            with proxy_mod.egress(runs_root=tmp_path / "runs", run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="build", tracer=tracer, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", builder_id="builder-a", round=1, role=Role.BUILDER,
                    spec=ModelSpec(model=route.model, api_key_env=route.key_env),
                    message="Write step.log, then report.", response_schema=BuilderOut,
                    config=config, config_path=CONFIG, workspace=ws, hook_log=hooks,
                    resume_dir=run_dir / "conversations")
        finally:
            policy.BILLING.reset(tok)

    begun = time.monotonic()
    with pytest.raises(sdk_stages.RoleTimeout):
        asyncio.run(go())
    took = time.monotonic() - begun
    from harness.subscription import claude_runtime as cr

    # Ended by the limit, within it and the runtime's stopping grace.
    assert CEILING - 1 <= took < CEILING + 2 * cr.STOP_GRACE_SECONDS + 10, took
    assert [len(route.results(b)) for b in route.bodies()][:2] == [0, 1], (
        "the provider was asked twice: the step, then the request it never answered")
    # The completed step is kept: its file, and its tool call on the guard's record.
    assert (ws / "step.log").read_text() == "done\n"
    assert _commands_run(_hooks(hooks)) == [DONE_STEP]
    [rec] = [json.loads(p.read_text()) for p in (run_dir / "conversations").rglob("plan.json")]
    assert rec["thread_id"] and rec["answer"] is None and rec["status"] != "completed", rec
    assert any(DONE_STEP in json.dumps(i) for i in rec["items"]), "the step is in the call's record"
    # Nothing was taken for an answer, and nothing moved to the API.
    events = _audit(run_dir)
    names = [e["event"] for e in events]
    [call] = [e for e in events if e["event"] == "plan_call"]
    assert call["outcome"] not in ("ok", "replayed") and call["route"] == route.id, call
    assert [e["outcome"] for e in events if e["event"] == "role_ended"] == ["error"]
    assert not {"chain_transition", "chain_exhausted", "billing_transition",
                "call_dispatched"} & set(names), names
    assert api.seen == [], "no API provider was asked"
    assert ledger.usd == 0.0 and ledger.tokens == 0
    [span] = [s for s in tracer.log.read() if not s.get("tool_name")]
    assert span["outcome"] != "ok" and span["response"] is None and span["cost_usd"] == 0.0


# ------------------------------------------------------------------ 2. killed while a tool runs

# The run's process, as far as this role is concerned: the role's call through
# ``plan_role`` with its tool server in this process, and the runtime under it.
RUNNER = '''\
import asyncio, json, sys
from pathlib import Path
sys.path.insert(0, {root!r})
from harness.agents import schemas
from harness.config import ModelSpec, load_config
from harness.models import Role
from harness.subscription import plan_role
a = json.loads(sys.argv[1])
config = load_config(Path(a["config"])).model_copy(update={{
    "runs_root": Path(a["runs"]), "repo_path": Path(a["repo"])}})
from harness.runtime import terminal_net
# In its call's scope, as sdk_stages makes every call.
with terminal_net.recording(Path(a["store"]).parent / "call-run", "builder"):
    asyncio.run(plan_role.run_role_on_plan(
        role=Role.BUILDER, spec=ModelSpec(model=a["model"], api_key_env=a["key_env"]),
        message=a["message"], response_schema=schemas.BuilderOut, config=config,
        config_path=Path(a["config"]), workspace=Path(a["ws"]), hook_log=Path(a["hooks"]),
        provider=a["provider"], resume_dir=Path(a["store"])))
'''
MESSAGE = "Write step.log, then wait for the release file, then report."


# Runs the builder's call on the plan path for route in this process.
# Returns: The result of plan_role.run_role_on_plan (the answer and the conversation
#   record).
def _role_on_plan(route: Route, tmp: Path, *, store: Path, replay_from: Path | None = None):
    from harness.agents import schemas
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription import plan_role
    from tests.support.call_scope import call_scope

    # In its call's scope, as sdk_stages makes every call.
    with call_scope(tmp / "call-run", "builder"):
        return asyncio.run(plan_role.run_role_on_plan(
            role=Role.BUILDER, spec=ModelSpec(model=route.model, api_key_env=route.key_env),
            message=MESSAGE, response_schema=schemas.BuilderOut, config=_config(tmp),
            config_path=CONFIG, workspace=tmp / "ws", hook_log=tmp / "hooks.jsonl",
            provider=route.provider, resume_dir=store, replay_from=replay_from))


# Removes /tmp/haskap-tools-*.sock files not in before that nothing listens on (the
# killed process's tool socket).
def _stale_tool_sockets(before: set[str]) -> None:
    for p in Path("/tmp").glob("haskap-tools-*.sock"):
        if str(p) in before:
            continue
        s = socket.socket(socket.AF_UNIX)
        try:
            s.connect(str(p))
        except ConnectionRefusedError:
            p.unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            s.close()


# On each route, a builder process killed while its second command waits on a file is
# resumed from its record: the runtime's thread continues, each command ran once, no
# tool runs on resume, the interrupted call is named by its id with its effect unknown,
# and one operation_ambiguous is recorded.
def test_a_run_killed_while_a_tool_runs_resumes_without_running_it_again(route, tmp_path):
    phase = {"resumed": False}

    # Script: the step, then the waiting command; after the resume, the answer.
    def decide(results, n):
        if phase["resumed"]:
            return ("answer", ANSWER)
        return ("tool", DONE_STEP) if not results else ("tool", WAITING)

    route.decide = decide
    ws = tmp_path / "ws"
    ws.mkdir()
    first, second = tmp_path / "store-1", tmp_path / "store-2"
    script = tmp_path / "runner.py"
    script.write_text(RUNNER.format(root=str(ROOT)))
    args = {"config": str(CONFIG), "runs": str(tmp_path / "runs"), "repo": str(tmp_path / "repo"),
            "model": route.model, "key_env": route.key_env, "message": MESSAGE, "ws": str(ws),
            "hooks": str(tmp_path / "hooks.jsonl"), "provider": route.provider,
            "store": str(first)}
    _config(tmp_path)
    sockets = {str(p) for p in Path("/tmp").glob("haskap-tools-*.sock")}
    # What already ran below this worker before the run (another module's, in a full run of
    # the suite), so only what the killed run started is counted below, as the route
    # fixture's own check counts.
    earlier = set(procs.started_here())
    log = (tmp_path / "runner.log").open("wb")
    proc = subprocess.Popen([sys.executable, str(script), json.dumps(args)], cwd=str(tmp_path),
                            env=os.environ.copy(), stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    try:
        deadline = time.monotonic() + 180
        while not (ws / "started.log").exists():
            assert proc.poll() is None, (tmp_path / "runner.log").read_text()[-3000:]
            assert time.monotonic() < deadline, "the waiting command never started"
            time.sleep(0.05)
        time.sleep(0.5)                     # the command is running, the tool call open
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)
        log.close()
    # Everything of the killed run is gone: its runtime and its sandbox (they die
    # with it), and the command's shell. Released now, a survivor would finish it.
    (ws / "release").touch()
    deadline = time.monotonic() + 10

    # Returns: What of the killed run still runs.
    def survivors():
        return {pid: argv for pid, argv in procs.started_here(holding=tmp_path).items()
                if pid not in earlier}

    left = survivors()
    while left and time.monotonic() < deadline:
        time.sleep(0.1)
        left = survivors()
    assert left == {}, left
    time.sleep(1.0)
    assert not (ws / "finished.log").exists(), "nothing of the killed run went on"
    _stale_tool_sockets(sockets)
    [rec] = [json.loads(p.read_text()) for p in first.rglob("plan.json")]
    assert rec["thread_id"] and rec["answer"] is None and rec["status"] == "running", rec
    # Haskap's own record (harness.context.continuity): the finished step, and
    # the waiting command begun, with no end.
    from harness.context.continuity import JOURNAL

    [store] = [p.parent for p in first.rglob("plan.json")]
    journal = [json.loads(x) for x in (store / JOURNAL).read_text().splitlines()]
    assert [(j["state"], j.get("tool")) for j in journal] == [
        ("started", "terminal"), ("finished", None), ("started", "terminal")]
    assert journal[1]["call_id"] == journal[0]["call_id"] != journal[2]["call_id"]
    asked_before = len(route.bodies())
    assert asked_before == 2, "the step, then the call of the command that was running"

    phase["resumed"] = True
    result, conv = _role_on_plan(route, tmp_path, store=second, replay_from=first)
    assert result is not None and result.implemented
    assert conv.resumed and conv.thread_id == rec["thread_id"] and not conv.handoff, (
        "the runtime's own thread continued")
    # Exactly the intended executions: the started command once (and never to its
    # end), the completed one once; the guard saw each once.
    assert (ws / "started.log").read_text() == "started\n"
    assert not (ws / "finished.log").exists()
    assert (ws / "step.log").read_text() == "done\n"
    assert _commands_run(_hooks(tmp_path / "hooks.jsonl")) == [DONE_STEP, WAITING]
    assert conv.tool_calls == [], "the resumed turn ran no tool"
    # What the model was given: the completed step with its result, and the
    # interrupted call, which is not reported as having completed.
    resumed = route.bodies()[asked_before:]
    assert resumed, "the resumed turn asked the provider"
    body = resumed[0]
    assert route.calls(body) == [DONE_STEP, WAITING], "each call once, in the order made"
    texts = [r["text"] for r in route.results(body)]
    # Each runtime gives the interrupted call an outcome of its own (Claude Code:
    # unknown, Codex: aborted, the Kimi Code CLI: interrupted), never the
    # terminal's report of a command that ran to its end.
    assert len(texts) == 2 and "step-one-ok" in texts[0], texts
    assert "exit code" not in texts[1] and texts[1].strip(), texts
    [rec2] = [json.loads(p.read_text()) for p in second.rglob("plan.json")]
    assert rec2["status"] == "completed" and rec2["resumed"] is True
    # The interrupted call is named by the runtime's own id where it passes one
    # (Codex callId, Claude Code's tool_use id) or announces it (the Kimi Code
    # CLI's toolCallId: its turn and the model's call id, "0:call_x"), and the
    # model is told, by that id, that its effect is unknown.
    [amb] = conv.ambiguous
    assert amb["resolution"] == "told_agent" and amb["tool"] == "terminal"
    assert "started.log" in amb["detail"]
    said = json.dumps(resumed)
    model_id = amb["tool_call_id"].split(":", 1)[-1]
    assert model_id and f'"{model_id}"' in said, "the id the runtime's own history gives the call"
    if route.provider != "kimi-code-signin":
        assert amb["tool_call_id"] == journal[-1]["call_id"]
    assert f"Tool call {amb['tool_call_id']} (terminal" in said
    assert "whether it took effect is unknown" in said
    assert rec2["ambiguous"] == conv.ambiguous
    # And on the run's record: one operation_ambiguous for it.
    from harness.agents import sdk_stages
    from harness.models import Role

    # Minimal audit that collects recorded events.
    class Audit:
        # Starts with no events.
        def __init__(self):
            self.events = []

        # Appends ev.
        def record(self, ev):
            self.events.append(ev)

    audit = Audit()
    sdk_stages._context_record(audit, ticket_id="T-1", role=Role.BUILDER, builder_id="builder-a",
                               conv=conv, runtime=route.provider, model_ref=route.model,
                               supplied_chars=conv.supplied_chars)
    assert [(e.tool_call_id, e.resolution, e.agent) for e in audit.events
            if e.EVENT == "operation_ambiguous"] == [(amb["tool_call_id"], "told_agent", "builder-a")]


# Asserts that every request Kimi saw came from the pinned Kimi Code CLI (its OpenAI
# JavaScript client), not from the stand-in CLI.
def _pinned_cli_only(world) -> None:
    agents = {r["headers"].get("User-Agent", "") for r in world.chat_requests()}
    assert agents and all(a.startswith("OpenAI/JS") and "standin" not in a for a in agents), agents
