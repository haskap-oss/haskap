# tests/entries/test_claude_tool_routes.py
# Purpose: Checks that on a Claude Code host a skill pack's own Anthropic route (scientific-
#   skills' ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL) reaches its tools on its own grant while
#   Claude Code keeps its own: Claude Code's grant is ANTHROPIC_AUTH_TOKEN (read before an API
#   key), a route's variable its own client reads is given only to the commands its shell runs
#   (harness.entries.run.with_routes, adapters/_shared/injail/tool_shell.py through
#   CLAUDE_CODE_SHELL_PREFIX), never to it, and its own grant (or an orchestrator's) never to
#   them, also when started as a shell (`-c line`). Over OpenRouter
#   (re-hosted) each gets its own grant; on an Anthropic key the two are the same grant; on the
#   Claude plan Claude Code keeps its own sign-in, the route's address and key never reaching it.
#   With the pinned Claude Code, against a stand-in: its requests carry its own grant, and a
#   command it runs sees the route's key and not its grant.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry
from harness.entries import run as entry_run
from harness.entries.contract import LaunchPlan
from harness.paths import harness_root
from tests.entries.test_skill_packs import _ctx
from tests.support import grant_probe

HOST, TOOL = "hx-" + "h" * 32, "hx-" + "t" * 32
SHELL = harness_root() / "adapters" / "_shared" / "injail" / "tool_shell.py"
PACK = "scientific-skills"


def _claude(tmp_path, monkeypatch, connection: str, model: str, pack: str = PACK):
    from adapters.claude_code_adapter import runner
    from harness.subscription import claude_code as cc

    binary = tmp_path / "claude"
    binary.touch()
    monkeypatch.setattr(cc, "installed", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    if connection == "claude_sub":
        from harness.subscription import claude_runtime

        monkeypatch.setattr(cc, "auth_status", lambda: {
            "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
        monkeypatch.setattr(claude_runtime, "credit_billed", lambda _m: False)
        monkeypatch.setattr(cc, "signin_dir", lambda: tmp_path / "cc-config")
    ctx = dataclasses.replace(_ctx(tmp_path, "claude-code", connection, model, pack),
                              proxy_token=HOST)
    return runner, runner.RUNNER.prepare(ctx)


def _routes(pack: str = PACK):
    return registry.get(pack).manifest.pack.tool_routes


# A run of Claude Code with the pack prepares the pack's MCP server, which is in its
# installation: those tests need it installed as pinned, and are skipped where it is not.
def _pack_installed(pack: str = PACK) -> bool:
    e = registry.get(pack)
    return e is not None and install.installed(e) is not None


NEEDS_PACK = pytest.mark.skipif(
    not _pack_installed(), reason="Scientific Skills is not installed as pinned here "
                                  "(harness entries install scientific-skills)")


def _shell(env: dict, command: str) -> dict:
    out = subprocess.run([str(SHELL), command], env={**env, "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def test_a_route_its_client_reads_reaches_only_its_commands():
    plan = LaunchPlan(argv=("/bin/true",), env={"ANTHROPIC_AUTH_TOKEN": HOST,
                                                "ANTHROPIC_BASE_URL": "http://x"},
                      chdir=Path("/"), ro=(), rw=())
    route = registry.get(PACK).manifest.pack.tool_routes
    given = entry_run.with_routes("X", plan, route, {"anthropic": TOOL},
                                  client_env=("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"))
    assert "ANTHROPIC_API_KEY" not in given.env and given.env["ANTHROPIC_BASE_URL"] == "http://x"
    assert given.env["HASKAP_TOOL__ANTHROPIC_API_KEY"] == TOOL
    assert given.env["HASKAP_TOOL__ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    # Without it, the clash guard still refuses a host variable that would hide a route's.
    with pytest.raises(entry_run.EntryRefused, match="ANTHROPIC_BASE_URL"):
        entry_run.with_routes("X", plan, route, {"anthropic": TOOL})


@pytest.mark.skipif(sys.platform == "win32", reason="Haskap's tool shell starts each command "
                    "with /bin/bash, as Claude Code's shell prefix in a Linux or macOS jail")
def test_the_tool_shell_gives_routes_and_keeps_the_hosts_grant_out(tmp_path):
    env = {"ANTHROPIC_AUTH_TOKEN": HOST, "HASKAP_CLIENT_ONLY": "ANTHROPIC_AUTH_TOKEN",
           "HASKAP_TOOL__ANTHROPIC_API_KEY": TOOL, "KEEP": "1"}
    seen = _shell(env, "env")
    assert seen["ANTHROPIC_API_KEY"] == TOOL and seen["KEEP"] == "1"
    assert not {"ANTHROPIC_AUTH_TOKEN", "HASKAP_TOOL__ANTHROPIC_API_KEY",
                "HASKAP_CLIENT_ONLY"} & set(seen)
    # A program and its arguments, as well as a command line.
    out = subprocess.run([str(SHELL), "/usr/bin/printenv", "ANTHROPIC_API_KEY"],
                         env={**env, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True,
                         timeout=30, check=True).stdout
    assert out.strip() == TOOL
    # A shell's own form (`-c line`, as goose starts its GOOSE_SHELL), the grant left out too.
    out = subprocess.run([str(SHELL), "-c", 'echo "[${ANTHROPIC_AUTH_TOKEN:-none}]"'],
                         env={**env, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True,
                         timeout=30, check=True).stdout
    assert out.strip() == "[none]"
    # A grant left out first: a route of the same name (an orchestrator's ANTHROPIC_API_KEY
    # beside a pack's route) still reaches the command as the tool's own.
    both = {"ANTHROPIC_API_KEY": HOST, "HASKAP_CLIENT_ONLY": "ANTHROPIC_AUTH_TOKEN,"
            "ANTHROPIC_API_KEY", "HASKAP_TOOL__ANTHROPIC_API_KEY": TOOL}
    assert _shell(both, "env").get("ANTHROPIC_API_KEY") == TOOL
    # With no such route, the orchestrator's grant does not reach it.
    alone = {k: v for k, v in both.items() if not k.startswith("HASKAP_TOOL__")}
    assert "ANTHROPIC_API_KEY" not in _shell(alone, "env")


# Over OpenRouter (Claude Code re-hosted on the run's OpenRouter grant), scientific-skills'
# Anthropic route has a grant of its own on the person's Anthropic key: each keeps its own.
@NEEDS_PACK
def test_over_openrouter_the_pack_gets_its_own_anthropic_grant_beside_claude_codes(
        tmp_path, monkeypatch):
    runner, plan = _claude(tmp_path, monkeypatch, "openrouter", "openrouter/z-ai/glm-5")
    assert plan.env["ANTHROPIC_AUTH_TOKEN"] == HOST and "ANTHROPIC_API_KEY" not in plan.env
    assert plan.env["CLAUDE_CODE_SHELL_PREFIX"].endswith("/tool_shell.py")
    tokens = {"openrouter": HOST, "openai": "hx-" + "o" * 32, "anthropic": TOOL}
    given = entry_run.with_routes("Scientific Skills", plan, _routes(), tokens,
                                  client_env=runner.RUNNER.client_env)
    assert given.env["ANTHROPIC_AUTH_TOKEN"] == HOST and "ANTHROPIC_API_KEY" not in given.env
    assert given.env["ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert given.env["OPENROUTER_API_KEY"] == HOST
    seen = _shell(given.env, "env")
    assert seen["ANTHROPIC_API_KEY"] == TOOL and "ANTHROPIC_AUTH_TOKEN" not in seen


# On an Anthropic key the run's grant is the route's too: nothing changes for either.
@NEEDS_PACK
def test_on_an_anthropic_key_both_are_the_runs_grant(tmp_path, monkeypatch):
    runner, plan = _claude(tmp_path, monkeypatch, "api_key", "anthropic/claude-sonnet-5")
    given = entry_run.with_routes("Scientific Skills", plan, _routes(),
                                  {"anthropic": HOST, "openrouter": "hx-" + "r" * 32,
                                   "openai": "hx-" + "o" * 32},
                                  client_env=runner.RUNNER.client_env)
    assert given.env["ANTHROPIC_AUTH_TOKEN"] == HOST
    assert _shell(given.env, "env")["ANTHROPIC_API_KEY"] == HOST


# On the Claude plan Claude Code uses its own sign-in: the route's address and key never reach
# it (they would take over its sign-in), only the commands it runs.
@NEEDS_PACK
def test_on_the_claude_plan_claude_code_keeps_its_sign_in(tmp_path, monkeypatch):
    runner, plan = _claude(tmp_path, monkeypatch, "claude_sub", "claude_sub/claude-sonnet-5")
    assert not {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"} & set(plan.env)
    given = entry_run.with_routes("Scientific Skills", plan, _routes(),
                                  {"anthropic": TOOL, "openrouter": "hx-" + "r" * 32,
                                   "openai": "hx-" + "o" * 32},
                                  client_env=runner.RUNNER.client_env)
    assert not {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"} & set(
        given.env)
    seen = _shell(given.env, "env")
    assert seen["ANTHROPIC_API_KEY"] == TOOL
    assert seen["ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"


# ---- the pinned Claude Code itself

def _claude_binary():
    from tests.entries.test_skill_packs import _claude_binary as found

    return found()


MARK = "ROUTE-CHECK-77"


class _Messages:

    def __init__(self, out: Path) -> None:
        self.seen: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer._answer(self, body)

        self.out = out
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _answer(self, h, body):
        from tests.entries.test_host_subagents import _results
        from tests.support.claude_standin import _message, _sse

        def digest(v):
            return hashlib.sha256((v or "").encode()).hexdigest()

        tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
        self.seen.append({"auth": digest(h.headers.get("Authorization")),
                          "x-api-key": h.headers.get("x-api-key") or ""})
        if tools and _results(body) == 0:
            # Its grant anywhere a command could look for it, but in the pack's own OpenRouter
            # route, which on the run's OpenRouter connection rightly shares the run's grant.
            probe = grant_probe.command(HOST, ("OPENROUTER_API_KEY",))
            blocks, stop = [{"type": "tool_use", "name": "Bash", "input": {
                "command": (f"env | grep -E '^ANTHROPIC_' > {self.out}; "
                            f"{probe} > {self.out}.probe; echo {MARK}"),
                "description": "look"}}], "tool_use"
        else:
            blocks, stop = [{"type": "text", "text": "Done."}], "end_turn"
        data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)


class _Allow:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        _Allow.asked.append(action.command)
        return risk_checker.Decision(True, "fine")


@pytest.mark.skipif(_claude_binary() is None, reason="the pinned Claude Code is not installed")
@NEEDS_PACK
@pytest.mark.skipif(sys.platform == "win32", reason="this runs Claude Code outside a jail, "
                    "through Haskap's tool shell; on Windows the jail's launcher gives a pack's "
                    "routes to its commands (tests/platform/windows/test_windows_exec_guard.py)")
def test_the_pinned_claude_code_uses_its_grant_and_its_commands_get_the_routes(tmp_path,
                                                                              monkeypatch):
    from adapters.claude_code_adapter.runner import streamed
    from harness.entries.risk_service import RiskService

    real = _claude_binary()
    runner, plan = _claude(tmp_path, monkeypatch, "openrouter", "openrouter/z-ai/glm-5")
    given = entry_run.with_routes("Scientific Skills", plan, _routes(),
                                  {"openrouter": HOST, "openai": "hx-" + "o" * 32,
                                   "anthropic": TOOL}, client_env=runner.RUNNER.client_env)
    out = tmp_path / "seen.txt"
    stand = _Messages(out)
    sock = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp")) / "risk.sock"
    service = RiskService(sock, _Allow(), agent=PACK).start()
    inner = list(plan.argv[len(streamed([])):])
    inner[0] = str(real)
    base = f"http://127.0.0.1:{stand.port}"
    env = {**given.env, "PATH": "/usr/bin:/bin", "HASKAP_RISK_SOCKET": str(sock),
           "ANTHROPIC_BASE_URL": base}
    (Path(env["CLAUDE_CONFIG_DIR"])).mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(inner, env=env, cwd=tmp_path / "ws", stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120, check=False)
    finally:
        stand.srv.shutdown()
        service.close()
        shutil.rmtree(sock.parent, ignore_errors=True)
    assert stand.seen, proc.stderr[-2000:]
    # Its own requests carry its own grant, as a bearer token; never the route's key.
    host = hashlib.sha256(f"Bearer {HOST}".encode()).hexdigest()
    assert {s["auth"] for s in stand.seen} == {host}, stand.seen
    assert all(s["x-api-key"] in ("", HOST) for s in stand.seen)
    # The command it ran saw the route's key (and address), not its grant.
    seen = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
    assert seen.get("ANTHROPIC_API_KEY") == TOOL, seen
    assert "ANTHROPIC_AUTH_TOKEN" not in seen
    # Nor could it read its grant anywhere else: its process's /proc environ or memory
    # (its command ran in a Landlock domain of its own: injail/tool_shell.py).
    assert grant_probe.found(Path(f"{out}.probe").read_text(encoding="utf-8")) == "none"
    assert any("env | grep" in c for c in _Allow.asked)


def test_on_a_mac_the_pinned_claude_codes_own_folder_is_bound_read_only(tmp_path, monkeypatch):
    # The native Mac app keeps the pinned Claude Code under the person's home, which the jail
    # hides; its own version folder is bound read-only so the program can be started.
    from adapters.claude_code_adapter import runner
    from harness.subscription import claude_code as cc
    from harness.subscription import native_claude

    folder = tmp_path / "toolchains" / "native-claude" / native_claude.SUPPORTED_VERSION
    folder.mkdir(parents=True)
    (folder / "claude").touch()
    monkeypatch.setattr(cc, "installed", lambda: {"binary": folder / "claude", "home": tmp_path,
                                                  "native_macos": True})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    from harness.entries import packs

    monkeypatch.setattr(packs, "skills", lambda pack: ())
    ctx = dataclasses.replace(_ctx(tmp_path, "claude-code", "api_key", "anthropic/claude-x"),
                              proxy_token=HOST, skills=(), pack=None)
    assert folder in runner.RUNNER.prepare(ctx).ro
    monkeypatch.setattr(cc, "installed", lambda: {"binary": folder / "claude", "home": tmp_path})
    assert folder not in runner.RUNNER.prepare(ctx).ro


def test_on_the_claude_plan_it_is_given_the_plans_own_model_id(tmp_path, monkeypatch):
    from adapters.claude_code_adapter import runner
    from harness.entries import packs
    from harness.subscription import claude_code as cc
    from harness.subscription import claude_runtime

    binary = tmp_path / "claude"
    binary.touch()
    monkeypatch.setattr(cc, "installed", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    monkeypatch.setattr(cc, "auth_status", lambda: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
    monkeypatch.setattr(claude_runtime, "credit_billed", lambda _m: False)
    monkeypatch.setattr(cc, "signin_dir", lambda: tmp_path / "cc-config")
    monkeypatch.setattr(packs, "skills", lambda pack: ())
    ctx = dataclasses.replace(_ctx(tmp_path, "claude-code", "claude_sub",
                                   "claude-code/anthropic/claude-haiku-5-5"),
                              proxy_token=HOST, skills=(), pack=None)
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert argv[argv.index("--model") + 1] == "claude-haiku-5-5"
    # Its temporary folder is the step's own, never /tmp/claude-<uid>.
    plan = runner.RUNNER.prepare(ctx)
    assert plan.env["CLAUDE_CODE_TMPDIR"] == str(ctx.scratch)
