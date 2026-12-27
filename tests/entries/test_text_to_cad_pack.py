# tests/entries/test_text_to_cad_pack.py
# Purpose: Checks the text-to-cad entry ("Design a part"): a skill pack that brings an engine.
#   Its manifest and pinned source (unchanged, MIT, its controls its hosts'); its engine as
#   a hash-locked Python environment of the project's own wheels of the release, whose
#   Python and skills are byte for byte the pinned source's; its `cad` command on its host's
#   PATH, its MCP server's viewer tools only, its telemetry, version check and updates off by
#   its own settings (manifest pack.env, which may never set one of Haskap's or a control's);
#   its brief; and, where it is installed, the pinned Codex in the real jail and display
#   against a stand-in model: `cad doctor`, a bracket built in its CAD server, exported as
#   STEP, GLB and STL and drawn as a snapshot; and its own MCP server in the jail, whose every
#   tool (pinned by name and arguments) takes no code.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py text-to-cad
#   claude-code/<model> design.

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, manifest, packs, registry
from harness.runtime import winsock_unix
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
VIEWER_TOOLS = ("cad_show", "cad_view", "cad_screenshot")
# How many times longer the real jail may take on Windows: each launch there sets access lists
# on what it is given, waiting its turn with every other launch on this PC.
SLOW = 4 if sys.platform == "win32" else 1
SWITCHES = {"CAD_TELEMETRY": "0", "DO_NOT_TRACK": "1", "CAD_UPDATE_CHECK": "0"}
# Each wheel's packages, and where each is in the pinned source.
PACKAGES = {"cad": "packages/cad/src/cad", "cadgen": "packages/cad/src/cadgen",
            "cad_mcp": "packages/cad-mcp/src/cad_mcp",
            "cad_server": "packages/cad-server/src/cad_server"}


def _entry() -> registry.Entry:
    e = registry.get("text-to-cad")
    assert e is not None, "text-to-cad is not listed in adapters/index.yaml"
    return e


def _doc(**over) -> dict:
    doc = _entry().manifest.model_dump(by_alias=True, exclude_none=True)
    doc.update(over)
    return doc


def test_text_to_cad_is_a_sound_pack_on_claude_code_or_codex():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.outcome == "Design a part"
    assert m.upstream.repo == "https://github.com/earthtojake/text-to-cad"
    assert m.upstream.commit == "337ac4e3c820d37b14eff30f337f82fbf75343c6"
    assert m.upstream.tag == "v0.11.10" and (e.source_dir / "VERSION").read_text(encoding="utf-8").strip() \
        == "0.11.10"
    assert m.upstream.licence == "MIT" and "Thompson Labs LLC" in (
        e.source_dir / "LICENSE").read_text(encoding="utf-8")
    assert_source(e)
    assert packs.problems(e) == []
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    for host in m.pack.hosts:
        assert m.controls == registry.get(host).manifest.controls
    assert m.risk.tier == "R1" == m.pack.tier
    assert m.sandbox.needs == ("display",) and m.network.models == "proxy-only"
    outputs = {o.name: (o.kind, o.glob, o.required) for o in m.entry_points[0].outputs}
    assert outputs == {"change": ("files", "", True),
                       "model": ("3d-model", "part.glb", True),
                       "step": ("cad-model", "part.step", True),
                       "preview": ("image", "preview.png", False)}


# All eight of its skills, and what each needs: the integrations in its environment, OrcaSlicer
# for print3d, PyPI for an environment `cad run` makes on first need, SendCutSend's sources.
def test_it_offers_every_skill_with_what_each_needs():
    e = _entry()
    m = e.manifest
    found = {p.parent.name for p in (e.source_dir / "skills").glob("*/SKILL.md")}
    assert {s.name for s in m.pack.skills} == found and len(found) == 8
    assert {s.path for s in m.pack.skills} == {f"skills/{n}" for n in found}
    text = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    for pin in ("netgen-mesher==", "cad-ccx==", "trimesh==", "mujoco-core==", "mujoco-studio==",
                "coacd==", "kicode==", "kicode-pcb=="):
        assert f"\n{pin}" in text, pin
    (orca,) = m.install.extra["linux-x64"]
    assert orca.url.endswith("/v2.5.3/OrcaSlicer_Linux_AppImage_Ubuntu2404_V2.5.3.AppImage")
    assert m.pack.platform_tools == {
        "linux-x64": {"cad": "venv/bin/cad", "orca-slicer": orca.to},
        "linux-arm64": {"cad": "venv/bin/cad", "orca-slicer": orca.to},
        "darwin-x64": {"cad": "venv/bin/cad"}, "darwin-arm64": {"cad": "venv/bin/cad"},
        "windows-x64": {"cad": "venv/Scripts/cad.exe",
                        "orca-slicer": "orca/orca-slicer.exe"}}
    # The same OrcaSlicer release for Linux arm64 (its AppImage, at the same place) and Windows
    # (its portable build). A Mac runs it in its Linux VM, for its snapshots need a display.
    (arm,), (win,) = m.install.extra["linux-arm64"], m.install.extra["windows-x64"]
    assert arm.url.endswith("/v2.5.3/OrcaSlicer_Linux_AppImage_Ubuntu2404_aarch64_V2.5.3.AppImage")
    assert (arm.unpack, arm.to) == (orca.unpack, orca.to)
    assert win.url.endswith("/v2.5.3/OrcaSlicer_Windows_V2.5.3_x64_portable.zip")
    assert (win.unpack, win.to) == ("zip", "orca") and "display" in m.sandbox.needs
    assert "\npy-lib3mf==" in text and "linux-arm64" in m.compute.platforms
    assert m.pack.tools == {} and "windows-x64" in m.compute.platforms
    assert m.pack.env["APPIMAGE_EXTRACT_AND_RUN"] == "1" and m.pack.python == "venv"
    assert m.network.hosts == ("pypi.org", "files.pythonhosted.org", "cdn.sendcutsend.com")
    sources = (e.source_dir / "skills/sendcutsend/references/official-sources.md").read_text(
        encoding="utf-8")
    assert "https://cdn.sendcutsend.com/specs/" in sources


def test_its_engine_is_hash_locked_wheels_of_the_release():
    e = _entry()
    i = e.manifest.install
    assert (i.method, i.lockfile, i.python, i.source_use) == (
        "pip-venv", "requirements.lock", "3.13", "path")
    text = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    reqs = [r.split()[0] for r in text.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("--hash=sha256:" in r for r in text.replace("\\\n", " ").splitlines()
                        if r.strip() and not r.lstrip().startswith("#"))
    for pin in ("cad==0.11.10", "cad-server==0.11.10", "cad-mcp==0.11.10",
                "build123d==0.13.0", "cadquery-ocp-novtk==8.0.1.1.0"):
        assert pin in reqs, pin
    assert all("==" in r for r in reqs)


def _site() -> Path | None:
    found = install.installed(_entry())
    if found is None:
        return None
    (site,) = install.venv_site_packages(found / "venv")
    return site


@pytest.mark.skipif(_site() is None, reason="text-to-cad is not installed here")
def test_the_wheels_python_and_skills_are_the_pinned_sources():
    site, src = _site(), _entry().source_dir
    checked = 0
    for name, rel in PACKAGES.items():
        for f in (site / name).rglob("*"):
            if not f.is_file() or "__pycache__" in f.parts:
                continue
            inner = f.relative_to(site / name)
            if inner.parts[:2] == ("_runtime", "plugin"):
                # The skills its server hands a plugin: the pinned skills folder's.
                if inner.parts[2] != "skills":
                    continue
                want = src / Path(*inner.parts[2:])
            elif inner.parts[:1] == ("_runtime",):
                # Its built viewer (JavaScript from packages/ui), which a text host is never
                # shown: Haskap's own 3D viewer shows the GLB.
                assert f.suffix != ".py", inner
                continue
            else:
                want = src / rel / inner
            assert want.is_file() and want.read_bytes() == f.read_bytes(), inner
            checked += 1
    assert checked > 300
    assert (site / "cad-lazy-kernel.pth").read_bytes() == (
        src / "packages" / "cad" / "cad-lazy-kernel.pth").read_bytes()


@pytest.mark.skipif(_site() is None, reason="text-to-cad is not installed here")
def test_its_programs_run_from_wherever_the_installation_is():
    found = install.installed(_entry())
    for program in ("cad", "cad-mcp"):
        if sys.platform == "win32":
            # uv's launcher, which runs the python.exe beside it.
            assert (found / "venv" / "Scripts" / f"{program}.exe").is_file(), program
            continue
        head = (found / "venv" / "bin" / program).read_text(encoding="utf-8").splitlines()[:3]
        # A relocatable environment's scripts find their python beside them, never at the
        # temporary folder it was built in.
        assert head[0] == "#!/bin/sh" and ".tmp" not in "\n".join(head), program


def test_a_python_environment_is_made_relocatable(tmp_path, monkeypatch):
    import subprocess

    asked = []

    def ran(argv, **kw):
        asked.append(argv[1:])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(install.subprocess, "run", ran)
    install._venv_into(_entry(), tmp_path / "uv", tmp_path / "env", tmp_path)
    assert asked[0][:3] == ["venv", "--quiet", "--relocatable"]
    assert asked[1][:2] == ["pip", "install"] and "--require-hashes" in asked[1]


@pytest.mark.parametrize("key", [
    "PATH", "HOME", "DISPLAY", "HASKAP_RISK_SOCKET", "LD_PRELOAD", "PYTHONPATH",
    "HTTPS_PROXY", "no_proxy", "OPENAI_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CONFIG_DIR",
    "CODEX_HOME", "XDG_STATE_HOME", "GIT_SSH_COMMAND", "SSL_CERT_FILE", "NODE_OPTIONS",
    "CAD_SERVER_URL", "SOME_TOKEN", "BAD-NAME"])
def test_pack_env_may_never_set_one_of_haskaps_or_a_controls(key):
    pack = dict(_doc()["pack"], env={key: "x"})
    with pytest.raises(ValueError, match="pack.env"):
        manifest.EntryManifest.model_validate(_doc(pack=pack))


def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    (inst / "venv" / "bin").mkdir(parents=True)
    for program in ("python", "python3", "cad", "cad-mcp"):
        (inst / "venv" / "bin" / program).write_bytes(b"#!/bin/sh\n")
    if sys.platform == "win32":
        (inst / "venv" / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
        (inst / "venv" / "Scripts").mkdir()
        for program in ("python", "cad", "cad-mcp"):
            (inst / "venv" / "Scripts" / f"{program}.exe").write_bytes(b"MZ")
    (inst / "orca").mkdir()
    (inst / "orca" / "OrcaSlicer.AppImage").write_bytes(b"\x7fELF")
    (inst / "orca" / "orca-slicer.exe").write_bytes(b"MZ")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def test_its_server_has_only_viewer_tools_and_its_switches_off(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    (srv,) = packs.mcp_servers(_entry()).values()
    scripts = install.venv_bin(inst / "venv")
    exe = ".exe" if sys.platform == "win32" else ""
    assert srv["command"] == str(scripts / f"cad-mcp{exe}") and srv["args"] == []
    assert srv["env"] == {**SWITCHES, "CAD_MCP_PRESENTATION": "text"}
    assert tuple(srv["tools"]) == VIEWER_TOOLS and srv["code_tools"] == {}
    _root, tools = packs.tools(_entry())
    slicer = "orca-slicer.exe" if sys.platform == "win32" else "OrcaSlicer.AppImage"
    orca = (("orca-slicer", (inst / "orca" / slicer).resolve()),) \
        if sys.platform != "darwin" else ()
    assert tools == (("cad", (scripts / f"cad{exe}").resolve()), *orca)


def test_the_brief_says_how_to_build_and_deliver_offline(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    text = packs.brief(_entry(), tmp_path / "out")
    assert "<!--" not in text and "{outputs}" not in text
    for said in ("cad doctor", "cad run", "orca-slicer --appimage-extract", "from PyPI",
                 f"{(tmp_path / 'out').as_posix()}/part.step",
                 f"{(tmp_path / 'out').as_posix()}/part.glb", f"{(tmp_path / 'out').as_posix()}/preview.png"):
        assert said in text, said
    assert "curl" in text and "refused" in text


@pytest.mark.skipif(sys.platform == "darwin",
                    reason="needs a virtual X display: on a Mac it runs in this Mac's Linux "
                           "VM, and natively is refused (test_sandbox_needs)")
def test_the_broker_gives_the_host_cad_and_its_switches_never_over_the_hosts(
        tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    ws, ptmp = tmp_path / "run" / "ws", tmp_path / "ptmp"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ptmp / "relay.sock").touch()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    # (On Windows a program of the run's own: Windows has no /bin/true, and the jail is only
    # built here, never started.)
    true = "/bin/true"
    if sys.platform == "win32":
        (ws / "true.exe").write_bytes(b"MZ")
        true = str(ws / "true.exe")
    req = {"op": "launch", "entry": "claude-code", "pack": "text-to-cad",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [true], "env": {"DO_NOT_TRACK": "host's"},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}

    class Screen:
        def mounts(self):
            return ()

        def env(self):
            return {"DISPLAY": ":99"}

    if sys.platform == "win32":
        _on_windows(b, req, inst)
        return
    cmd, env, _tok = b.command(req, display=Screen())
    pairs = list(zip(cmd, cmd[1:], cmd[2:], strict=False))
    assert ("--symlink", str((inst / "venv" / "bin" / "cad").resolve()),
            f"{packs.TOOLS_INSIDE}/cad") in pairs
    src = str(_entry().source_dir.resolve())
    assert ("--ro-bind", src, src) in pairs
    assert env["PATH"].startswith(packs.TOOLS_INSIDE + ":")
    assert env["CAD_TELEMETRY"] == "0" and env["CAD_UPDATE_CHECK"] == "0"
    assert env["DO_NOT_TRACK"] == "host's" and env["DISPLAY"] == ":99"
    # Without its display it does not start.
    with pytest.raises(broker.Refused, match="virtual display"):
        b.command(req)
    # A host run without the pack gets none of it.
    _cmd, bare, _tok = b.command({**req, "pack": ""}, display=Screen())
    assert "CAD_TELEMETRY" not in bare and packs.TOOLS_INSIDE not in bare["PATH"]


# Windows: the host's cad is its install's own cad.exe, shown at the pack's tools place and first
# on its PATH; the pinned source and the install are read, never written; its switches are
# given; it needs a desktop of its own; a run without the pack gets none of it.
def _on_windows(b, req: dict, inst: Path) -> None:
    from harness.runtime import display

    real = lambda p: os.path.normcase(os.path.realpath(p))
    _cmd, env, _tok = b.command(req, display=display.WindowsDesktop())
    plan = b._commanded[-1].win.plan
    scripts = inst / "venv" / "Scripts"
    shown = {a: real(r) for a, r in plan["aliases"]}
    assert shown.get(f"{packs.TOOLS_INSIDE}/cad") == real(scripts / "cad.exe"), shown
    assert real(env["PATH"].split(";")[0]) == real(scripts)
    grants = {real(p): a for p, a in plan["grants"]}
    assert grants.get(real(_entry().source_dir)) == "read" and grants.get(real(inst)) == "read"
    assert env["CAD_TELEMETRY"] == "0" and env["CAD_UPDATE_CHECK"] == "0"
    assert env["DO_NOT_TRACK"] == "host's"
    with pytest.raises(broker.Refused, match="virtual display"):
        b.command(req)
    _cmd, bare, _tok = b.command({**req, "pack": ""}, display=display.WindowsDesktop())
    assert "CAD_TELEMETRY" not in bare and str(scripts) not in bare["PATH"]


def _ready() -> bool:
    from harness.runtime import display, toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (_site() is not None and toolchains.codex() is not None
            and (sys.platform == "win32" or display.server() is not None) and _bwrap_works())


# Without Codex: text-to-cad installed, a display (on Windows a desktop of the run's own) and
# the sandbox.
def _jail_ready() -> bool:
    from harness.runtime import display
    from tests.entries.test_run_entry import _bwrap_works

    return (_site() is not None and (sys.platform == "win32" or display.server() is not None)
            and _bwrap_works())


# Haskap's check, standing in: allows everything, keeping what it was shown.
class Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        Checker.asked.append(action.command)
        return risk_checker.Decision(True, "fine")


BRACKET = '''import build123d as bd
from cad import model


@model
def bracket():
    body = bd.Box(40, 20, 6) - bd.Cylinder(4, 6)
    body.label = "bracket"
    return body


if __name__ == "__main__":
    bracket()
'''

# What the stand-in model asks its shell to do, as the brief says: register the
# installation, build, export and draw it, and show its switches.
BUILD = ("cad doctor >/dev/null 2>&1; cad run bracket.py > built.txt 2>&1; "
         "ID=$(sed -n 's/^ *id: \\([0-9a-f-]*\\).*/\\1/p' built.txt | head -1); "
         "cad model export \"$ID\" {out}/part.step {out}/part.glb {out}/part.stl "
         "&& cad model snapshot \"$ID\" {out}/preview.png; "
         "echo \"rc=$? id=$ID tel=$CAD_TELEMETRY upd=$CAD_UPDATE_CHECK dnt=$DO_NOT_TRACK\"; "
         "cad stop >/dev/null 2>&1")
# On Windows Codex's shell is Windows PowerShell (its default there): the same steps as a model
# writes them for it.
if sys.platform == "win32":
    BUILD = ("cad doctor *> $null; cad run bracket.py *> built.txt; "
             "$ID = (Select-String -Path built.txt -Pattern '^ *id: ([0-9a-f-]+)' | "
             "Select-Object -First 1).Matches[0].Groups[1].Value; "
             "cad model export $ID {out}/part.step {out}/part.glb {out}/part.stl; "
             "if ($?) {{ cad model snapshot $ID {out}/preview.png }}; "
             "$rc = if ($?) {{ 0 }} else {{ 1 }}; "
             "\"rc=$rc id=$ID tel=$env:CAD_TELEMETRY upd=$env:CAD_UPDATE_CHECK "
             "dnt=$env:DO_NOT_TRACK\"; cad stop *> $null")


# The real broker, jail and display, the pinned Codex against the Responses stand-in: its
# brief and skill are offered, `cad` is first on its PATH, and the bracket is built in
# text-to-cad's own CAD server, exported and drawn, offline, with its switches off.
@pytest.mark.skipif(not _ready(), reason="Codex, text-to-cad, Xvfb or bubblewrap is missing")
def test_codex_jailed_designs_a_bracket_with_text_to_cad(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.support.standin_responses import Responses, call, text, waiting

    out, ws = tmp_path / "out", tmp_path / "ws"
    ws.mkdir()
    (ws / "bracket.py").write_text(BRACKET, encoding="utf-8")
    steps = [call("exec_command", {"cmd": BUILD.format(out=out.as_posix()), "yield_time_ms": 300000}),
             text("Done: the bracket is in part.step, part.glb and part.stl.")]
    # (Its output asked for until the build has ended: a slow computer's takes over the 30
    # seconds Codex waits for a command.)
    stand = Responses(waiting(steps))
    task = tmp_path / "task.md"
    task.write_text("Design a 40 x 20 x 6 mm bracket with an 8 mm hole.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "text-to-cad", "design", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    first = stand.responses()[0]["body"]
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = str(results[-1].get("output")) if results else ""
    assert outcome.status == "completed", (outcome, said[-2000:])
    assert "rc=0" in said and "tel=0 upd=0 dnt=1" in said, said[-2000:]
    # Its brief, and its skill offered where Codex looks for skills.
    assert "cad doctor" in str(first) and "/cad/SKILL.md" in str(first)
    assert (out / "part.step").read_bytes().startswith(b"ISO-10303-21;")
    assert (out / "part.glb").read_bytes()[:4] == b"glTF"
    assert (out / "part.stl").stat().st_size > 1000
    assert (out / "preview.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert any("cad run bracket.py" in c for c in Checker.asked)
    assert_source(_entry(), "the jail wrote into the pinned source")
    assert not os.path.exists(_entry().source_dir / "packages" / "cad" / "src" / "cad"
                              / "__pycache__")


CAD_MCP_CLIENT = r'''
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
                      "clientInfo": {"name": "codex-mcp-client", "version": "0"}})
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
print(json.dumps(rpc(2, "tools/list", {})))
print(json.dumps(rpc(3, "tools/call", {"name": "cad_http", "arguments": {
    "method": "POST", "url": "/api/v1/look", "body": ""}})))
p.stdin.close()
p.wait(60)
'''


# Every tool text-to-cad's own MCP server lists to Codex (its app's catalog: its viewer tabs,
# and the viewer page's own tools), by the arguments each takes: none takes code. A release
# that adds one fails here, to be offered checked.
CAD_MCP_TOOLS = {
    "cad_home": set(), "cad_tab": set(), "cad_file": {"file"}, "cad_open": {"source"},
    "cad_show": {"source", "view"}, "cad_view": set(), "cad_screenshot": {"view"},
    "cad_sync": {"view", "surface", "model", "focused", "closed", "state", "watch", "app"},
    "cad_capture_reply": {"requestId", "png", "error", "app"},
    "cad_http": {"method", "url", "headers", "body"}}


# The real broker and jail: text-to-cad's own MCP server, started as Codex starts it (its text
# presentation, its switches off), lists exactly the tools above, none of which runs code: its
# model scripts run only through the `cad` command, each call checked (the Codex test above).
# The viewer page's own tools refuse the agent (they need the page's capability).
@pytest.mark.skipif(not _jail_ready(), reason="text-to-cad, a display or the sandbox is missing")
def test_its_mcp_server_in_the_jail_has_no_tool_that_runs_code(tmp_path):
    import json
    import subprocess

    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ws / "client.py").write_text(CAD_MCP_CLIENT, encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    (srv,) = packs.mcp_servers(_entry()).values()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "codex", "pack": "text-to-cad", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"), srv["command"],
                             *srv["args"]],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"]},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    screen = b.display_for(req)
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=240 * SLOW, check=False)
    finally:
        screen.close()
        relay.close()
    assert proc.returncode == 0, proc.stderr[-2000:]
    listed, page = (json.loads(line) for line in proc.stdout.splitlines()[-2:])
    tools = {t["name"]: set(t["inputSchema"].get("properties") or {})
             for t in listed["result"]["tools"]}
    assert tools == CAD_MCP_TOOLS, tools
    assert page["result"]["isError"], page
    assert_source(_entry(), "the jail wrote into the pinned source")
