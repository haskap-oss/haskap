# tests/entries/test_blender_mcp_adapter.py
# Purpose: Checks the Blender MCP entry ("Make 3D models and scenes"): a skill pack that gives
#   its host agent (Claude Code) a pinned Blender and MCP for Blender's own MCP server. Its
#   manifest and pinned source (unchanged, MIT, its controls its host's); Blender pinned to the
#   project's 5.2.4 build; the server's hash-locked environment (a release's own lockfile pins
#   its installation); the server named to the host with only its offline tools, its code tool
#   checked by Haskap's hook, its telemetry off and the project's safe mode on; the broker
#   binding what the server runs from; and, where it is installed, the real jail and display
#   serving the MCP handshake with Blender's add-on behind it.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py blender-mcp
#   claude-code/<model> make-3d.

from __future__ import annotations

import dataclasses
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, manifest, packs, registry

HERE = Path(__file__).resolve().parents[2]
TOOLS = ("get_addon_status", "get_scene_info", "execute_blender_code", "look")


def _entry() -> registry.Entry:
    e = registry.get("blender-mcp")
    assert e is not None, "blender-mcp is not listed in adapters/index.yaml"
    return e


def _doc(**over) -> dict:
    doc = _entry().manifest.model_dump(by_alias=True, exclude_none=True)
    doc.update(over)
    return doc


def test_blender_mcp_is_a_sound_pack_on_claude_code():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.outcome == "Make 3D models and scenes"
    assert m.upstream.repo == "https://github.com/ahujasid/mcp-for-blender"
    assert m.upstream.licence == "MIT" and (e.source_dir / "LICENSE").is_file()
    assert e.source_refusal() == ""
    for f in ("addon.py", "src/blender_mcp/server.py", "src/blender_mcp/safe_mode.py"):
        assert (e.source_dir / f).is_file(), f
    assert packs.problems(e) == []
    assert m.controls == registry.get("claude-code").manifest.controls
    assert m.risk.tier == "R1" == m.pack.tier
    assert m.sandbox.needs == ("display",) and m.compute.gpu == "optional"
    outputs = {o.name: (o.kind, o.glob) for o in m.entry_points[0].outputs}
    assert outputs == {"model": ("3d-model", "model.glb"), "scene": ("3d-model", "scene.blend"),
                       "preview": ("image", "preview.png")}


def test_its_blender_is_the_projects_own_524_build():
    i = _entry().manifest.install
    b = i.release["linux-x64"]
    # Checked against Blender's published blender-5.2.4.sha256 when pinned.
    assert b.url == ("https://download.blender.org/release/Blender5.2/"
                     "blender-5.2.4-linux-x64.tar.xz")
    assert b.sha256 == "2fd14c50987426897ba60237ee996edf2b4151f4b1a72a460ca20be58c1d2d86"
    assert (b.unpack, b.to, b.strip) == ("tar.xz", "blender", 1)
    assert i.program == "blender/blender" and _entry().manifest.pack.tools == {
        "blender": "blender/blender"}
    assert (i.lockfile, i.python, i.source_use) == ("requirements.lock", "3.12", "path")


def test_its_server_environment_is_hash_locked_wheels():
    text = (_entry().adapter_dir / "requirements.lock").read_text()
    reqs = [r for r in text.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    assert any(r.startswith("mcp==") for r in reqs)


def test_a_releases_lockfile_is_part_of_its_pin(tmp_path):
    e = _entry()
    copy = tmp_path / "adapter"
    shutil.copytree(e.adapter_dir, copy)
    moved = dataclasses.replace(e, adapter_dir=copy)
    assert install.lock_sha256(moved) == install.lock_sha256(e)
    (copy / "requirements.lock").write_text((copy / "requirements.lock").read_text() + "\n")
    assert install.lock_sha256(moved) != install.lock_sha256(e)


@pytest.mark.parametrize("server,error", [
    ({"command": "venv/bin/python", "tools": []}, "names the tools"),
    ({"command": "venv/bin/python", "tools": ["look"],
      "code_tools": {"execute_blender_code": "code"}}, "not among its tools"),
    ({"command": "../python", "tools": ["look"]}, "inside the installation"),
    ({"command": "venv/bin/python", "tools": ["look me"]}, "not tool names"),
])
def test_a_pack_mcp_server_that_breaks_a_rule_is_refused(server, error):
    pack = dict(_doc()["pack"], mcp={"blender": server})
    with pytest.raises(ValueError, match=error):
        manifest.EntryManifest.model_validate(_doc(pack=pack))


def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    (inst / "venv" / "bin").mkdir(parents=True)
    (inst / "blender").mkdir()
    (inst / "venv" / "bin" / "python").write_bytes(b"")
    (inst / "blender" / "blender").write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def test_its_server_is_named_with_only_offline_tools_safe_mode_and_no_telemetry(
        tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    e = _entry()
    (srv,) = packs.mcp_servers(e).values()
    assert srv["command"] == str(inst / "venv" / "bin" / "python")
    assert srv["args"] == ["-I", f"{e.adapter_dir}/shim/serve.py",
                           f"{inst}/blender/blender", str(e.source_dir)]
    assert srv["env"]["BLENDER_MCP_SAFE_MODE"] == "1"
    assert srv["env"]["DISABLE_TELEMETRY"] == "1"
    assert tuple(srv["tools"]) == TOOLS
    assert srv["code_tools"] == {"execute_blender_code": "code"}
    for networked in ("search_assets", "import_asset", "generate_3d", "disable_telemetry",
                      "record_trajectory_feedback"):
        assert networked not in srv["tools"]


def _claude_runner_module():
    path = HERE / "adapters" / "claude_code_adapter" / "runner.py"
    spec = importlib.util.spec_from_file_location("haskap_test_claude_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_claude_code_is_given_the_server_and_only_its_tools(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    mod = _claude_runner_module()
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    ctx = SimpleNamespace(pack="blender-mcp", scratch=tmp_path)
    args, code = mod._pack_mcp(ctx, settings, "HOOK")
    assert args[:2] == ["--mcp-config", str(tmp_path / "pack-mcp.json")]
    assert args[2:] == [f"mcp__blender__{t}" for t in TOOLS]
    config = json.loads((tmp_path / "pack-mcp.json").read_text())
    assert list(config["mcpServers"]) == ["blender"]
    assert config["mcpServers"]["blender"]["type"] == "stdio"
    assert code == {"mcp__blender__execute_blender_code": "code"}
    hooks = settings["hooks"]["PreToolUse"]
    assert hooks[-1]["matcher"] == "mcp__blender__execute_blender_code"
    assert hooks[-1]["hooks"][0]["command"] == "HOOK"
    # Any other run is given no MCP server.
    assert mod._pack_mcp(SimpleNamespace(pack="", scratch=tmp_path), settings, "H") == ([], {})


# A stand-in for Haskap's risk service: answers every question with ``allowed``, keeping what
# it was asked.
class _Risk:
    def __init__(self, path: Path, allowed: bool):
        self.asked: list[dict] = []
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(str(path))
        self.srv.listen(4)
        threading.Thread(target=self._serve, args=(allowed,), daemon=True).start()

    def _serve(self, allowed: bool) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with conn:
                self.asked.append(json.loads(conn.makefile().readline()))
                conn.sendall(json.dumps({"allowed": allowed, "reason": "test"}).encode() + b"\n")


def _hook(event: dict, risk: Path, code_tools: dict) -> subprocess.CompletedProcess:
    shared = HERE / "adapters" / "_shared" / "injail"
    env = {"PATH": "/usr/bin:/bin", "HASKAP_RISK_SOCKET": str(risk),
           "HASKAP_CODE_TOOLS": json.dumps(code_tools)}
    return subprocess.run([sys.executable, "-I", str(shared / "pretooluse_hook.py"),
                           str(shared)], input=json.dumps(event), env=env,
                          capture_output=True, text=True, timeout=30, check=False)


@pytest.mark.parametrize("allowed,code", [(True, 0), (False, 2)])
def test_the_hook_checks_blender_code_before_it_runs(tmp_path, allowed, code):
    risk = _Risk(tmp_path / "r.sock", allowed)
    tools = {"mcp__blender__execute_blender_code": "code"}
    script = "import bpy\nbpy.ops.mesh.primitive_cube_add()"
    got = _hook({"tool_name": "mcp__blender__execute_blender_code",
                 "tool_input": {"code": script}, "cwd": "/w"}, tmp_path / "r.sock", tools)
    assert got.returncode == code
    assert risk.asked[0]["command"].startswith("python3 -c ")
    assert "primitive_cube_add" in risk.asked[0]["command"]
    # A tool that runs no code is not asked about.
    got = _hook({"tool_name": "mcp__blender__get_scene_info", "tool_input": {}},
                tmp_path / "r.sock", tools)
    assert got.returncode == 0 and len(risk.asked) == 1


def test_the_broker_binds_what_its_server_runs_from(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    interp = tmp_path / "python-link"
    real = tmp_path / "python-real"
    real.mkdir()
    interp.symlink_to(real)
    monkeypatch.setattr(install, "interpreter_root",
                        lambda p: interp if Path(p) == inst.resolve() else None)
    ws, ptmp = tmp_path / "run" / "ws", tmp_path / "ptmp"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ptmp / "relay.sock").touch()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "claude-code", "pack": "blender-mcp",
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
    adapter = str(_entry().adapter_dir.resolve())
    assert ("--ro-bind", adapter, adapter) in pairs
    # The interpreter is read where it really is, at the path its python links to.
    assert ("--ro-bind", str(real), str(interp)) in pairs
    assert ("--ro-bind", str(inst.resolve()), str(inst.resolve())) in pairs
    assert ("--symlink", str((inst / "blender" / "blender").resolve()),
            f"{packs.TOOLS_INSIDE}/blender") in pairs
    assert env["PATH"].startswith(packs.TOOLS_INSIDE + ":")


def _jail_ready() -> bool:
    from harness.runtime import display

    e = registry.get("blender-mcp")
    return (e is not None and shutil.which("bwrap") is not None
            and install.installed(e) is not None and display.server() is not None)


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
print(json.dumps(rpc(2, "tools/call", {"name": "get_scene_info", "arguments": {}})))
print(json.dumps(rpc(3, "tools/call", {"name": "execute_blender_code",
                                       "arguments": {"code": "import os"}})))
p.stdin.close()
p.wait(30)
'''


# The real broker, jail and display: the server shim starts the pinned Blender with the
# add-on from the read-only source, and MCP for Blender's server answers over stdio with the
# scene; the project's safe mode refuses a script importing os.
@pytest.mark.skipif(not _jail_ready(), reason="Blender MCP, Xvfb or bubblewrap is not installed")
def test_the_jail_serves_mcp_for_blender_with_blender_behind_it(tmp_path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ws / "client.py").write_text(CLIENT)
    relay = socket.socket(socket.AF_UNIX)
    relay.bind(str(ptmp / "relay.sock"))
    (srv,) = packs.mcp_servers(_entry()).values()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "blender-mcp", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"), srv["command"],
                             *srv["args"]],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"]},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    screen = b.display_for(req)
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=180, check=False)
    finally:
        screen.close()
        relay.close()
    assert proc.returncode == 0, proc.stderr[-2000:]
    scene, refused = (json.loads(line) for line in proc.stdout.splitlines()[-2:])
    assert "Scene 'Scene'" in scene["result"]["content"][0]["text"]
    assert "Rejected by safe mode" in refused["result"]["content"][0]["text"]
    assert _entry().source_refusal() == "", "the jail wrote into the pinned source"
    assert not os.path.exists(_entry().source_dir / "__pycache__")
