# tests/entries/test_blender_mcp_adapter.py
# Purpose: Checks the Blender MCP entry ("Make 3D models and scenes"): a skill pack that gives
#   its host agent (Claude Code) a pinned Blender and MCP for Blender's own MCP server. Its
#   manifest and pinned source (unchanged, MIT, its controls its host's); Blender pinned to the
#   project's 5.2.4 build; the server's hash-locked environment (a release's own lockfile pins
#   its installation); the server named to the host with its tools (its libraries' search and
#   import, its generators, its feedback), its code tool checked by Haskap's hook, its
#   telemetry off and the project's safe mode on; the broker binding what the server runs from
#   and naming the way out to the pack's own hosts; a run giving its host's way out exactly
#   Poly Haven's hosts beside the host's (run._way_out ``extra_hosts``); and, where it is
#   installed, the real jail and display serving the MCP handshake with Blender's add-on behind
#   it, and Poly Haven searched and an HDRI imported through the real allow-list (Poly Haven
#   standing in over TLS), a host off it refused.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py blender-mcp
#   claude-code/<model> make-3d.

from __future__ import annotations

import dataclasses
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, manifest, packs, registry
from harness.runtime import run_env, winsock_unix
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
TOOLS = ("get_addon_status", "get_scene_info", "execute_blender_code", "look",
         "search_assets", "import_asset", "generate_3d", "generate_gaussian_world",
         "record_trajectory_feedback")
POLY_HAVEN = ("api.polyhaven.com", "dl.polyhaven.org", "cdn.polyhaven.com")
# How many times longer the real jail may take on Windows: each launch there sets access lists
# on what it is given, waiting its turn with every other launch on this PC.
SLOW = 4 if sys.platform == "win32" else 1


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
    assert_source(e)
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
    assert b.url == ("https://mirrors.ocf.berkeley.edu/blender/release/Blender5.2/"
                     "blender-5.2.4-linux-x64.tar.xz")
    assert b.sha256 == "2fd14c50987426897ba60237ee996edf2b4151f4b1a72a460ca20be58c1d2d86"
    assert (b.unpack, b.to, b.strip) == ("tar.xz", "blender", 1)
    w = i.release["windows-x64"]
    # Checked against Blender's published blender-5.2.4.sha256 when pinned.
    assert w.url == ("https://mirrors.ocf.berkeley.edu/blender/release/Blender5.2/"
                     "blender-5.2.4-windows-x64.zip")
    assert w.sha256 == "bbd78f8931dc940444da4ff2983374930f9f5c092ae0e330588e9760bb9d967c"
    assert (w.unpack, w.to, w.strip) == ("zip", "blender", 1)
    assert i.program == "blender/blender" and i.programs == {"windows-x64": "blender/blender.exe"}
    assert _entry().manifest.pack.tools == {} and _entry().manifest.pack.platform_tools == {
        "linux-x64": {"blender": "blender/blender"},
        "windows-x64": {"blender": "blender/blender.exe"}}
    assert (i.lockfile, i.python, i.source_use) == ("requirements.lock", "3.12", "path")


def test_its_server_environment_is_hash_locked_wheels():
    text = (_entry().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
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
    (copy / "requirements.lock").write_text((copy / "requirements.lock").read_text(encoding="utf-8") + "\n", encoding="utf-8")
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
    python = install.venv_python(inst / "venv")
    python.parent.mkdir(parents=True)
    (inst / "blender").mkdir()
    python.write_bytes(b"")
    if sys.platform == "win32":
        (inst / "blender" / "blender.exe").write_bytes(b"MZ")
    else:
        (inst / "blender" / "blender").write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def test_its_server_is_named_with_only_its_tools_safe_mode_and_no_telemetry(
        tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    e = _entry()
    (srv,) = packs.mcp_servers(e).values()
    assert srv["command"] == str(install.venv_python(inst / "venv"))
    # (On Windows its Blender is the Windows build there, blender.exe: packs._windows_arg.)
    blender = f"{inst}/blender/blender" + (".exe" if sys.platform == "win32" else "")
    assert srv["args"] == ["-I", f"{e.adapter_dir}/shim/serve.py", blender, str(e.source_dir)]
    assert srv["env"]["BLENDER_MCP_SAFE_MODE"] == "1"
    assert srv["env"]["DISABLE_TELEMETRY"] == "1"
    assert tuple(srv["tools"]) == TOOLS
    assert srv["code_tools"] == {"execute_blender_code": "code"}
    # Its telemetry switch stays Haskap's.
    assert "disable_telemetry" not in srv["tools"]
    # Poly Haven's hosts are named; the libraries and generators on the person's accounts (and
    # the files they hand back) go through the public-web way out. Its server is never given a
    # way out of its own.
    assert e.manifest.network.hosts == POLY_HAVEN and e.manifest.network.web == "public"
    assert not any(k.upper().endswith("_PROXY") for k in srv["env"])
    # Every library and generator is the person's own account, connected in its Setup, its
    # keys written to the pack's accounts file.
    assert set(e.manifest.accounts) == {"sketchfab", "poly-pizza", "hyper3d", "fal",
                                        "hunyuan3d", "meshy", "tripo", "worldlabs",
                                        "blender-mcp-premium"}
    assert not any(u.required for u in e.manifest.account_use.values())
    assert e.manifest.pack.accounts_env == ".blender-mcp/accounts.env"


def _serve():
    spec = importlib.util.spec_from_file_location(
        "haskap_test_blender_serve", _entry().adapter_dir / "shim" / "serve.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# With no account connected only Poly Haven is on, and no key of any kind is given: nothing
# is turned on with a trial or built-in key.
def test_with_no_account_only_poly_haven_is_on(tmp_path):
    mod = _serve()
    assert mod.connected_keys(tmp_path) == {}
    env, scene = mod.settings_for({})
    assert env == {} and scene == {"blendermcp_use_polyhaven": True}
    load = mod.LOAD.format(path="/x/addon.py", settings=scene)
    assert "'blendermcp_use_polyhaven': True" in load and "hyper3d" not in load
    # On Windows Blender's Python makes the add-on's private folders as the jail's Pythons do.
    assert load.startswith(mod.WINDOWS_MKDIR) == (sys.platform == "win32")


# The mkdir Blender's Python is given on Windows: a private folder (0o700) is made with the
# access list it inherits; every other call is passed on unchanged.
def test_blenders_python_makes_private_folders_the_jail_can_open(tmp_path, monkeypatch):
    import os

    mod = _serve()
    calls = []
    monkeypatch.setattr(os, "mkdir", lambda path, mode=0o777, *, dir_fd=None: calls.append(
        (path, mode, dir_fd)))
    exec(mod.WINDOWS_MKDIR, {})  # noqa: S102 - the shim's own fixed text
    os.mkdir("a", 0o700)
    os.mkdir("b", 0o755, dir_fd=3)
    os.mkdir("c")
    assert calls == [("a", 0o777, None), ("b", 0o755, 3), ("c", 0o777, None)]


# Each connected account turns its own service on, with the add-on's own settings and
# variables; the fal.ai account alone runs Hyper3D Rodin in its fal.ai mode; a Premium licence
# turns every generator on.
def test_each_connected_account_turns_its_service_on(tmp_path):
    mod = _serve()
    (tmp_path / ".blender-mcp").mkdir()
    (tmp_path / ".blender-mcp" / "accounts.env").write_text(
        "SKETCHFAB_API_KEY=sk\nFAL_KEY=fk\nTRIPO_API_KEY=tk\n"
        "TRIPO_DOMAIN=com\nTENCENTCLOUD_SECRET_ID=id\n"
        "TENCENTCLOUD_SECRET_KEY=key\nTENCENTCLOUD_INTL=yes\n"
        "UNRELATED=x\n", encoding="utf-8")
    keys = mod.connected_keys(tmp_path)
    assert "UNRELATED" not in keys
    env, scene = mod.settings_for(keys)
    assert env["BLENDERMCP_SKETCHFAB_API_KEY"] == "sk"
    assert env["BLENDERMCP_HYPER3D_API_KEY"] == "fk" and "FAL_KEY" not in env
    assert scene == {"blendermcp_use_polyhaven": True, "blendermcp_use_sketchfab": True,
                     "blendermcp_hyper3d_mode": "FAL_AI", "blendermcp_use_hyper3d": True,
                     "blendermcp_use_hunyuan3d": True, "blendermcp_hunyuan3d_mode": "OFFICIAL_API",
                     "blendermcp_hunyuan3d_intl_pro": True, "blendermcp_use_tripo": True,
                     "blendermcp_tripo_domain": "com"}
    _env, scene = mod.settings_for({"BLENDERMCP_PREMIUM_LICENSE_KEY": "l",
                                    "BLENDERMCP_PREMIUM_INSTANCE_ID": "i"})
    assert all(scene[s] for s in mod.PREMIUM)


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
    config = json.loads((tmp_path / "pack-mcp.json").read_text(encoding="utf-8"))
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
        self.srv = winsock_unix.unix_listen(str(path), 4)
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
    if sys.platform == "win32":
        # Where Windows is, which its jail gives every program (Winsock needs it).
        env.update({k: os.environ[k] for k in run_env.WINDOWS_SYSTEM_ENV if k in os.environ})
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


@pytest.mark.skipif(sys.platform == "darwin",
                    reason="needs a virtual X display: on a Mac it runs in this Mac's Linux "
                           "VM, and natively is refused (test_sandbox_needs)")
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
    # Its own hosts (Poly Haven's) are reached through the same way out, by the usual proxy
    # variables, which its server and Blender inherit from its host.
    assert env["HTTPS_PROXY"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert "127.0.0.1" in env["NO_PROXY"]


# A run of the pack gives its host's one way out Poly Haven's hosts beside the host's own
# (none for Claude Code), on every connection, and records what they reached.
@pytest.mark.parametrize("connection,model,provider", [
    ("api_key", "anthropic/claude-haiku-5-5", "anthropic"),
    ("claude_sub", "claude-code/claude-haiku-5-5", "claude-code"),
    ("chatgpt_sub", "chatgpt/gpt-6-luna", "chatgpt")])
def test_a_run_gives_its_hosts_way_out_poly_havens_hosts(tmp_path, monkeypatch, connection,
                                                         model, provider):
    from harness.entries import needs
    from harness.entries import run as entry_run
    from harness.entries.contract import LaunchPlan
    from harness.runtime import proxy

    _installed(tmp_path, monkeypatch)
    # (The run stops at its way out, before its display is started: none is needed here.)
    monkeypatch.setattr(needs, "problem", lambda need: "")
    seen = {}

    class Stop(Exception):
        pass

    def way_out(m, conn, gated, tmp, emit, grant_id, proxy_port, **kw):
        seen.update(host=m.id, gated=gated, **kw)
        raise Stop

    monkeypatch.setattr(entry_run, "_way_out", way_out)
    monkeypatch.setattr(entry_run, "_model_grant", lambda *a, **k: ("hx-t", "grant-t"))
    task = tmp_path / "task.md"
    task.write_text("Light a cube with a Poly Haven sky.\n", encoding="utf-8")
    plan = LaunchPlan(argv=("/bin/true",), env={}, chdir=tmp_path)
    with pytest.raises(Stop):
        entry_run.run_entry(
            "blender-mcp", "make-3d", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=1, provider=provider, workspace=tmp_path, outputs_dir=tmp_path / "o",
            scratch=tmp_path / "s", inputs={"task": task}, connection=connection,
            model=model, checker=SimpleNamespace(run_dir=str(tmp_path)), broker_path="",
            runner=SimpleNamespace(prepare=lambda ctx: plan))
    assert seen["host"] in ("claude-code", "codex")
    assert seen["extra_hosts"] == POLY_HAVEN
    assert str(seen["record"]).startswith(str(tmp_path))


def _jail_ready() -> bool:
    from harness.runtime import display

    e = registry.get("blender-mcp")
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
print(json.dumps(rpc(2, "tools/call", {"name": "get_scene_info", "arguments": {}})))
print(json.dumps(rpc(3, "tools/call", {"name": "execute_blender_code",
                                       "arguments": {"code": "import os"}})))
p.stdin.close()
p.wait(30)
'''


# The real broker, jail and display: the server shim starts the pinned Blender with the
# add-on from the read-only source, and MCP for Blender's server answers over stdio with the
# scene; the project's safe mode refuses a script importing os.
@pytest.mark.skipif(not _jail_ready(), reason="Blender MCP, Xvfb or the sandbox is not installed")
def test_the_jail_serves_mcp_for_blender_with_blender_behind_it(tmp_path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ws / "client.py").write_text(CLIENT, encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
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
                              capture_output=True, text=True, timeout=180 * SLOW, check=False)
    finally:
        screen.close()
        relay.close()
    assert proc.returncode == 0, proc.stderr[-2000:]
    scene, refused = (json.loads(line) for line in proc.stdout.splitlines()[-2:])
    assert "Scene 'Scene'" in scene["result"]["content"][0]["text"]
    assert "Rejected by safe mode" in refused["result"]["content"][0]["text"]
    assert_source(_entry(), "the jail wrote into the pinned source")
    assert not os.path.exists(_entry().source_dir / "__pycache__")


# Poly Haven's record of one HDRI, as its API serves it (trimmed), and its 1k file.
SKY = "kloppenheim_06"
SKY_RECORD = {"type": 0, "name": "Kloppenheim 06", "tags": ["sun", "hill"],
              "categories": ["outdoor", "skies"], "authors": {"Greg Zaal": "All"},
              "download_count": 356107, "max_resolution": [24576, 12288],
              "thumbnail_url": f"https://cdn.polyhaven.com/asset_img/thumbs/{SKY}.png"
                               "?width=256&height=256"}
# A valid two-pixel Radiance HDR.
SKY_HDR = (b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 1 +X 2\n"
           + bytes([128, 128, 160, 129]) * 2)


# Returns: A valid 1x1 PNG.
def _png() -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x20\x60\x20")) + chunk(b"IEND", b""))


# One of Poly Haven's hosts, standing in over TLS with ``cert``/``key``: answers
# ``answers`` {path without query: (content type, body)}, keeping each request's path and
# User-Agent (``asked``). Stopped by ``close``.
class _PolyHavenHost:
    def __init__(self, cert: Path, key: Path, answers: dict) -> None:
        import http.server
        import ssl

        self.asked: list[tuple[str, str]] = []
        host = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def do_GET(self) -> None:
                host.asked.append((self.path, self.headers.get("User-Agent") or ""))
                ctype, body = answers.get(self.path.split("?", 1)[0], ("text/plain", None))
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                self.wfile.write(body or b"")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(cert), str(key))
        self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# Returns: (a CA certificate PEM, a certificate PEM and key PEM for ``host`` signed by it),
#   made fresh, with the key identifiers a strict verifier (Blender's Python) asks for.
def _stand_in_certs(host: str) -> tuple[bytes, bytes, bytes]:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Haskap test CA " + host)])
    ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - datetime.timedelta(minutes=5))
          .not_valid_after(now + datetime.timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False,
                                       False), critical=True)
          .add_extension(ski, critical=False)
          .sign(ca_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                           critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                           critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    return (ca.public_bytes(pem), leaf.public_bytes(pem),
            key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


# Returns: {host: its stand-in} for Poly Haven's three hosts, each with a certificate of a
#   test authority of its own, all three authorities in ``bundle``.
def _poly_haven(certs: Path, bundle: Path) -> dict[str, _PolyHavenHost]:
    import hashlib

    certs.mkdir()
    hdr_url = f"https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/1k/{SKY}_1k.hdr"
    files = {"hdri": {"1k": {"hdr": {"size": len(SKY_HDR), "url": hdr_url,
                                     "md5": hashlib.md5(SKY_HDR).hexdigest()}}}}
    answers = {
        "api.polyhaven.com": {"/assets": ("application/json",
                                          json.dumps({SKY: SKY_RECORD}).encode()),
                              f"/info/{SKY}": ("application/json",
                                               json.dumps(SKY_RECORD).encode()),
                              f"/files/{SKY}": ("application/json",
                                                json.dumps(files).encode())},
        "dl.polyhaven.org": {f"/file/ph-assets/HDRIs/hdr/1k/{SKY}_1k.hdr":
                             ("application/octet-stream", SKY_HDR)},
        "cdn.polyhaven.com": {f"/asset_img/thumbs/{SKY}.png": ("image/png", _png())}}
    hosts, authorities = {}, b""
    for name in POLY_HAVEN:
        ca, leaf, key = _stand_in_certs(name)
        (certs / f"{name}.pem").write_bytes(leaf)
        (certs / f"{name}.key").write_bytes(key)
        authorities += ca
        hosts[name] = _PolyHavenHost(certs / f"{name}.pem", certs / f"{name}.key",
                                     answers[name])
    bundle.write_bytes(authorities)
    return hosts


POLY_HAVEN_CLIENT = r'''
import json, subprocess, sys, urllib.request
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def rpc(i, method, params):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                              "params": params}) + "\n")
    p.stdin.flush()
    while True:
        m = json.loads(p.stdout.readline())
        if m.get("id") == i:
            return m
def call(i, name, args):
    print(json.dumps(rpc(i, "tools/call", {"name": name, "arguments": args})), flush=True)
rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                      "clientInfo": {"name": "test", "version": "0"}})
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
call(2, "search_assets", {"source": "polyhaven", "asset_type": "hdris", "previews": 1})
call(3, "import_asset", {"source": "polyhaven", "id": "kloppenheim_06", "asset_type": "hdris",
                         "resolution": "1k"})
call(4, "execute_blender_code", {"code": "import bpy\nw = bpy.context.scene.world\n"
     "print('world', w.name, [n.image.name for n in w.node_tree.nodes if n.type == 'TEX_ENVIRONMENT'])"})
call(5, "search_assets", {"source": "sketchfab", "query": "chair"})
p.stdin.close()
p.wait(30)
# A host off the pack's list, through the same way out: refused.
try:
    urllib.request.urlopen("https://api.sketchfab.com/v3/models", timeout=20)
    print(json.dumps({"off_list": "reached"}))
except Exception as e:
    print(json.dumps({"off_list": type(e).__name__ + ": " + str(e)[:200]}))
'''


# The real broker, jail, display and allow-list (run._way_out with the pack's hosts, as a run
# makes it): MCP for Blender's own server searches Poly Haven with a thumbnail, imports an
# HDRI as the world, all through the jail's one way out to Poly Haven standing in over TLS;
# Sketchfab stays off; a host off the list is refused and recorded.
@pytest.mark.skipif(not _jail_ready(), reason="Blender MCP, Xvfb or the sandbox is not installed")
def test_the_jail_searches_and_imports_poly_haven_through_its_hosts_alone(tmp_path,
                                                                         monkeypatch):
    from harness.entries import run as entry_run
    from harness.entries import way_out
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", Path(__import__("tempfile").mkdtemp(prefix="hxb-",
                                                                       dir="/tmp"))
    ws = run / "ws"
    ws.mkdir(parents=True)
    (ws / "client.py").write_text(POLY_HAVEN_CLIENT, encoding="utf-8")
    stand_ins = _poly_haven(run / "certs", ws / "ca.pem")
    gates = []
    real_gate = way_out.HostsGate

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=lambda host, port: (
            ("127.0.0.1", stand_ins[host].port) if host in stand_ins else (host, port)))
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    events: list[dict] = []
    (srv,) = packs.mcp_servers(_entry()).values()
    host_m = registry.get("claude-code").manifest
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    try:
        with entry_run._way_out(host_m, "api_key", False, ptmp, events.append, "g", None,
                                record=run / way_out.RECORD,
                                extra_hosts=_entry().manifest.network.hosts) as relay:
            req = {"entry": "claude-code", "pack": "blender-mcp",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp),
                   "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"),
                                     srv["command"], *srv["args"]],
                            # The stand-ins' authorities, for requests in Blender.
                            "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"],
                                    "REQUESTS_CA_BUNDLE": str(ws / "ca.pem")},
                            "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
            screen = b.display_for(req)
            cmd, env, tok = b.command(req, display=screen)
            screen.start()
            try:
                proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False),
                                                **tok},
                                      capture_output=True, text=True, timeout=240 * SLOW,
                                      check=False)
            finally:
                screen.close()
    finally:
        for s in stand_ins.values():
            s.close()
        __import__("shutil").rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
    found, imported, world, sketchfab, off = (json.loads(line)
                                              for line in proc.stdout.splitlines()[-5:])
    content = found["result"]["content"]
    assert f"(ID: {SKY})" in content[0]["text"], content[0]["text"]
    # Its thumbnail, from Poly Haven's CDN, attached.
    assert any(c["type"] == "image" for c in content[1:]), content
    said = imported["result"]["content"][0]["text"]
    assert "Poly Haven" in said and "error" not in said.lower(), said
    assert f"world PolyHaven {SKY} ['{SKY}_1k']" in world["result"]["content"][0]["text"]
    assert "sketchfab" in sketchfab["result"]["content"][0]["text"].lower()
    assert "403" in off["off_list"] or "Forbidden" in off["off_list"], off
    # Poly Haven was asked with the add-on's own name, on each host.
    api, dl, cdn = (stand_ins[h].asked for h in POLY_HAVEN)
    assert ("/assets?type=hdris" in [p for p, _ua in api]
            and f"/files/{SKY}" in [p for p, _ua in api]), api
    assert dl and cdn and all(ua.startswith("blender-mcp/") for _p, ua in api + dl + cdn)
    # Everything it reached was one of Poly Haven's hosts on 443; the rest was refused and
    # recorded; the run's events count each host reached.
    (g,) = gates
    assert set(g.reached()) == {f"{h}:443" for h in POLY_HAVEN}
    rows = way_out.rows(run)
    assert {"api.sketchfab.com:443"} == {r["target"] for r in rows if not r["allowed"]}
    reached = next(e for e in events if e.get("control") == "hosts_reached")
    assert set(reached["hosts"]) == set(POLY_HAVEN)
    assert_source(_entry(), "the jail wrote into the pinned source")
