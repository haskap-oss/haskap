# tests/entries/test_godot_ai_adapter.py
# Purpose: Checks the Godot AI entry ("Build Godot scenes in a live editor"): a skill pack that
#   gives its host agent (Claude Code or Codex) a pinned Godot editor with Godot AI's plugin,
#   server and stdio bridge. Its manifest and pinned source (v4.4.1, unchanged, MIT, its
#   controls its hosts'); Godot pinned to godogen's 4.7.2 download; the server's hash-locked
#   environment holding exactly the versions the server demands; the server named to each
#   host with every tool, its telemetry off, and the tools that write
#   scripts or files or run code (game evaluation, other add-ons' tools) checked first by
#   Haskap's hook as GDScript; the shim's project preparation (the
#   plugin copied, enabled, a project written when there is none) and its private
#   capability folders; the brief filled in; the broker binding what the server runs from;
#   and, where it is installed, the real jail and display: the editor adopts the server and
#   the bridge answers the MCP handshake, builds a scene and saves a rendered picture; and
#   runs a res://tests suite with Godot AI's own test runner, lists other add-ons' tools,
#   evaluates GDScript in the running game and reloads its plugin.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py godot-ai
#   claude-code/<model> build-scene.

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, packs, registry
from harness.runtime import winsock_unix
from tests.entries.test_blender_mcp_adapter import _hook, _Risk
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
GODOT = "bin/Godot_v4.7.2-stable_linux.x86_64"
ARM_GODOT = "bin/Godot_v4.7.2-stable_linux.arm64"
WIN_GODOT = "bin/Godot_v4.7.2-stable_win64.exe"
# How many times longer the real jail may take on Windows: each launch there sets access lists
# on what it is given, waiting its turn with every other launch on this PC.
SLOW = 4 if sys.platform == "win32" else 1
CODE_TOOLS = {"script_create": "content", "script_patch": "new_text",
              "filesystem_manage": "params", "batch_execute": "commands",
              "editor_manage": "params", "custom_manage": "params"}
CHECKED = {t: {"arg": a, "language": "gdscript"} for t, a in CODE_TOOLS.items()}
# Offered since the full-functionality work: its test runner, the editor's own tools (game
# evaluation among them), other add-ons' tools, plugin reload and the session list.
RESTORED = ("test_run", "test_manage", "editor_manage", "custom_manage",
            "editor_reload_plugin", "session_manage")


def _entry() -> registry.Entry:
    e = registry.get("godot-ai")
    assert e is not None, "godot-ai is not listed in adapters/index.yaml"
    return e


def _shim():
    path = HERE / "adapters" / "godot_ai_adapter" / "shim" / "serve.py"
    spec = importlib.util.spec_from_file_location("haskap_test_godot_ai_shim", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_godot_ai_is_a_sound_pack_on_claude_code_or_codex():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.outcome == "Build Godot scenes in a live editor"
    assert m.upstream.repo == "https://github.com/hi-godot/godot-ai"
    assert (m.upstream.tag, m.upstream.commit) == (
        "v4.4.1", "643c64f3edf984a9668b3043f4d20ebb2bbec6b6")
    assert m.upstream.licence == "MIT"
    for f in m.upstream.licence_files:
        assert "MIT License" in (e.source_dir / f).read_text(encoding="utf-8"), f
    assert_source(e)
    for f in ("plugin/addons/godot_ai/plugin.cfg", "src/godot_ai/attach/main.py",
              "pyproject.toml"):
        assert (e.source_dir / f).is_file(), f
    assert 'version="4.4.1"' in (e.source_dir / "plugin/addons/godot_ai/plugin.cfg").read_text(encoding="utf-8")
    assert m.pack.hosts == ("claude-code", "codex", "opencode") and packs.problems(e) == []
    for host in m.pack.hosts:
        assert m.controls == registry.get(host).manifest.controls
    assert m.risk.tier == "R1" == m.pack.tier
    assert m.sandbox.needs == ("display",)
    outputs = {o.name: (o.kind, o.glob) for o in m.entry_points[0].outputs}
    assert outputs == {"project": ("files", ""), "screenshot": ("image", "screenshot.png")}
    assert packs.choose_host(e, "claude_sub", "claude-code/claude-haiku-5-5").id == "claude-code"
    assert packs.choose_host(e, "chatgpt_sub", "chatgpt/gpt-6-luna").id == "codex"


def test_its_godot_is_godogens_pinned_472_build():
    i = _entry().manifest.install
    g = registry.get("godogen").manifest.install
    assert i.release["linux-x64"] == g.release["linux-x64"]
    assert i.program == GODOT and _entry().manifest.pack.platform_tools == {
        "linux-x64": {"godot": GODOT}, "linux-arm64": {"godot": ARM_GODOT},
        "windows-x64": {"godot": WIN_GODOT}}
    arm = i.release["linux-arm64"]
    assert arm.url.endswith("/4.7.2-stable/Godot_v4.7.2-stable_linux.arm64.zip")
    # On Windows, Godot's own Windows build of the same release.
    win = i.release["windows-x64"]
    assert win.url.endswith("/4.7.2-stable/Godot_v4.7.2-stable_win64.exe.zip")
    assert i.programs == {"linux-arm64": ARM_GODOT, "windows-x64": WIN_GODOT}
    assert (i.lockfile, i.python, i.source_use) == ("requirements.lock", "3.12", "path")


# On Windows a jail finds a pack tool by its file's name in its own folder (no link to its
# command name, as on Linux): the installation gives Godot's .exe its command name beside it,
# with the DLLs it loads from there, as a copy (a hard link's access list would be shared).
def test_its_windows_godot_is_given_its_command_name_beside_it(tmp_path):
    e = _entry()
    exe = tmp_path / WIN_GODOT
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ godot")
    install._windows_command_names(e, tmp_path, "windows-x64")
    alias = exe.with_name("godot.exe")
    assert alias.read_bytes() == b"MZ godot"
    alias.write_bytes(b"MZ kept")
    exe.write_bytes(b"MZ newer")
    install._windows_command_names(e, tmp_path, "windows-x64")      # never overwritten
    assert alias.read_bytes() == b"MZ kept" and exe.read_bytes() == b"MZ newer"
    assert not alias.samefile(exe)
    # Linux's tool is a link to its command name inside the jail: nothing is copied for it.
    linux = tmp_path / "linux"
    (linux / GODOT).parent.mkdir(parents=True)
    (linux / GODOT).write_bytes(b"\x7fELF")
    install._windows_command_names(e, linux, "linux-x64")
    assert sorted(p.name for p in (linux / GODOT).parent.iterdir()) == [Path(GODOT).name]


def test_its_server_environment_is_hash_locked_at_the_versions_it_demands():
    text = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    reqs = [r for r in text.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    pinned = {r.split("==")[0].strip(): r.split("==")[1].split()[0] for r in reqs}
    # The server refuses to start on any other version of these (runtime_dependencies.py).
    src = (_entry().source_dir / "src/godot_ai/runtime_dependencies.py").read_text(encoding="utf-8")
    demanded = dict(re.findall(r'"([a-z0-9-]+)": "([0-9.]+)"', src))
    assert demanded and all(pinned.get(k) == v for k, v in demanded.items()), demanded
    # Resolved no newer than the release's own dependency cutoff.
    assert "--exclude-newer 2026-11-03T00:46:44Z" in text
    assert 'dependency_cutoff="2026-11-03T00:46:44Z"' in (
        _entry().source_dir / "plugin/addons/godot_ai/plugin.cfg").read_text(encoding="utf-8")


def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    python = install.venv_python(inst / "venv")
    python.parent.mkdir(parents=True)
    (inst / "bin").mkdir()
    python.write_bytes(b"")
    (inst / (WIN_GODOT if sys.platform == "win32" else GODOT)).write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


# Its server is told of Linux x86-64's build by its manifest: where another is installed, it starts
# that one (Linux arm64's build, or Windows' under the tool's name beside it).
@pytest.mark.parametrize("platform,there", [("linux", GODOT), ("linux", ARM_GODOT),
                                            ("win32", "bin/godot.exe")])
def test_its_server_starts_the_editor_installed_here(platform, there, tmp_path, monkeypatch):
    shim = _shim()
    (tmp_path / "bin").mkdir()
    (tmp_path / there).write_bytes(b"editor")
    monkeypatch.setattr(shim.sys, "platform", platform)
    assert Path(shim.editor_here(str(tmp_path / GODOT))) == tmp_path / there


def test_its_server_is_named_with_only_its_offered_tools_and_no_telemetry(tmp_path,
                                                                         monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    e = _entry()
    servers = packs.mcp_servers(e)
    # (Its second one, for the person's own computer: test_godot_ai_setup.py.)
    assert sorted(servers) == ["godot", "godot-setup"]
    srv = servers["godot"]
    assert srv["command"] == str(install.venv_python(inst / "venv"))
    assert srv["args"] == ["-I", f"{e.adapter_dir}/shim/serve.py", f"{inst}/{GODOT}",
                           str(e.source_dir)]
    assert srv["env"] == {"GODOT_AI_DISABLE_TELEMETRY": "true", "DISABLE_TELEMETRY": "true",
                          "FASTMCP_CHECK_FOR_UPDATES": "off"}
    assert set(RESTORED) <= set(srv["tools"]) and "client_manage" not in srv["tools"]
    assert {"editor_state", "node_create", "scene_save", "editor_screenshot"} <= set(srv["tools"])
    assert srv["code_tools"] == CHECKED


def test_claude_code_checks_its_script_writes_with_the_hook(tmp_path, monkeypatch):
    from tests.entries.test_blender_mcp_adapter import _claude_runner_module

    _installed(tmp_path, monkeypatch)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, code = _claude_runner_module()._pack_mcp(
        SimpleNamespace(pack="godot-ai", scratch=tmp_path), settings, "HOOK")
    assert "mcp__godot__editor_state" in args and "mcp__godot-setup__client_manage" in args
    assert code == {f"mcp__godot__{t}": spec for t, spec in CHECKED.items()}
    assert set(settings["hooks"]["PreToolUse"][-1]["matcher"].split("|")) == set(code)


def test_codex_checks_its_script_writes_with_the_hook(tmp_path, monkeypatch):
    from tests.entries.test_codex_pack_mcp import _plan, _settings

    _installed(tmp_path, monkeypatch)
    _ctx, plan = _plan(tmp_path, monkeypatch, "godot-ai")
    got = _settings(plan.argv)
    if sys.platform == "win32":
        # Served over HTTP in its sandbox (Codex starts no stdio server in an AppContainer):
        # its variable's value in one of Codex's own, named in the servers' file.
        spec = json.loads(next(_ctx.scratch.rglob("servers.json")).read_text(encoding="utf-8"))
        named = spec["servers"]["godot"]["env"]["GODOT_AI_DISABLE_TELEMETRY"]
        assert plan.env[named] == "true"
    else:
        assert 'mcp_servers.godot.env.GODOT_AI_DISABLE_TELEMETRY="true"' in got
    enabled = next(s for s in got if s.startswith("mcp_servers.godot.enabled_tools="))
    assert '"editor_state"' in enabled and '"client_manage"' not in enabled
    hooks = next(s for s in got if s.startswith("hooks.PreToolUse="))
    assert ("mcp__godot__batch_execute|mcp__godot__custom_manage|"
            "mcp__godot__editor_manage|mcp__godot__filesystem_manage|") in hooks
    assert json.loads(plan.env["HASKAP_CODE_TOOLS"])["mcp__godot__script_create"] == {
        "arg": "content", "language": "gdscript"}


@pytest.mark.parametrize("allowed,code", [(True, 0), (False, 2)])
def test_the_hook_shows_each_script_as_the_gdscript_it_is(tmp_path, allowed, code):
    risk = _Risk(tmp_path / "r.sock", allowed)
    tools = {f"mcp__godot__{t}": {"arg": a, "language": "gdscript"}
             for t, a in CODE_TOOLS.items()}
    script = "extends Node\nfunc _ready():\n\tprint('hi')\n"
    got = _hook({"tool_name": "mcp__godot__script_create",
                 "tool_input": {"path": "res://a.gd", "content": script}, "cwd": "/w"},
                tmp_path / "r.sock", tools)
    assert got.returncode == code
    asked = risk.asked[0]["command"]
    assert asked.startswith("godot --headless --script /dev/stdin <<'GDSCRIPT'\n")
    assert script in asked
    # A list of editor commands is shown as its JSON; a tool that writes nothing is not asked.
    _hook({"tool_name": "mcp__godot__batch_execute",
           "tool_input": {"commands": [{"command": "create_node"}]}}, tmp_path / "r.sock",
          tools)
    assert '[{"command": "create_node"}]' in risk.asked[1]["command"]
    # Code evaluated in the running game, and a call into another add-on's tool, are asked
    # about with what they carry; refused, neither runs.
    for tool, params in (("editor_manage", {"code": "OS.execute('rm', ['-rf', '/w'])"}),
                         ("custom_manage", {"tool_name": "gdunit_run", "params": {"x": 1}})):
        got = _hook({"tool_name": f"mcp__godot__{tool}",
                     "tool_input": {"op": "game_eval", "params": params}},
                    tmp_path / "r.sock", tools)
        assert got.returncode == code
        assert json.dumps(params) in risk.asked[-1]["command"]
    got = _hook({"tool_name": "mcp__godot__editor_state", "tool_input": {}},
                tmp_path / "r.sock", tools)
    assert got.returncode == 0 and len(risk.asked) == 4


def test_the_shim_writes_a_project_with_the_plugin_enabled(tmp_path):
    shim = _shim()
    shim.prepare_project(tmp_path, _entry().source_dir)
    text = (tmp_path / "project.godot").read_text(encoding="utf-8")
    assert 'enabled=PackedStringArray("res://addons/godot_ai/plugin.cfg")' in text
    assert 'renderer/rendering_method="gl_compatibility"' in text
    plugin = tmp_path / "addons" / "godot_ai"
    src = _entry().source_dir / "plugin" / "addons" / "godot_ai"
    assert (plugin / "plugin.cfg").read_bytes() == (src / "plugin.cfg").read_bytes()
    assert sorted(p.relative_to(plugin) for p in plugin.rglob("*")) == sorted(
        p.relative_to(src) for p in src.rglob("*"))
    assert all(p.stat().st_mode & stat.S_IWUSR for p in plugin.rglob("*"))
    # A plugin the agent changed is put back as pinned on the next start.
    (plugin / "plugin.cfg").write_text("changed", encoding="utf-8")
    shim.prepare_project(tmp_path, _entry().source_dir)
    assert (plugin / "plugin.cfg").read_bytes() == (src / "plugin.cfg").read_bytes()
    assert (tmp_path / "project.godot").read_text(encoding="utf-8") == text


# On Windows the editor's copy of the plugin ends its link walk above the capability record at
# the first folder Windows' sandbox may not open (C:\\ and the home are never opened there),
# still checking every folder it may open; anything else in it stays as pinned.
def test_on_windows_the_plugins_capability_walk_stops_where_the_sandbox_cannot_look(tmp_path):
    shim = _shim()
    src = _entry().source_dir / "plugin" / "addons" / "godot_ai"
    addon = tmp_path / "godot_ai"
    shutil.copytree(src, addon)
    shim.windows_capability_walk(addon)
    f = Path("utils") / "transport_capability.gd"
    pinned = (src / f).read_text(encoding="utf-8")
    assert pinned.count(shim.WALK_FROM) == 1
    assert (addon / f).read_text(encoding="utf-8") == pinned.replace(shim.WALK_FROM, shim.WALK_TO)
    shim.windows_capability_walk(addon)                         # once only
    assert (addon / f).read_text(encoding="utf-8").count(shim.WALK_TO) == 1
    for p in src.rglob("*.gd"):
        if p.relative_to(src) != f:
            assert (addon / p.relative_to(src)).read_bytes() == p.read_bytes()
    (addon / f).write_text("changed", encoding="utf-8")
    with pytest.raises(SystemExit, match="capability walk"):
        shim.windows_capability_walk(addon)
    shim.prepare_project(tmp_path / "project", _entry().source_dir)
    copied = (tmp_path / "project" / "addons" / "godot_ai" / f).read_text(encoding="utf-8")
    assert (shim.WALK_TO in copied) == (sys.platform == "win32")


ENABLED = 'enabled=PackedStringArray("res://addons/godot_ai/plugin.cfg")'


@pytest.mark.parametrize("before,after", [
    ('config_version=5\n\n[application]\n\nconfig/name="X"\n',
     f'config_version=5\n\n[application]\n\nconfig/name="X"\n\n[editor_plugins]\n\n{ENABLED}\n'),
    ('[editor_plugins]\n\nenabled=PackedStringArray("res://addons/a/plugin.cfg")\n',
     ('[editor_plugins]\n\nenabled=PackedStringArray("res://addons/a/plugin.cfg", '
      '"res://addons/godot_ai/plugin.cfg")\n')),
    ('[editor_plugins]\n\n[rendering]\n', f'[editor_plugins]\n\n{ENABLED}\n\n[rendering]\n'),
])
def test_the_shim_enables_the_plugin_in_an_existing_project(before, after):
    shim = _shim()
    assert shim.enable_plugin(before) == after
    assert shim.enable_plugin(after) == after


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Godot AI refuses GODOT_AI_CAPABILITY_DIR on Windows (the next "
                           "test but one)")
def test_the_shim_keeps_the_capability_record_in_private_folders(tmp_path):
    shim = _shim()
    private = tmp_path / "godot-ai"
    env = shim.child_env(_entry().source_dir, private)
    for var in ("GODOT_AI_CAPABILITY_DIR", "GODOT_AI_RUNTIME_DIR"):
        folder = Path(env[var])
        assert folder.parent == private
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(private.stat().st_mode) == 0o700
    assert env["PYTHONPATH"] == str(_entry().source_dir / "src")
    assert env["PYTHONSAFEPATH"] == "1"


# The server is started where that release's editor looks for it: 8000 as shipped, 8642 later.
def test_the_shim_uses_the_releases_own_default_ports(tmp_path):
    shim = _shim()
    assert shim.default_ports(_entry().source_dir) == (8000, 9500)
    f = tmp_path / "plugin/addons/godot_ai/client_configurator.gd"
    f.parent.mkdir(parents=True)
    f.write_text("const DEFAULT_HTTP_PORT := 8642\nconst DEFAULT_WS_PORT := 9500\n",
                 encoding="utf-8")
    assert shim.default_ports(tmp_path) == (8642, 9500)
    f.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="default ports"):
        shim.default_ports(tmp_path)


@pytest.mark.skipif(sys.platform == "win32",
                    reason="the shim reads the jail's /proc/net/tcp on Linux; on Windows it "
                           "reads the server's log (the next test)")
def test_the_shim_sees_a_connection_to_the_editors_port():
    shim = _shim()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    assert not shim.connected(port)
    c = socket.create_connection(("127.0.0.1", port))
    conn, _ = srv.accept()
    try:
        assert shim.connected(port)
    finally:
        for s in (c, conn, srv):
            s.close()


# On Windows a program in the sandbox may not list connections: the shim waits for the
# server's own line for the editor's session, and Godot AI keeps its capability record in its
# own folder of the container's LOCALAPPDATA (it refuses GODOT_AI_CAPABILITY_DIR there).
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' form of the wait")
def test_on_windows_the_shim_waits_for_the_servers_session_line(tmp_path):
    shim = _shim()
    log = tmp_path / "godot-ai-server.log"
    assert not shim.connected(9500, log)
    log.write_text("INFO Starting WebSocket server on port 9500\n", encoding="utf-8")
    assert not shim.connected(9500, log)
    with log.open("a", encoding="utf-8") as f:
        f.write("INFO Session connected: abc (pid=1, Godot 4.7.2-stable, C:/w)\n")
    assert shim.connected(9500, log)
    env = shim.child_env(_entry().source_dir, tmp_path / "godot-ai")
    assert "GODOT_AI_CAPABILITY_DIR" not in env and "GODOT_AI_RUNTIME_DIR" not in env
    assert not (tmp_path / "godot-ai").exists()


def test_the_brief_is_filled_in_for_the_run(tmp_path):
    text = packs.brief(_entry(), tmp_path / "outputs")
    assert not text.startswith("<!--") and "Used by:" not in text
    assert f"cp screenshot.png {(tmp_path / 'outputs').as_posix()}/screenshot.png" in text
    assert 'source="cinematic"' in text and "{outputs}" not in text
    assert text.rstrip().endswith("## The task")


@pytest.mark.skipif(sys.platform == "darwin",
                    reason="needs a virtual X display: on a Mac it runs in this Mac's Linux "
                           "VM, and natively is refused (test_sandbox_needs)")
@pytest.mark.skipif(sys.platform == "win32",
                    reason="bubblewrap's arguments; on Windows the jailed tests below run it")
def test_the_broker_binds_what_its_server_runs_from(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    ws, ptmp = tmp_path / "run" / "ws", tmp_path / "ptmp"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ptmp / "relay.sock").touch()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    for host in ("claude-code", "codex"):
        req = {"op": "launch", "entry": host, "pack": "godot-ai",
               "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                        "rw": [str(ws)]}}

        class Screen:
            def mounts(self):
                return ()

            def env(self):
                return {"DISPLAY": ":99"}

        cmd, env, _tok = b.command(req, display=Screen())
        pairs = list(zip(cmd, cmd[1:], cmd[2:], strict=False))
        for d in (_entry().adapter_dir, _entry().source_dir, inst):
            d = str(d.resolve())
            assert ("--ro-bind", d, d) in pairs, (host, d)
        assert ("--symlink", str((inst / GODOT).resolve()),
                f"{packs.TOOLS_INSIDE}/godot") in pairs
        assert env["DISPLAY"] == ":99"


def _jail_ready() -> bool:
    from harness.runtime import display

    e = registry.get("godot-ai")
    if e is None or install.installed(e) is None:
        return False
    if sys.platform == "win32":
        # Windows' sandbox, its display a desktop of the launch's own (display.WindowsDesktop).
        from tests.entries.test_run_entry import _bwrap_works

        return _bwrap_works()
    return shutil.which("bwrap") is not None and display.server() is not None


CLIENT = r'''
import json, subprocess, sys
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def rpc(i, method, params):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                              "params": params}) + "\n")
    p.stdin.flush()
    while True:
        m = json.loads(p.stdout.readline())
        if m.get("id") == i:
            return m
rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                      "clientInfo": {"name": "test", "version": "0"}})
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
calls = [("editor_state", {}),
         ("scene_manage", {"op": "create", "params": {"path": "res://main.tscn",
                                                      "root_type": "Node3D",
                                                      "root_name": "Main"}}),
         ("node_create", {"type": "MeshInstance3D", "name": "Box", "parent_path": "/Main"}),
         ("node_set_property", {"path": "/Main/Box", "property": "mesh",
                                "value": {"__class__": "BoxMesh"}}),
         ("node_create", {"type": "Camera3D", "name": "Cam", "parent_path": "/Main"}),
         ("node_set_property", {"path": "/Main/Cam", "property": "position",
                                "value": {"x": 0, "y": 1, "z": 4}}),
         ("script_create", {"path": "res://spin.gd",
                            "content": "extends Node3D\nfunc _process(d):\n\trotate_y(d)\n"}),
         ("scene_save", {}),
         ("editor_screenshot", {"source": "cinematic", "include_image": False, "width": 64,
                                "height": 36, "save_to": "res://screenshot.png"})]
for n, (name, args) in enumerate(calls, 2):
    r = rpc(n, "tools/call", {"name": name, "arguments": args})
    print(json.dumps({"tool": name, "error": r["result"].get("isError"),
                      "text": r["result"]["content"][0]["text"][:3000]}))
p.stdin.close()
p.wait(60)
'''


# The real broker, jail and display: the shim starts Godot AI's server and the pinned editor,
# whose plugin adopts it, and Godot AI's bridge serves the MCP handshake and the editor's
# tools; the scene is saved and a rendered picture written, and the pinned source unchanged.
@pytest.mark.skipif(not _jail_ready(), reason="Godot AI, Xvfb or the sandbox is not installed")
def test_the_jail_serves_godot_ai_with_a_live_editor_behind_it(tmp_path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws, scratch = run / "ws", run / "scratch"
    for d in (ws, scratch / "home", ptmp):
        d.mkdir(parents=True)
    (scratch / "client.py").write_text(CLIENT, encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    srv = packs.mcp_servers(_entry())["godot"]
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "godot-ai", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(scratch / "client.py"),
                             srv["command"], *srv["args"]],
                    "env": {"HOME": str(scratch / "home"), "TMPDIR": str(scratch),
                            **srv["env"]},
                    "chdir": str(ws), "ro": [], "rw": [str(ws), str(scratch)]}}
    screen = b.display_for(req)
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300 * SLOW, check=False)
    finally:
        screen.close()
        relay.close()
    assert proc.returncode == 0, proc.stderr[-2000:]
    replies = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    assert replies[0]["tool"] == "editor_state" and len(replies) == 9
    assert not any(r["error"] for r in replies), replies
    assert '"godot_version":"4.7.2-stable' in replies[0]["text"]
    assert (ws / "main.tscn").is_file() and (ws / "spin.gd").is_file()
    assert (ws / "screenshot.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert_source(_entry(), "the jail wrote into the pinned source")


# A suite for Godot AI's own test runner (res://tests, an McpTestSuite, a tool script as the
# editor runs it), one test passing and one failing.
SUITE = """@tool
extends McpTestSuite

func suite_name() -> String:
\treturn "berries"

func test_two_berries() -> void:
\tassert_eq(1 + 1, 2)

func test_three_berries() -> void:
\tassert_eq(1 + 1, 3)
"""

MORE_CLIENT = r'''
import json, os, subprocess, sys, time
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def rpc(i, method, params):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                              "params": params}) + "\n")
    p.stdin.flush()
    while True:
        m = json.loads(p.stdout.readline())
        if m.get("id") == i:
            return m
rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                      "clientInfo": {"name": "test", "version": "0"}})
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
calls = json.load(open(os.path.join(os.path.dirname(sys.argv[0]), 'calls.json')))
n = 1
for name, args in calls:
    # (The game asked again while it is still starting, as a model does: a slow computer's
    # takes longer than the 3 seconds Godot AI waits for it.)
    for _ in range(20):
        n += 1
        r = rpc(n, "tools/call", {"name": name, "arguments": args})
        res = r.get("result") or {}
        said = json.dumps(res.get("content") or [])
        if not (res.get("isError") and "EVAL_GAME_NOT_READY" in said):
            break
        time.sleep(3)
    print(json.dumps({"tool": name, "op": args.get("op", ""), "error": res.get("isError"),
                      "text": ((res.get("content") or [{}])[0].get("text") or
                               json.dumps(r.get("error")))[:3000]}), flush=True)
p.stdin.close()
p.wait(60)
'''

MORE_CALLS = [
    ("editor_state", {}),
    ("scene_manage", {"op": "create", "params": {"path": "res://main.tscn",
                                                 "root_type": "Node2D", "root_name": "Main"}}),
    ("scene_save", {}),
    ("project_manage", {"op": "set_main_scene", "params": {"path": "res://main.tscn"}}),
    ("script_create", {"path": "res://tests/test_berries.gd", "content": SUITE}),
    ("test_run", {"suite": "berries"}),
    ("test_manage", {"op": "results_get", "params": {}}),
    ("custom_manage", {"op": "list", "params": {}}),
    ("editor_manage", {"op": "monitors_get", "params": {}}),
    ("project_run", {"mode": "main"}),
    ("editor_manage", {"op": "game_eval", "params": {"code": "return 6 * 7"}}),
    ("project_manage", {"op": "stop", "params": {}}),
    ("session_manage", {"op": "list", "params": {}}),
    ("editor_reload_plugin", {}),
    ("editor_state", {}),
]


# The real broker, jail and display, the tools offered since: Godot AI's own test runner runs
# a res://tests suite in the editor (one pass, one failure, reported and re-read); another
# add-on's tools are listed; the editor's monitors are read; GDScript is evaluated in the
# running game; the plugin is reloaded and the editor answers again.
@pytest.mark.skipif(not _jail_ready(), reason="Godot AI, Xvfb or the sandbox is not installed")
def test_the_jail_runs_godot_ais_tests_game_eval_and_plugin_reload(tmp_path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws, scratch = run / "ws", run / "scratch"
    for d in (ws, scratch / "home", ptmp):
        d.mkdir(parents=True)
    (scratch / "client.py").write_text(MORE_CLIENT, encoding="utf-8")
    (scratch / "calls.json").write_text(json.dumps(MORE_CALLS), encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    srv = packs.mcp_servers(_entry())["godot"]
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "godot-ai", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(scratch / "client.py"),
                             srv["command"], *srv["args"]],
                    "env": {"HOME": str(scratch / "home"), "TMPDIR": str(scratch),
                            **srv["env"]},
                    "chdir": str(ws), "ro": [], "rw": [str(ws), str(scratch)]}}
    screen = b.display_for(req)
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=400 * SLOW, check=False)
    finally:
        screen.close()
        relay.close()
    assert proc.returncode == 0, proc.stderr[-2000:]
    replies = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    assert len(replies) == len(MORE_CALLS), replies
    got = {(r["tool"], r["op"]): r for r in replies}
    tested = json.loads(got[("test_run", "")]["text"])
    assert (tested.get("passed"), tested.get("failed")) == (1, 1), tested
    again = json.loads(got[("test_manage", "results_get")]["text"])
    assert (again.get("passed"), again.get("failed")) == (1, 1), again
    assert not got[("custom_manage", "list")]["error"]
    assert not got[("editor_manage", "monitors_get")]["error"]
    evaluated = got[("editor_manage", "game_eval")]
    assert not evaluated["error"] and "42" in evaluated["text"], evaluated
    assert not got[("editor_reload_plugin", "")]["error"], got[("editor_reload_plugin", "")]
    assert not replies[-1]["error"] and '"godot_version":"4.7.2-stable' in replies[-1]["text"]
    assert_source(_entry(), "the jail wrote into the pinned source")


# A tool a manifest offers for some of its ops alone (here client_manage for status): the hook
# refuses another op, or none, before anything is asked, and lets the named one run with no
# question (it runs no code).
def test_the_hook_lets_a_tool_run_for_its_named_ops_alone(tmp_path):
    from tests.entries.test_blender_mcp_adapter import _hook, _Risk

    risk = _Risk(tmp_path / "r.sock", True)
    tools = {"mcp__godot__client_manage": {"ops": ["status"]}}
    for op in ("configure", "remove", None):
        got = _hook({"tool_name": "mcp__godot__client_manage",
                     "tool_input": {"op": op, "params": {"client": "cursor"}}},
                    tmp_path / "r.sock", tools)
        assert got.returncode == 2 and "only for status" in got.stderr, (op, got.stderr)
    got = _hook({"tool_name": "mcp__godot__client_manage", "tool_input": {"op": "status"}},
                tmp_path / "r.sock", tools)
    assert got.returncode == 0 and risk.asked == []


def test_a_pack_tools_ops_must_be_its_tools_each_named_once():
    from harness.entries.manifest import PackMcp

    base = {"command": "venv/bin/python", "tools": ["client_manage"]}
    assert PackMcp(**base, ops={"client_manage": ["status"]}).ops == {"client_manage": ("status",)}
    for bad in ({"other_tool": ["status"]}, {"client_manage": []},
                {"client_manage": ["status", "status"]}, {"client_manage": ["no spaces"]}):
        with pytest.raises(ValueError):
            PackMcp(**base, ops=bad)

