# tests/entries/test_godogen_adapter.py
# Purpose: Checks the godogen entry ("Turn my idea into a playable game"): a skill pack that
#   gives its host agent (Claude Code or Codex) a pinned Godot and a brief. Its manifest and pinned
#   source (unchanged, MIT, its controls its host's); Godot's downloads pinned to the
#   project's own 4.7.2 builds with only the no-threads web templates kept; the release
#   installer's member filter (zip and tar.xz) and the pack rules for tools; the brief filled
#   in per run; the broker giving the host godogen's source and Godot's installation
#   read-only, `godot` first on PATH, and a display; and, where Godot is installed, the real
#   jail running godogen's own publish.sh and `godot` from PATH.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py godogen
#   claude-code/<model> make-game.

from __future__ import annotations

import hashlib
import io
import shutil
import socket
import subprocess
import tarfile
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry, support
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_release_install import (  # noqa: F401 - fixture
    BASE,
    PROGRAM,
    world,
)
from tests.support.release_standin import zip_bytes

GODOT = "bin/Godot_v4.7.2-stable_linux.x86_64"
RELEASES = "https://github.com/godotengine/godot-builds/releases/download/4.7.2-stable/"
WEB = ("templates/version.txt", "templates/web_nothreads_release.zip",
       "templates/web_nothreads_debug.zip")


def _godogen() -> registry.Entry:
    e = registry.get("godogen")
    assert e is not None, "godogen is not listed in adapters/index.yaml"
    return e


def _doc(**over) -> dict:
    doc = _godogen().manifest.model_dump(by_alias=True, exclude_none=True)
    doc.update(over)
    return doc


def test_godogen_is_a_sound_pack_on_claude_code():
    e = _godogen()
    m = e.manifest
    assert m.kind == "skill-pack" and m.models is None
    assert m.outcome == "Turn my idea into a playable game"
    assert m.upstream.repo == "https://github.com/htdt/godogen"
    assert m.upstream.licence == "MIT" and (e.source_dir / "LICENSE.md").is_file()
    # Unmodified at the pinned commit, and the parts the brief has the host run are there.
    assert e.source_refusal() == ""
    for f in ("publish.sh", "prompts/runtime.md", "engines/godot-gdscript.md"):
        assert (e.source_dir / f).is_file(), f
    assert m.pack.hosts == ("claude-code", "codex") and m.pack.tools == {"godot": GODOT}
    assert packs.problems(e) == []
    host = registry.get("claude-code").manifest
    assert m.controls == host.controls and m.risk.tier == "R1" == m.pack.tier
    # Its own outputs: the project (a code change), the playable web build, a screenshot.
    point = m.entry_points[0]
    assert point.uses == "change"
    kinds = {o.name: (o.kind, o.glob, o.required) for o in point.outputs}
    assert kinds == {"game": ("files", "", True),
                     "build": ("game-build", "web/index.html", True),
                     "screenshot": ("image", "screenshot.png", False)}
    assert m.sandbox.needs == ("display",) and m.compute.gpu == "optional"


def test_its_godot_is_the_projects_own_472_build_with_only_the_web_templates():
    i = _godogen().manifest.install
    assert i.method == "release" and i.program == GODOT
    build = i.release["linux-x64"]
    # Checked against Godot's published SHA512-SUMS.txt when pinned.
    assert build.url == RELEASES + "Godot_v4.7.2-stable_linux.x86_64.zip"
    assert build.sha256 == "cadd3204e728a35d3f13adb7fd0d7902636b79f6b95c40c265eb73b6c35329e4"
    (templates,) = i.data
    assert templates.url == RELEASES + "Godot_v4.7.2-stable_export_templates.tpz"
    assert templates.sha256 == \
        "f298490b8d44d934be425a5a65a51bf15f422428b229a06a6e11d9ffea248011"
    assert templates.only == WEB and templates.strip == 1 and templates.to == "templates"


@pytest.mark.parametrize("change,error", [
    ({"install": {"method": "none"}}, "installs them as a release"),
    ({"pack": {"hosts": ["claude-code"], "tools": {"godot": "bin/other"},
               "brief": "brief.md"}}, "must be one of its tools"),
    ({"pack": {"hosts": ["claude-code"], "tools": {"Godot Engine": GODOT}}}, "command name"),
    ({"pack": {"hosts": ["claude-code"], "tools": {"godot": "../godot"}}}, "inside"),
    ({"pack": {"hosts": ["claude-code"]}}, "at least one skill"),
])
def test_a_pack_with_tools_that_breaks_a_rule_is_refused(change, error):
    with pytest.raises(ValueError, match=error):
        manifest.EntryManifest.model_validate(_doc(**change))


def test_a_download_names_only_members_of_an_archive():
    d = {"url": RELEASES + "x.tpz", "sha256": "0" * 64}
    with pytest.raises(ValueError, match="only an archive's members"):
        manifest.Download(**d, unpack="file", to="x", only=("a",))
    with pytest.raises(ValueError, match="inside the installation"):
        manifest.Download(**d, unpack="zip", only=("../a",))


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _tar_xz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_a_release_keeps_only_the_members_it_names(world):  # noqa: F811 - the fixture
    program = zip_bytes({"tool": (PROGRAM, 0o100755)})
    bundle = zip_bytes({"templates/web_nothreads_release.zip": (b"web", 0o100644),
                        "templates/version.txt": (b"4.7.2.stable", 0o100644),
                        "templates/android_release.apk": (b"apk" * 1000, 0o100644),
                        "templates/ios.zip": (b"ios", 0o100644)})
    world["rel"].put("/tool/releases/download/v1/tool.zip", program)
    world["rel"].put("/tool/releases/download/v1/templates.tpz", bundle)
    entry = world["write"]({
        "method": "release", "program": "bin/tool",
        "release": {install.platform_key(): {"url": f"{BASE}/tool.zip",
                                             "sha256": _sha(program), "unpack": "zip",
                                             "to": "bin"}},
        "data": [{"url": f"{BASE}/templates.tpz", "sha256": _sha(bundle), "unpack": "zip",
                  "to": "templates", "strip": 1,
                  "only": ["templates/version.txt", "templates/web_nothreads_release.zip"]}]})
    install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert dest is not None
    assert sorted(p.name for p in (dest / "templates").iterdir()) == [
        "version.txt", "web_nothreads_release.zip"]
    assert install.program(entry, dest).read_bytes() == PROGRAM


def test_a_member_list_naming_nothing_in_the_archive_is_refused(world):  # noqa: F811
    program = zip_bytes({"tool": (PROGRAM, 0o100755)})
    world["rel"].put("/tool/releases/download/v1/tool.zip", program)
    entry = world["write"]({
        "method": "release", "program": "tool",
        "release": {install.platform_key(): {"url": f"{BASE}/tool.zip",
                                             "sha256": _sha(program), "unpack": "zip",
                                             "only": ["templates/web.zip"]}}})
    with pytest.raises(InstallError, match="holds none of"):
        install.install(entry, index_url=world["rel"].url)
    assert install.installed(entry) is None


def test_a_tar_xz_release_is_unpacked_with_its_top_folder_left_out(world):  # noqa: F811
    archive = _tar_xz({"blender-5.2.4-linux-x64/blender": PROGRAM,
                       "blender-5.2.4-linux-x64/5.2/datafiles/x": b"data",
                       "blender-5.2.4-linux-x64/readme.html": b"<html>"})
    world["rel"].put("/tool/releases/download/v1/tool.tar.xz", archive)
    entry = world["write"]({
        "method": "release", "program": "blender",
        "release": {install.platform_key(): {"url": f"{BASE}/tool.tar.xz",
                                             "sha256": _sha(archive), "unpack": "tar.xz",
                                             "strip": 1,
                                             "only": ["blender-5.2.4-linux-x64/blender",
                                                      "blender-5.2.4-linux-x64/5.2"]}}})
    install.install(entry, index_url=world["rel"].url)
    dest = install.installed(entry)
    assert (dest / "blender").read_bytes() == PROGRAM
    assert (dest / "5.2" / "datafiles" / "x").read_bytes() == b"data"
    assert not (dest / "readme.html").exists()


def test_the_brief_is_filled_in_for_the_run(tmp_path, monkeypatch):
    e = _godogen()
    inst = tmp_path / "inst"
    (inst / "bin").mkdir(parents=True)
    (inst / GODOT).write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    text = packs.brief(e, tmp_path / "outputs")
    # Its file's header comment is not sent; every place is filled in.
    assert not text.startswith("<!--") and "Used by:" not in text
    assert f"bash {e.source_dir}/publish.sh --engine godot-gdscript --agent claude --out ." \
        in text
    assert f'"{inst.resolve()}/templates/web_nothreads_release.zip"' in text
    assert f"{tmp_path / 'outputs'}/web/index.html" in text
    assert f"{tmp_path / 'outputs'}/screenshot.png" in text
    for token in ("{source}", "{install}", "{outputs}"):
        assert token not in text
    assert text.rstrip().endswith("## The task")


def test_its_tools_must_be_installed_as_pinned(monkeypatch):
    monkeypatch.setattr(install, "installed", lambda entry: None)
    with pytest.raises(ValueError, match="not installed as pinned"):
        packs.tools(_godogen())


def _broker_req(tmp_path: Path, monkeypatch, pack_id: str = "godogen"):
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst / "bin", ws, ptmp):
        d.mkdir(parents=True)
    (inst / GODOT).write_bytes(b"#!/bin/sh\n")
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "claude-code", "pack": pack_id,
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws)]}}
    return b, req, inst


class _Screen:
    def mounts(self):
        return (("--bind", "/tmp/x11", "/tmp/.X11-unix"),)

    def env(self):
        return {"DISPLAY": ":99"}


def test_the_broker_gives_the_host_godot_godogens_source_and_a_display(tmp_path,
                                                                       monkeypatch):
    b, req, inst = _broker_req(tmp_path, monkeypatch)
    cmd, env, _tok = b.command(req, display=_Screen())
    src = str(_godogen().source_dir.resolve())
    i = cmd.index(src)
    assert cmd[i - 1] == "--ro-bind" and cmd[i + 1] == src
    j = cmd.index(str(inst.resolve()))
    assert cmd[j - 1] == "--ro-bind"
    k = cmd.index(f"{packs.TOOLS_INSIDE}/godot")
    assert cmd[k - 2:k] == ["--symlink", str((inst / GODOT).resolve())]
    assert env["PATH"].split(":")[0] == packs.TOOLS_INSIDE
    assert env["DISPLAY"] == ":99" and "/tmp/.X11-unix" in cmd
    # The host's own entry needs no display: it is godogen's need that asks for one.
    with pytest.raises(broker.Refused, match="virtual display"):
        b.command(req)


def test_a_host_without_a_pack_gets_no_godot(tmp_path, monkeypatch):
    b, req, _inst = _broker_req(tmp_path, monkeypatch, pack_id="")
    cmd, env, _tok = b.command(req)
    assert f"{packs.TOOLS_INSIDE}/godot" not in cmd
    assert not env["PATH"].startswith(packs.TOOLS_INSIDE)


def test_where_godogen_works_is_where_claude_code_and_a_display_do():
    m = _godogen().manifest
    host = registry.get("claude-code").manifest
    for c in manifest.CONNECTIONS:
        if support.refusal(m, c):
            continue
        assert not support.refusal(host, c), c
    # Not on a saved machine (its manifest says local only).
    assert support.refusal(m, "api_key", "remote")


def _jail_ready() -> bool:
    from harness.runtime import display

    e = registry.get("godogen")
    return (e is not None and shutil.which("bwrap") is not None
            and install.installed(e) is not None and display.server() is not None)


# The real broker, jail and display: the host's jail runs godogen's own publish.sh from its
# read-only source and the pinned Godot from PATH, and Godot sees the display.
@pytest.mark.skipif(not _jail_ready(), reason="godogen, Xvfb or bubblewrap is not installed")
def test_the_jail_runs_godogens_publisher_and_the_pinned_godot(tmp_path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    relay = socket.socket(socket.AF_UNIX)
    relay.bind(str(ptmp / "relay.sock"))
    src = _godogen().source_dir
    script = (f"bash {src}/publish.sh --engine godot-gdscript --agent claude --out . && "
              "test -f CLAUDE.md && test -f godot-gdscript.md && command -v godot && "
              "godot --headless --version && echo display=$DISPLAY && "
              f"touch {src}/x 2>/dev/null || echo source-read-only")
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "godogen", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", script], "env": {"HOME": str(run)},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    screen = b.display_for(req)
    assert screen is not None
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=120, check=False)
    finally:
        screen.close()
        relay.close()
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = proc.stdout
    assert f"{packs.TOOLS_INSIDE}/godot" in out and "4.7.2.stable.official" in out
    assert "display=:99" in out and "source-read-only" in out
    assert _godogen().source_refusal() == ""
