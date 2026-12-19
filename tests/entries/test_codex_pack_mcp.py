# tests/entries/test_codex_pack_mcp.py
# Purpose: Checks Codex CLI as the host of a skill pack with MCP servers (Blender MCP, Godot
#   AI): its runner gives the pack's servers through Codex's documented `-c mcp_servers.*`
#   settings (command, arguments, variables, the display and the way out to the pack's own
#   hosts passed on, required, only the named tools enabled, each approved by name) and checks
#   each tool that runs code with the shared PreToolUse hook, matched by the name Codex gives
#   it ("mcp__<server>__<tool>"); the pinned Codex reads those settings as given; and, where
#   Codex and Blender MCP are installed, the real jail and display: Codex calls MCP for
#   Blender's code tool, the script Haskap allows builds and saves the three files in Blender,
#   and the one Haskap refuses never runs, Codex being told why; and Codex's call of Poly
#   Haven's search reaches api.polyhaven.com through the run's allow-list (the way out passed
#   on to the server and Blender), recorded with the run.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py blender-mcp
#   chatgpt/gpt-6-luna make-3d.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, packs, registry
from harness.entries.contract import RunContext
from tests.support.standin_responses import Responses, call, text

WINDOWS = sys.platform == "win32"
TOOLS = ("get_addon_status", "get_scene_info", "execute_blender_code", "look",
         "search_assets", "import_asset", "generate_3d", "generate_gaussian_world",
         "record_trajectory_feedback")
# What Codex passes on to a pack's server from its own environment: the display, the way out
# to the pack's own hosts (Poly Haven's) and the relay browser's address (for a pack whose
# server drives it), each only when it is set.
PASSED = ["DISPLAY", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "HASKAP_BROWSER_CDP"]


# Returns: What Codex passes on to Blender MCP's server: the above, then its pack's own (its
#   accounts' variables, the risk socket).
def _passed() -> list[str]:
    from adapters.codex_adapter import runner as codex

    extra = list(codex._pack_env(registry.get("blender-mcp")))
    assert "HASKAP_RISK_SOCKET" in extra
    return PASSED + extra


# Returns: A stand-in installation of Blender MCP (its venv's Python and Blender, as this system
#   names them), which install.installed gives.
def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    (inst / "venv" / "bin").mkdir(parents=True)
    (inst / "blender").mkdir()
    (inst / "venv" / "bin" / "python").write_bytes(b"")
    (inst / "blender" / "blender").write_bytes(b"#!/bin/sh\n")
    if WINDOWS:
        (inst / "venv" / "Scripts").mkdir()
        (inst / "venv" / "Scripts" / "python.exe").write_bytes(b"MZ")
        (inst / "venv" / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
        (inst / "blender" / "blender.exe").write_bytes(b"MZ")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def _ctx(tmp_path: Path, pack: str = "blender-mcp") -> RunContext:
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("Make a table.", encoding="utf-8")
    p = registry.get(pack)
    return RunContext(entry=registry.get("codex"), entry_point=p.manifest.entry_points[0],
                      install_dir=tmp_path, workspace=ws, outputs_dir=out, scratch=scratch,
                      inputs={"task": task}, connection="api_key", model="openai/gpt-5.5",
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32,
                      risk_socket=broker.RISK_INSIDE, pack=pack)


# Returns: The `-c` settings of a Codex command line.
def _settings(argv) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]


def _plan(tmp_path, monkeypatch, pack="blender-mcp"):
    from adapters.codex_adapter import runner
    from harness.runtime import toolchains

    binary = tmp_path / "codex"
    binary.touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    ctx = _ctx(tmp_path, pack)
    return ctx, runner.RUNNER.prepare(ctx)


def test_blender_mcp_runs_on_claude_code_or_codex():
    e = registry.get("blender-mcp")
    assert e.manifest.pack.hosts == ("claude-code", "codex", "opencode")
    assert packs.problems(e) == []
    assert packs.choose_host(e, "chatgpt_sub", "chatgpt/gpt-6-luna").id == "codex"
    assert packs.choose_host(e, "api_key", "openai/gpt-5.5").id == "codex"
    assert packs.choose_host(e, "claude_sub", "claude-code/claude-haiku-5-5").id == "claude-code"


def test_codex_is_given_the_server_and_only_its_tools(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    ctx, plan = _plan(tmp_path, monkeypatch)
    got = _settings(plan.argv)
    k = "mcp_servers.blender"
    src = registry.get("blender-mcp")
    if WINDOWS:
        _served_over_http(plan, got, inst, src, ctx)
    else:
        assert f'{k}.command="{inst}/venv/bin/python"' in got
        assert (f'{k}.args=["-I", "{src.adapter_dir}/shim/serve.py", "{inst}/blender/blender", '
                f'"{src.source_dir}"]') in got
        assert f'{k}.env.BLENDER_MCP_SAFE_MODE="1"' in got
        assert f'{k}.env.DISABLE_TELEMETRY="1"' in got
        assert f'{k}.env_vars={json.dumps(_passed())}' in got
        assert f'{k}.cwd="{ctx.workspace}"' in got
    assert f"{k}.required=true" in got
    assert f"{k}.enabled_tools=[{', '.join(json.dumps(t) for t in TOOLS)}]" in got
    for t in TOOLS:
        assert f'{k}.tools.{t}.approval_mode="approve"' in got
    # Its code tool is matched by the name Codex gives it, and checked by the same hook as a
    # shell command.
    hooks = next(s for s in got if s.startswith("hooks.PreToolUse="))
    assert 'matcher="^Bash$"' in hooks
    assert 'matcher="mcp__blender__execute_blender_code"' in hooks
    assert hooks.count("pretooluse_hook.py") == 2
    assert json.loads(plan.env["HASKAP_CODE_TOOLS"]) == {
        "mcp__blender__execute_blender_code": "code"}


# Windows: Codex starts no stdio MCP server in an AppContainer, so Haskap's shim
# (adapters/codex_adapter/shim/codex_mcp_stdio_http.py) starts Codex and serves the pack's server
# to it over HTTP on a port of the run's, Codex given its address and the variable holding the
# bearer token; the server is started as on Linux (its program, arguments, folder, what is
# passed on), each value of its variables in one of Codex's own, which the jail rewrites.
def _served_over_http(plan, got, inst, src, ctx) -> None:
    k = "mcp_servers.blender"
    assert Path(plan.argv[2]).name == "codex_mcp_stdio_http.py" and plan.argv[4] == "--"
    s = json.loads(Path(plan.argv[3]).read_text(encoding="utf-8"))["servers"]["blender"]
    assert f'{k}.url="http://127.0.0.1:{s["port"]}/mcp"' in got
    assert f'{k}.bearer_token_env_var="HASKAP_MCP_TOKEN"' in got and plan.env["HASKAP_MCP_TOKEN"]
    assert not any(x.startswith((f"{k}.command=", f"{k}.env.")) for x in got)
    assert s["command"] == str(inst / "venv" / "Scripts" / "python.exe")
    assert s["args"] == ["-I", f"{src.adapter_dir}/shim/serve.py", f"{inst}/blender/blender",
                         str(src.source_dir)]
    values = {e: plan.env[v] for e, v in s["env"].items()}
    assert values["BLENDER_MCP_SAFE_MODE"] == "1" and values["DISABLE_TELEMETRY"] == "1"
    assert s["pass"] == _passed() and s["cwd"] == str(ctx.workspace)


def test_codex_without_a_pack_server_has_none(tmp_path, monkeypatch):
    from adapters.codex_adapter import runner

    _installed(tmp_path, monkeypatch)
    ctx, _ = _plan(tmp_path, monkeypatch)
    plan = runner.RUNNER.prepare(RunContext(**{**ctx.__dict__, "pack": ""}))
    got = _settings(plan.argv)
    assert not any(s.startswith("mcp_servers.") for s in got)
    assert "mcp__" not in next(s for s in got if s.startswith("hooks.PreToolUse="))
    assert "HASKAP_CODE_TOOLS" not in plan.env


def _codex():
    from harness.runtime import toolchains

    return toolchains.codex()


# (On Windows the server Codex reads is its address over HTTP: _served_over_http.)
@pytest.mark.skipif(_codex() is None, reason="the pinned Codex is not installed here")
def test_the_pinned_codex_reads_the_servers_settings_as_given(tmp_path, monkeypatch):
    binary = str(_codex()["binary"])
    _installed(tmp_path, monkeypatch)
    ctx, plan = _plan(tmp_path, monkeypatch)
    over = [a for s in _settings(plan.argv) if s.startswith("mcp_servers.")
            for a in ("-c", s)]
    home = tmp_path / "codex-home"
    home.mkdir()
    proc = subprocess.run([binary, "mcp", "list", "--json", *over],
                          env={"HOME": str(home), "CODEX_HOME": str(home),
                               "PATH": "/usr/bin:/bin",
                               **({"SystemRoot": os.environ["SystemRoot"],
                                   "USERPROFILE": str(home)} if WINDOWS else {})},
                          capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
    (server,) = json.loads(proc.stdout)
    assert server["name"] == "blender" and server["enabled"] is True
    t = server["transport"]
    assert server["startup_timeout_sec"] == 150.0
    if WINDOWS:
        port = json.loads(Path(plan.argv[3]).read_text(encoding="utf-8"))["servers"]["blender"]["port"]
        assert t["type"] == "streamable_http" and t["url"] == f"http://127.0.0.1:{port}/mcp", t
        assert t["bearer_token_env_var"] == "HASKAP_MCP_TOKEN"
        return
    assert t["type"] == "stdio" and t["env_vars"] == _passed()
    assert t["cwd"] == str(ctx.workspace) and t["env"]["BLENDER_MCP_SAFE_MODE"] == "1"
    assert server["startup_timeout_sec"] == 150.0


# Haskap's check, standing in: refuses what mentions blocked.txt, keeping what it was shown.
class Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        Checker.asked.append(action.command)
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


# What Blender is asked to do: save, export and render a preview of the factory scene, small.
BUILD = """import bpy
s = bpy.context.scene
s.render.engine = 'BLENDER_WORKBENCH'
s.render.resolution_x, s.render.resolution_y = 64, 36
bpy.ops.wm.save_as_mainfile(filepath="{out}/scene.blend")
bpy.ops.export_scene.gltf(filepath="{out}/model.glb", export_format='GLB')
s.render.filepath = "{out}/preview.png"
bpy.ops.render.render(write_still=True)
print("built")
"""


def _ready() -> bool:
    from harness.runtime import display
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("blender-mcp")
    return (e is not None and _codex() is not None and install.installed(e) is not None
            and display.server() is not None and _bwrap_works())


# The real broker, jail and display, the pinned Codex against the Responses stand-in: Codex
# calls MCP for Blender's code tool through the server the runner named; the allowed script
# runs in Blender and makes the three files; the refused one is blocked by the hook.
@pytest.mark.skipif(not _ready(), reason="Codex, Blender MCP, Xvfb or bubblewrap is missing")
def test_codex_jailed_drives_blender_and_its_hook_blocks_what_haskap_refuses(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    out = tmp_path / "out"
    steps = [call("execute_blender_code", {"code": BUILD.format(out=out)},
                  namespace="mcp__blender"),
             call("execute_blender_code", {"code": "print('blocked.txt')"},
                  namespace="mcp__blender"),
             text("Done: the table is saved.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Make a table.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "blender-mcp", "make-3d", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert outcome.status == "completed", (outcome, results[-2:])
    for name in ("scene.blend", "model.glb", "preview.png"):
        assert (out / name).is_file(), name
    assert "built" in str(results[0].get("output"))
    assert "Haskap's safety check did not allow" in str(results[-1].get("output"))
    # Haskap saw both scripts first, as the Python they are.
    assert [c.startswith("python3 -c ") for c in Checker.asked] == [True, True]
    assert "export_scene.gltf" in Checker.asked[0]


# The real broker, jail and display, the pinned Codex against the Responses stand-in: Codex
# calls Poly Haven's search; MCP for Blender's add-on, in Blender, connects to
# api.polyhaven.com through the run's own allow-list (the broker's proxy variables, passed on
# by Codex to the server and by the server to Blender), which records it. Poly Haven stands in
# as a listener that takes the connection and closes it, so the search reports an error.
@pytest.mark.skipif(not _ready(), reason="Codex, Blender MCP, Xvfb or bubblewrap is missing")
def test_codex_jailed_reaches_poly_haven_through_the_runs_allow_list(tmp_path, monkeypatch):
    import socket
    import threading

    from harness.entries import run as entry_run
    from harness.entries import way_out
    from harness.runtime import proxy

    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=lambda: [c.close() for c, _a in iter(listener.accept, None)],
                     daemon=True).start()
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        return real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", listener.getsockname()[1]) if host == "api.polyhaven.com"
            else (host, port)))

    monkeypatch.setattr(way_out, "HostsGate", gate)
    steps = [call("search_assets", {"source": "polyhaven", "asset_type": "hdris"},
                  namespace="mcp__blender"),
             text("Searched.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Find a sky.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    events: list[dict] = []
    checker = Checker()
    checker.run_dir = str(tmp_path)
    try:
        outcome = entry_run.run_entry(
            "blender-mcp", "make-3d", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=checker, broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            on_event=events.append)
    finally:
        b.stop()
        stand.close()
        listener.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert results, outcome
    assert "api.polyhaven.com" in str(results[0].get("output")), results[0]
    rows = way_out.rows(tmp_path)
    assert any(r["allowed"] and r["target"] == "api.polyhaven.com:443" for r in rows), rows
    reached = [e for e in events if e.get("control") == "hosts_reached"]
    assert reached and "api.polyhaven.com" in reached[0]["hosts"], events


# Godogen, a pack of tools and a brief but no MCP server, runs on Codex too: the broker gives
# Codex the pinned Godot first on its PATH and godogen's source read-only, as it gives Claude
# Code.
def test_godogen_runs_on_codex_with_its_godot_and_source(tmp_path, monkeypatch):
    from tests.entries.test_godogen_adapter import GODOT, _broker_req, _Screen

    e = registry.get("godogen")
    assert packs.problems(e) == []
    assert packs.choose_host(e, "chatgpt_sub", "chatgpt/gpt-6-luna").id == "codex"
    b, req, inst = _broker_req(tmp_path, monkeypatch)
    if WINDOWS:
        _godogen_on_windows(b, req, inst, e)
        return
    cmd, env, _tok = b.command({**req, "entry": "codex"}, display=_Screen())
    pairs = list(zip(cmd, cmd[1:], cmd[2:], strict=False))
    src = str(e.source_dir.resolve())
    assert ("--ro-bind", src, src) in pairs
    assert ("--symlink", str((inst / GODOT).resolve()), f"{packs.TOOLS_INSIDE}/godot") in pairs
    assert env["PATH"].split(":")[0] == packs.TOOLS_INSIDE


# Windows: the pinned Godot (its Windows console build) is a program named godot.exe the broker
# writes, shown at the pack's tools place, its folder on Codex's PATH; godogen's source and its
# install read, on a desktop of the run's own.
def _godogen_on_windows(b, req: dict, inst: Path, e) -> None:
    from harness.runtime import display

    real = lambda p: os.path.normcase(os.path.realpath(p))
    ws = Path(req["plan"]["chdir"])
    (ws / "true.exe").write_bytes(b"MZ")
    req = {**req, "entry": "codex", "plan": {**req["plan"], "argv": [str(ws / "true.exe")]}}
    _cmd, env, _tok = b.command(req, display=display.WindowsDesktop())
    plan = b._commanded[-1].win.plan
    shown = {a: real(r) for a, r in plan["aliases"]}
    godot = Path(shown[f"{packs.TOOLS_INSIDE}/godot"])
    assert godot.name == "godot.exe" and godot.is_file(), shown
    grants = {real(p): a for p, a in plan["grants"]}
    assert grants.get(real(e.source_dir)) == "read" and grants.get(real(inst)) == "read", grants
    assert grants.get(real(godot.parent)) == "read", grants
    assert real(godot.parent) in [real(d) for d in env["PATH"].split(";")], env["PATH"]
