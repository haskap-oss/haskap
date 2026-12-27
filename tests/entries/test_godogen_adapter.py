# tests/entries/test_godogen_adapter.py
# Purpose: Checks the godogen entry ("Turn my idea into a playable game"): a skill pack that
#   gives its host agent (Claude Code or Codex) a pinned Godot and a brief. Its manifest and pinned
#   source (unchanged, MIT, its controls its host's); Godot's downloads pinned to the
#   project's own 4.7.2 builds with only the no-threads web templates kept; the release
#   installer's member filter (zip and tar.xz) and the pack rules for tools; the brief filled
#   in per run; the broker giving the host godogen's source and Godot's installation
#   read-only, `godot` first on PATH, and a display; and, where Godot is installed, the real
#   jail running godogen's own publish.sh and `godot` from PATH. Its other targets: each
#   toolchain pinned (Godot .NET and the .NET 9 SDK, Rust and the ALSA and libudev files Bevy
#   links against, Node.js and the Chrome Headless Shell), each target's entry point with a
#   brief of its own, the package registries as its hosts on the run's way out; and, where it
#   is installed, the real jail building and running with each toolchain offline: a crate
#   linking ALSA and libudev from the pinned packages the broker names to its builds
#   (pack.libraries), a Godot C# script built against
#   Godot's own packages and run by Godot .NET, and WebGL drawn in the Chrome Headless Shell.
#   On Windows: each toolchain's own Windows build pinned (ImageMagick's a 7z archive), with a
#   POSIX shell as `bash` and Haskap's `rsync` (shim/rsync.py) for publish.sh, Haskap's
#   `nvidia-smi` (shim/nvidia_smi.py) for rembg's GPU check, its briefs'
#   Windows sections, godogen_assets' sets for Linux alone, and, where it is installed, the real
#   Windows jail running publish.sh and the pinned Godot.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py godogen
#   claude-code/<model> make-game.

from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry, support
from harness.runtime import winsock_unix
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_release_install import (  # noqa: F401 - fixture
    BASE,
    PROGRAM,
    world,
)
from tests.support.release_standin import zip_bytes
from tests.support.sources import assert_source

GODOT = "bin/Godot_v4.7.2-stable_linux.x86_64"
RELEASES = "https://github.com/godotengine/godot-builds/releases/download/4.7.2-stable/"
WIN_GODOT = "bin/Godot_v4.7.2-stable_win64_console.exe"
WEB = ("templates/version.txt", "templates/web_nothreads_release.zip",
       "templates/web_nothreads_debug.zip")


# Its targets' entry points, each with its brief, and the engine godogen's publisher is given.
TARGETS = {"make-game-csharp": ("brief-csharp.md", "godot"),
           "make-game-bevy": ("brief-bevy.md", "bevy"),
           "make-game-threejs": ("brief-threejs.md", "threejs"),
           "make-game-babylon": ("brief-babylon.md", "babylon")}
REGISTRIES = ("index.crates.io", "static.crates.io", "registry.npmjs.org", "api.nuget.org")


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
    assert_source(e)
    for f in ("publish.sh", "prompts/runtime.md", "engines/godot-gdscript.md"):
        assert (e.source_dir / f).is_file(), f
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    assert m.pack.platform_tools["linux-x64"]["godot"] == GODOT
    assert m.pack.platform_tools["windows-x64"]["godot"] == WIN_GODOT
    assert m.platforms == ("linux-x64", "linux-arm64", "windows-x64")
    assert packs.problems(e) == []
    host = registry.get("claude-code").manifest
    assert m.controls == host.controls and m.risk.tier == "R1" == m.pack.tier
    # Its own outputs: the project (a code change), the playable web build, a screenshot.
    point = m.entry_points[0]
    assert point.uses == "change" and point.id == "make-game" and not point.brief
    kinds = {o.name: (o.kind, o.glob, o.required) for o in point.outputs}
    assert kinds == {"game": ("files", "", True),
                     "build": ("game-build", "web/index.html", True),
                     "screenshot": ("image", "screenshot.png", False),
                     "video": ("video", "video.mp4", False)}
    assert m.sandbox.needs == ("display",) and m.compute.gpu == "optional"


def test_its_godot_is_the_projects_own_472_build_with_only_the_web_templates():
    i = _godogen().manifest.install
    assert i.method == "release" and i.program == GODOT
    build = i.release["linux-x64"]
    # Checked against Godot's published SHA512-SUMS.txt when pinned.
    assert build.url == RELEASES + "Godot_v4.7.2-stable_linux.x86_64.zip"
    assert build.sha256 == "cadd3204e728a35d3f13adb7fd0d7902636b79f6b95c40c265eb73b6c35329e4"
    (templates,) = [d for d in i.data if d.url.endswith("export_templates.tpz")]
    assert not build.only
    assert templates.url == RELEASES + "Godot_v4.7.2-stable_export_templates.tpz"
    assert templates.sha256 == \
        "f298490b8d44d934be425a5a65a51bf15f422428b229a06a6e11d9ffea248011"
    assert templates.only == WEB and templates.strip == 1 and templates.to == "templates"


@pytest.mark.parametrize("change,error", [
    ({"install": {"method": "none"}}, "pack.python is its own Python environment"),
    ({"install": {**_godogen().manifest.install.model_dump(by_alias=True, exclude_none=True),
                  "programs": {}},
      "pack": {"hosts": ["claude-code"], "tools": {"godot": "bin/other"},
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


# Makes ``inst`` a stand-in installation holding each of godogen's tools on this computer.
def _tools_in(inst: Path) -> None:
    py = install.venv_bin(inst / "venv") / ("python.exe" if sys.platform == "win32" else "python3")
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_bytes(b"#!/bin/sh\n")
    p = _godogen().manifest.pack
    for rel in (*p.tools.values(), *p.platform_tools.get(install.platform_key(), {}).values()):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_bytes(b"#!/bin/sh\n")
    for rel in _godogen().manifest.pack.libraries:
        (inst / rel / "pkgconfig").mkdir(parents=True, exist_ok=True)


def test_the_brief_is_filled_in_for_the_run(tmp_path, monkeypatch):
    e = _godogen()
    inst = tmp_path / "inst"
    _tools_in(inst)
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    text = packs.brief(e, tmp_path / "outputs")
    # Its file's header comment is not sent; every place is filled in.
    assert not text.startswith("<!--") and "Used by:" not in text
    assert f"bash {e.source_dir.as_posix()}/publish.sh --engine godot-gdscript --agent claude --out ." \
        in text
    assert f'"{inst.resolve().as_posix()}/templates/web_nothreads_release.zip"' in text
    assert f"{(tmp_path / 'outputs').as_posix()}/web/index.html" in text
    assert f"{(tmp_path / 'outputs').as_posix()}/screenshot.png" in text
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
    _tools_in(inst)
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


# These check a bubblewrap command line, which a Windows jail is not: there its real jail is
# checked instead (test_the_windows_jail_runs_godogens_publisher_and_the_pinned_godot).
LINUX_ONLY = pytest.mark.skipif(sys.platform == "win32",
                                reason="checks a bubblewrap command line; Windows' jail is "
                                       "checked by its own test below")


@LINUX_ONLY
@pytest.mark.skipif(sys.platform == "darwin",
                    reason="needs a virtual X display: on a Mac it runs in this Mac's Linux "
                           "VM, and natively is refused (test_sandbox_needs)")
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


@LINUX_ONLY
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
    # Not on a machine (its manifest says local only).
    assert support.refusal(m, "api_key", "machine")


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
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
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
    assert_source(_godogen())


def test_its_targets_toolchains_are_pinned_and_open_source():
    m = _godogen().manifest
    extra = {d.url.rsplit("/", 1)[1]: d for d in m.install.extra["linux-x64"]}
    assert set(extra) == {
        "Godot_v4.7.2-stable_mono_linux_x86_64.zip", "dotnet-sdk-9.0.319-linux-x64.tar.gz",
        "rustc-1.99.1-x86_64-unknown-linux-gnu.tar.xz",
        "rust-std-1.99.1-x86_64-unknown-linux-gnu.tar.xz",
        "cargo-1.99.1-x86_64-unknown-linux-gnu.tar.xz",
        "rustfmt-1.99.1-x86_64-unknown-linux-gnu.tar.xz",
        # What Bevy's builds link against: conda-forge's builds, for any Linux.
        "alsa-lib-1.2.16.1-h7cc23a3_1.conda", "libudev-263-h26e0ef7_0.conda",
        "libudev1-263-h26e0ef7_0.conda", "wayland-1.26.0-hc1c935e_2.conda",
        "libxkbcommon-1.13.3-h59c2f34_0.conda", "libffi-3.7.0-h81df57d_1.conda",
        "libxcb-1.17.0-hb83e432_3.conda", "xorg-libxau-1.0.12-h7cc23a3_2.conda",
        "xorg-libxdmcp-1.1.5-h7cc23a3_2.conda",
        "node-v24.21.0-linux-x64.tar.xz", "chrome-headless-shell-linux64.zip",
        # asset-gen's tools: FFmpeg (Haskap's own pin), ImageMagick, and Tripo's CLI with its
        # dependencies.
        "portable_ffmpeg_full-0.5.0-py3-none-manylinux_2_28_x86_64.whl",
        "ImageMagick-7.1.2-35-gcc-x86_64.AppImage", "tripo-cli-0.11.2.tgz", "core-1.6.0.tgz",
        "prompts-1.9.0.tgz", "commander-15.1.0.tgz", "fast-string-truncated-width-3.0.3.tgz",
        "fast-string-width-3.0.2.tgz", "fast-wrap-ansi-0.2.2.tgz", "picocolors-1.1.1.tgz",
        "sisteransi-2.0.0.tgz", "undici-6.29.1.tgz", "yaml-2.9.1.tgz",
        # PortAudio's source, built at install for lipsync's environment.
        "v19.7.0.tar.gz"}
    (pa, pc) = m.install.builds["linux-x64"]
    assert pc.source == "sysroot/usr" and pc.makes == ("sysroot/usr/lib/pkgconfig/alsa.pc",)
    assert pa.source == extra["v19.7.0.tar.gz"].to and "portaudio/libportaudio.so.2" in pa.makes
    assert "-Wl,-soname,libportaudio.so.2" in pa.steps[0][2] and "alsa" not in pa.steps[0][2]
    assert m.install.environments["assets-lipsync"].preload == (
        "{install}/portaudio/libportaudio.so.2",)
    # godogen_assets has no licence: none of it is installed with godogen (an optional data
    # set the person says yes to first, tests/entries/test_pack_checkout.py).
    # Rust's components unpacked together into one sysroot; the packages Bevy links against
    # beside it, never over the system's.
    assert {d.to for n, d in extra.items() if n.startswith(("rust", "cargo"))} == {"rust"}
    assert all(d.strip == 2 for n, d in extra.items() if n.startswith(("rust", "cargo")))
    assert {d.to for d in extra.values() if d.url.endswith(".conda")} == {"sysroot/usr"}
    # Node.js and the Chrome Headless Shell are the pins Haskap's other entries use.
    excalidraw = {d.url: d.sha256 for d in registry.get("excalidraw-cli").manifest.install.extra["linux-x64"]}
    for n in ("node-v24.21.0-linux-x64.tar.xz", "chrome-headless-shell-linux64.zip"):
        assert excalidraw[extra[n].url] == extra[n].sha256
    for plat in ("linux-x64", "windows-x64"):
        tools = {**m.pack.tools, **m.pack.platform_tools[plat]}
        for name in ("godot", "godot-mono", "dotnet", "cargo", "rustc", "rustfmt", "cargo-fmt",
                     "node", "npm", "npx", "chrome-headless-shell", "ffmpeg", "magick", "tripo"):
            assert name in tools, (plat, name)
    assert m.pack.env["CARGO_BUILD_JOBS"] == "2" and m.compute.memory_mb == 8192
    assert m.pack.env["DOTNET_CLI_TELEMETRY_OPTOUT"] == "1"
    # The game's own libraries come from the package registries; asset-gen's paid APIs through the
    # public-web way out.
    assert m.network.hosts == REGISTRIES and m.network.web == "public"


@pytest.mark.parametrize("point_id", sorted(TARGETS))
def test_each_targets_brief_publishes_its_engine_and_is_filled_in(tmp_path, monkeypatch,
                                                                  point_id):
    e = _godogen()
    inst = tmp_path / "inst"
    _tools_in(inst)
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    point = next(p for p in e.manifest.entry_points if p.id == point_id)
    brief, engine = TARGETS[point_id]
    assert point.brief == brief and point.uses == "change"
    text = packs.brief(e, tmp_path / "outputs", point=point)
    assert f"bash {e.source_dir.as_posix()}/publish.sh --engine {engine} --agent claude --out ." in text
    assert f"{(tmp_path / 'outputs').as_posix()}/screenshot.png" in text
    for token in ("{source}", "{install}", "{outputs}"):
        assert token not in text
    assert not text.startswith("<!--") and text.rstrip().endswith("## The task")
    if point_id == "make-game-bevy":
        assert ".cargo" not in text
        found = "Bevy uses Windows' own libraries" if sys.platform == "win32" \
            else "already found by its builds"
        assert found in text
    if point_id in ("make-game-threejs", "make-game-babylon"):
        assert f"--outDir {(tmp_path / 'outputs').as_posix()}/web" in text
        assert {o.glob for o in point.outputs if o.kind == "game-build"} == {"web/index.html"}
    if point_id == "make-game-babylon":
        # Havok, as godogen's Babylon.js guide uses it (its npm package, MIT).
        assert "@babylonjs/havok" in text and "Not Havok" not in text
    # The GDScript entry point keeps the pack's own brief.
    gd = packs.brief(e, tmp_path / "outputs", point=e.manifest.entry_points[0])
    assert "--engine godot-gdscript" in gd


# conda-forge's pkg-config files name the folder each was built in: its install step makes each
# name the folder it is in, as godogen's and Game Dev Skills' builds read them.
@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell step, for Linux")
@pytest.mark.parametrize("pack_id", ["godogen", "gamedev-skills"])
def test_its_libraries_pkg_config_files_name_their_own_folder(tmp_path, pack_id):
    built = "/home/conda/feedstock_root/build_artifacts/alsa_1/_h_env_placehold_placehold_pl"
    pc = tmp_path / "lib" / "pkgconfig" / "alsa.pc"
    pc.parent.mkdir(parents=True)
    pc.write_text(f"prefix={built}\nexec_prefix={built}\nlibdir=${{exec_prefix}}/lib\n"
                  f"Libs: -L${{libdir}} -L{built}/lib -lasound\n", encoding="utf-8")
    builds = registry.get(pack_id).manifest.install.builds
    steps = {b.steps for bs in builds.values() for b in bs if b.source == "sysroot/usr"}
    [[step]] = steps
    subprocess.run(list(step), cwd=tmp_path, check=True, timeout=30)
    here = "${pcfiledir}/../.."
    assert pc.read_text(encoding="utf-8") == (
        f"prefix={here}\nexec_prefix={here}\nlibdir=${{exec_prefix}}/lib\n"
        f"Libs: -L${{libdir}} -L{here}/lib -lasound\n")


@LINUX_ONLY
@pytest.mark.skipif(sys.platform == "darwin",
                    reason="needs a virtual X display: on a Mac it runs in this Mac's Linux "
                           "VM, and natively is refused (test_sandbox_needs)")
def test_the_broker_names_its_libraries_to_the_hosts_builds(tmp_path, monkeypatch):
    b, req, inst = _broker_req(tmp_path, monkeypatch)
    lib = (inst / "sysroot" / "usr" / "lib").resolve()
    req["plan"]["env"] = {"PKG_CONFIG_PATH": "/host/pc"}
    _cmd, env, _tok = b.command(req, display=_Screen())
    # After the host's own, never before; never where programs are loaded from.
    assert env["PKG_CONFIG_PATH"] == f"/host/pc:{lib}/pkgconfig"
    assert env["LIBRARY_PATH"] == str(lib) and "LD_LIBRARY_PATH" not in env
    # A folder this installation does not have (another computer's) is not named; one that
    # leads out of the installation is refused.
    shutil.rmtree(inst / "sysroot")
    _cmd, env, _tok = b.command(req, display=_Screen())
    assert env["PKG_CONFIG_PATH"] == "/host/pc" and "LIBRARY_PATH" not in env
    (tmp_path / "outside").mkdir()
    (inst / "sysroot" / "usr").mkdir(parents=True)
    (inst / "sysroot" / "usr" / "lib").symlink_to(tmp_path / "outside")
    with pytest.raises(broker.Refused, match="not in its installation"):
        b.command(req, display=_Screen())


@pytest.mark.parametrize("libraries,error", [
    (["../lib"], "inside the installation"), (["lib", "lib"], "twice")])
def test_a_packs_libraries_must_be_its_own_folders(libraries, error):
    pack = dict(_doc()["pack"], libraries=libraries)
    with pytest.raises(ValueError, match=error):
        manifest.EntryManifest.model_validate(_doc(pack=pack))


def test_only_a_packs_entry_point_has_a_brief_of_its_own():
    with pytest.raises(ValueError, match="only a skill pack's entry point"):
        manifest.EntryPoint(id="x", argv=("x",), brief="b.md",
                            outputs=({"name": "o", "kind": "files"},))
    with pytest.raises(ValueError, match="inside the installation"):
        manifest.EntryPoint(id="x", uses="change", brief="../b.md",
                            outputs=({"name": "o", "kind": "files"},))


# A run of each target gives its host's one way out the package registries, beside the host's,
# and its host the target's own brief before the task.
@pytest.mark.parametrize("point_id", sorted(TARGETS))
def test_a_targets_run_reaches_the_registries_with_its_own_brief(tmp_path, monkeypatch,
                                                                 point_id):
    from types import SimpleNamespace

    from harness.entries import run as entry_run
    from harness.entries.contract import LaunchPlan
    from harness.runtime import proxy

    inst = tmp_path / "inst"
    _tools_in(inst)
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    seen = {}

    class Stop(Exception):
        pass

    def way_out(m, conn, gated, tmp, emit, grant_id, proxy_port, **kw):
        seen.update(kw)
        raise Stop

    def prepare(ctx):
        seen["task"] = Path(ctx.inputs["task"]).read_text(encoding="utf-8")
        return LaunchPlan(argv=("/bin/true",), env={}, chdir=tmp_path)

    monkeypatch.setattr(entry_run, "_way_out", way_out)
    monkeypatch.setattr(entry_run, "_model_grant", lambda *a, **k: ("hx-t", "grant-t"))
    # The way out is the question here, not the display: a computer without Xvfb or
    # bubblewrap still runs this test.
    from harness.runtime import display

    monkeypatch.setattr(display, "problem", lambda: "")
    # The run asks about godogen_assets once (its having no licence) and goes on at once
    # without it, on the paid APIs.
    from harness import paths
    from harness.entries import ask_person

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(ask_person, "question_max_s", lambda: 0)
    # A computer with none of its optional data yet: a data store of the test's own, empty
    # (the person's, in the pinned installation, may hold godogen_assets and read only), and
    # the sets its first use would download recorded, not fetched.
    fetched: list[str] = []
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    monkeypatch.setattr(install, "fetch_optional",
                        lambda entry, name, data_url="": fetched.append(name))
    task = tmp_path / "task.md"
    task.write_text("Make a tiny game.\n", encoding="utf-8")
    with pytest.raises(Stop):
        entry_run.run_entry(
            "godogen", point_id, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=1, provider="anthropic", workspace=tmp_path, outputs_dir=tmp_path / "o",
            scratch=tmp_path / "s", inputs={"task": task}, connection="api_key",
            model="anthropic/claude-haiku-5-5", checker=SimpleNamespace(run_dir=str(tmp_path)),
            broker_path="", runner=SimpleNamespace(prepare=prepare))
    assert seen["extra_hosts"] == REGISTRIES
    from harness.entries import optional_terms

    # (On Windows it is not offered at all: its sets are for Linux alone.)
    assert optional_terms.answer(registry.load_one("godogen"), "godogen-assets") == (
        "" if sys.platform == "win32" else "asked")
    # Neither it nor a set laid out in its checkout is fetched while it is not here.
    assert not {"godogen-assets", "soma-x"} & set(fetched), fetched
    assert f"--engine {TARGETS[point_id][1]} " in seen["task"]
    assert seen["task"].rstrip().endswith("Make a tiny game.")


# Runs ``script`` with /bin/sh in godogen's host's real jail (the pinned toolchains on PATH,
# its source and installation read-only, a display), offline, in working folder ``ws``.
# Returns: The finished process.
def _jailed(tmp_path: Path, script: str, timeout: int = 600,
            headless: bool = False) -> subprocess.CompletedProcess:
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ptmp.mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "godogen", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", script],
                    "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    # ``headless``: tools that need no display (Blender run with -b) get an empty one.
    screen = _NoScreen() if headless else b.display_for(req)
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        return subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        screen.close()
        relay.close()


class _NoScreen:
    def mounts(self):
        return ()

    def env(self):
        return {}

    def start(self):
        pass

    def close(self):
        pass


def _workdir(tmp_path: Path, files: dict[str, str]) -> Path:
    ws = tmp_path / "run" / "ws"
    for name, text in files.items():
        (ws / name).parent.mkdir(parents=True, exist_ok=True)
        (ws / name).write_text(text, encoding="utf-8")
    (tmp_path / "run" / "home").mkdir(parents=True)
    return ws


# A crate of no dependencies that links ALSA and libudev the way Bevy's do (pkg-config from
# its build script) and calls each.
CRATE = {
    "Cargo.toml": '[package]\nname = "berries"\nversion = "0.1.0"\nedition = "2021"\n',
    "build.rs": """use std::process::Command;

fn main() {
    for lib in ["alsa", "libudev"] {
        let out = Command::new("pkg-config").args(["--libs", lib]).output().unwrap();
        assert!(out.status.success(), "pkg-config cannot find {lib}");
        for flag in String::from_utf8(out.stdout).unwrap().split_whitespace() {
            if let Some(name) = flag.strip_prefix("-l") {
                println!("cargo:rustc-link-lib={name}");
            }
        }
    }
}
""",
    "src/main.rs": """use std::ffi::{c_char, c_void, CStr};

extern "C" {
    fn snd_asoundlib_version() -> *const c_char;
    fn udev_new() -> *mut c_void;
}

fn main() {
    let alsa = unsafe { CStr::from_ptr(snd_asoundlib_version()) };
    println!("alsa={}", alsa.to_str().unwrap());
    println!("udev={}", !unsafe { udev_new() }.is_null());
}
""",
}


# The real jail, offline: with nothing set by the host, a build script finds ALSA and libudev
# with pkg-config and links them from the pinned sysroot (pack.libraries, named by the
# broker); the pinned Rust builds, formats and runs it.
@pytest.mark.skipif(not _jail_ready(), reason="godogen, Xvfb or bubblewrap is not installed")
def test_the_jail_builds_a_crate_linking_alsa_and_libudev_with_the_pinned_rust(tmp_path):
    _workdir(tmp_path, CRATE)
    proc = _jailed(tmp_path, "set -e; cargo --version; cargo fmt; cargo fmt --check; "
                             "cargo build --offline -q; ./target/debug/berries")
    assert proc.returncode == 0, (proc.stdout[-2000:], proc.stderr[-3000:])
    assert "cargo 1.99.1" in proc.stdout
    assert "alsa=1.2.15" in proc.stdout and "udev=true" in proc.stdout


CSHARP = {
    "project.godot": ('config_version=5\n\n[application]\n\nconfig/name="Berries"\n'
                      'config/features=PackedStringArray("4.7", "C#")\n\n[dotnet]\n\n'
                      'project/assembly_name="Berries"\n'),
    "Berries.csproj": ('<Project Sdk="Godot.NET.Sdk/4.7.2">\n  <PropertyGroup>\n'
                       "    <TargetFramework>net9.0</TargetFramework>\n"
                       "    <EnableDynamicLoading>true</EnableDynamicLoading>\n"
                       "  </PropertyGroup>\n</Project>\n"),
    "Probe.cs": ("using Godot;\n\npublic partial class Probe : SceneTree\n{\n"
                 "    public override void _Initialize()\n    {\n"
                 '        GD.Print("csharp=" + (6 * 7));\n        Quit();\n    }\n}\n'),
}


# The real jail, offline: the pinned .NET 9 SDK builds a Godot C# project against Godot's own
# packages (from its installation, the only package source given), and Godot's .NET build
# runs its C# script.
@pytest.mark.skipif(not _jail_ready(), reason="godogen, Xvfb or bubblewrap is not installed")
def test_the_jail_builds_and_runs_godot_csharp_with_the_pinned_dotnet(tmp_path):
    inst = install.installed(_godogen()).resolve()
    nupkgs = inst / "mono" / "GodotSharp" / "Tools" / "nupkgs"
    ws = _workdir(tmp_path, {**CSHARP, "NuGet.Config": (
        '<?xml version="1.0" encoding="utf-8"?>\n<configuration>\n  <packageSources>\n'
        f'    <clear />\n    <add key="godot" value="{nupkgs}" />\n'
        "  </packageSources>\n</configuration>\n")})
    proc = _jailed(tmp_path, "set -e; dotnet --version; dotnet build -nologo -v q; "
                             "timeout 120 godot-mono --headless --path . --script res://Probe.cs")
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "9.0.319" in proc.stdout and "csharp=42" in proc.stdout
    assert (ws / ".godot" / "mono").is_dir()


PAGE = ("<html><body><script>const gl = document.createElement('canvas')"
        ".getContext('webgl2'); document.body.textContent = 'webgl=' + "
        "(gl ? gl.getParameter(gl.VERSION) : 'none');</script></body></html>\n")


# The real jail, offline: the pinned Node.js runs, and the pinned Chrome Headless Shell draws
# WebGL 2 in software, as the web targets' captures do.
@pytest.mark.skipif(not _jail_ready(), reason="godogen, Xvfb or bubblewrap is not installed")
def test_the_jail_runs_node_and_webgl_in_the_pinned_chrome(tmp_path):
    _workdir(tmp_path, {"page.html": PAGE})
    proc = _jailed(tmp_path, "set -e; node -e 'console.log(\"node=\" + process.version)'; "
                             "npm --version; timeout 60 chrome-headless-shell --no-sandbox "
                             "--use-angle=swiftshader --enable-unsafe-swiftshader --dump-dom "
                             '"file://$PWD/page.html"')
    assert proc.returncode == 0, (proc.stdout[-2000:], proc.stderr[-2000:])
    assert "node=v24.21.0" in proc.stdout and "11.19.0" in proc.stdout
    assert "webgl=WebGL 2.0" in proc.stdout, proc.stdout[-2000:]


# Its asset-gen skill works as upstream's publish.sh sets it up without a godogen_assets
# checkout (the paid APIs): its Python and tools pinned in the installation, rembg's model
# installed so nothing downloads at run time, Gemini through Haskap's route on the run's grant
# (Google's SDK's own variables, no key of anyone's in the jail), Grok and Tripo on the
# person's own accounts, every one optional.
def test_its_asset_gen_runs_on_haskaps_gemini_route_and_the_persons_accounts():
    m = _godogen().manifest
    assert m.install.lockfile == "requirements.lock" and m.pack.python == "venv"
    # Its tools run from the pinned source: nothing of it is installed as a package (a release
    # with a lockfile would otherwise try to).
    assert m.install.source_use == "path"
    for tool in ("ffmpeg", "ffprobe", "tripo"):
        assert tool in m.pack.tools, tool
    # ImageMagick lies in another place on each platform.
    for platform in m.compute.platforms:
        assert "magick" in {**m.pack.platform_tools.get(platform, {}),
                            **m.pack.platform_adapter_tools.get(platform, {})}, platform
    (model,) = [d for d in m.install.data if d.url.endswith(".onnx")]
    assert model.to == "rembg/birefnet-general.onnx" and model.size == 972666916
    assert m.pack.env["U2NET_HOME"] == "{install}/rembg"
    (route,) = m.pack.tool_routes
    assert (route.provider, route.base_url_env, route.key_env) == (
        "gemini", "GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY")
    assert m.network.gemini and m.network.web == "public"
    assert m.accounts == ("xai", "tripo", "huggingface")
    assert not any(u.required for u in m.account_use.values())
    lock = (m and _godogen().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    for pkg in ("xai-sdk==", "google-genai==", "rembg==", "pymatting==", "onnxruntime=="):
        assert pkg in lock, pkg
    # onnxruntime-gpu with NVIDIA's CUDA and cuDNN wheels is its GPU layer, installed only on a
    # computer with an NVIDIA GPU; the main environment holds no NVIDIA library.
    assert "onnxruntime-gpu==" not in lock and "nvidia-" not in lock
    cuda = m.install.environments["cuda"]
    assert cuda.gpu == "nvidia" and cuda.layered
    assert cuda.platforms == ("linux-x64", "windows-x64")
    layer = (_godogen().adapter_dir / cuda.lockfile).read_text(encoding="utf-8")
    version = next(ln for ln in lock.splitlines() if ln.startswith("onnxruntime=="))
    assert f"onnxruntime-gpu=={version.split('==')[1].split()[0]}" in layer
    assert "nvidia-cudnn-cu13==" in layer
    # The briefs say how it works here, and none of them says it does not.
    for f in sorted(_godogen().adapter_dir.glob("brief*.md")):
        text = f.read_text(encoding="utf-8")
        assert "asset-gen" in text and "video.mp4" in text, f.name
        assert "not available" not in text and "do not try" not in text, f.name
        # godogen_assets' CPU parts are named for any computer, its GPU ones for an NVIDIA GPU.
        assert "`mia-rig`, `lipsync` and `asset-blender` on any" in text, f.name
        assert "make_templates.py" in text and "RENDER_CPU=1" in text, f.name


# Returns: Whether godogen_assets' CPU parts are here to run in the real jail: godogen installed
#   with its rig and lipsync environments, and godogen_assets, Blender, lipsync's tools and
#   Make-It-Animatable's weights fetched.
def _assets_ready() -> bool:
    e = registry.get("godogen")
    root = install.installed(e) if e is not None and shutil.which("bwrap") else None
    if root is None:
        return False
    return all(install.optional_ready(e, n) is not None
               for n in ("godogen-assets", "blender", "lipsync", "make-it-animatable")) \
        and all(install.gpu_environment_ready(e, root, n) is not None
                for n in ("assets-rig", "assets-lipsync"))


# A voice line for the test: 1.5 s of a tone that rises and falls four times a second (16 kHz).
def _voice_line(path: Path) -> None:
    import math
    import struct
    import wave

    rate = 16000
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(
            struct.pack("<h", int(12000 * (0.5 + 0.5 * math.sin(2 * math.pi * 4 * t / rate))
                                  * math.sin(2 * math.pi * 180 * t / rate)))
            for t in range(int(rate * 1.5))))


# The real jail, offline, on the CPU: godogen_assets' own tools from its checkout, as its host
# runs them: mediapipe imports (sounddevice finds the PortAudio built at install, with no host
# audio API, ahead of the computer's own, so no audio server is needed), mia-rig's skeleton
# templates are built once, mia-rig rigs Make-It-Animatable's example character, and lipsync
# gives it a mouth and a lip-synced "speak" clip for a short voice line (its check renders on
# the CPU, RENDER_CPU=1, as its README says).
@pytest.mark.skipif(not _assets_ready(), reason="godogen with godogen_assets' rig and lipsync "
                    "parts, or bubblewrap, is not installed")
def test_the_jail_rigs_and_lip_syncs_a_character_on_the_cpu(tmp_path):
    e = registry.get("godogen")
    packs.prepare_checkout(e)
    ws = _workdir(tmp_path, {"line.txt": "Halt, traveller.\n"})
    _voice_line(ws / "line.wav")
    script = """set -e
test -n "$GODOGEN_ASSETS"
"$GODOGEN_ASSETS/lipsync/.venv/bin/python" -c 'import sounddevice, mediapipe; print("audio-devices", len(sounddevice.query_devices()))'
test -f "$GODOGEN_ASSETS/rig/Make-It-Animatable/data/Mixamo/bones.fbx" \\
  || "$GODOGEN_ASSETS/rig/.conda/bin/python" "$GODOGEN_ASSETS/rig/make_templates.py" >/dev/null 2>&1
mia-rig "$GODOGEN_ASSETS/rig/Make-It-Animatable/data/examples/obama.glb" --anim none -o out/rig 2>rig.err
RENDER_CPU=1 lipsync out/rig/obama_rigged.glb line.wav -t line.txt --no-render --json -o out/talk 2>talk.err
"""
    proc = _jailed(tmp_path, script, timeout=1200, headless=True)
    out = proc.stdout + proc.stderr
    # (lipsync's own errors first and whole enough to say why, then the rig's, then the output:
    # a failure under a busy computer's load must say what failed.)
    tails = "".join(f"--- {f}\n" + (ws / f).read_text(encoding="utf-8")[-4000:] for f in ("talk.err", "rig.err")
                    if (ws / f).is_file())
    assert proc.returncode == 0, (tails + "--- output\n" + out[-2000:])[:8000]
    assert "audio-devices 0" in proc.stdout
    import json

    result = json.loads(proc.stdout.strip().splitlines()[-1])
    for key in ("output", "mouth", "face", "check_sheet"):
        assert Path(result[key]).is_file() and Path(result[key]).stat().st_size > 1000, key
    assert (ws / "out" / "rig" / "obama_rigged.glb").stat().st_size > 100_000


# Its Windows pins: each toolchain's own Windows build of the same release, by the pins Haskap's
# other entries use; ImageMagick's portable build (a 7z archive, unpacked by the pinned 7-Zip in
# Windows' sandbox) without its copies under other names; Tripo's packages the Linux ones; and
# busybox-w32 as `bash`, the build Haskap pins for its workspace's shell.
def test_its_windows_pins_are_each_toolchains_own_windows_build():
    from harness.runtime import toolchains

    m = _godogen().manifest
    i = m.install
    assert i.release["windows-x64"].url == RELEASES + "Godot_v4.7.2-stable_win64.exe.zip"
    assert i.programs["windows-x64"] == WIN_GODOT
    win = {d.url.rsplit("/", 1)[1]: d for d in i.extra["windows-x64"]}
    gamedev = {d.url: d.sha256 for d in registry.get("gamedev-skills").manifest.install.extra[
        "windows-x64"]}
    for name in ("Godot_v4.7.2-stable_mono_win64.zip", "dotnet-sdk-9.0.319-win-x64.zip",
                 "rustc-1.99.1-x86_64-pc-windows-gnu.tar.xz",
                 "rust-mingw-1.99.1-x86_64-pc-windows-gnu.tar.xz", "node-v24.21.0-win-x64.zip"):
        assert gamedev[win[name].url] == win[name].sha256, name
    chrome = registry.get("agent-skills").manifest.install.extra["windows-x64"][0]
    assert win["chrome-headless-shell-win64.zip"].sha256 == chrome.sha256
    docling = {d.url: d.sha256 for d in registry.get("docling").manifest.install.extra[
        "windows-x64"]}
    ffmpeg = win["portable_ffmpeg_full-0.5.0-py3-none-win_amd64.whl"]
    assert docling[ffmpeg.url] == ffmpeg.sha256
    magick = win["ImageMagick-7.1.2-35-portable-Q16-HDRI-x64.7z"]
    assert magick.unpack == "7z" and magick.sha256 == \
        "34db4364da26c88d6b8cc5bbc1fff22b85d00d3b399c82fe85ee4790efacbbf1"
    assert "magick.exe" not in magick.skip and "mogrify.exe" in magick.skip
    shell = win["busybox-w64-FRP-6354-g5f09fb446.exe"]
    assert shell.to == "shell/bash.exe"
    import yaml

    pins = yaml.safe_load((Path(toolchains.__file__).resolve().parents[2] / "config"
                           / "toolchains.yaml").read_text(encoding="utf-8"))
    assert shell.sha256 == pins["busybox"]["win32-x64"]["sha256"]
    linux = [d for d in i.extra["linux-x64"] if "registry.npmjs.org" in d.url]
    assert [d for d in i.extra["windows-x64"] if "registry.npmjs.org" in d.url] == linux
    assert len(linux) == 11
    # Nothing of Linux's alone: no Debian package, no PortAudio build.
    assert not any(d.unpack == "deb" for d in i.extra["windows-x64"])
    assert "windows-x64" not in i.builds
    assert m.pack.platform_tools["windows-x64"]["bash"] == "shell/bash.exe"
    assert m.pack.platform_adapter_tools["windows-x64"] == {
        "rsync": "shim/rsync.py", "nvidia-smi": "shim/nvidia_smi.py"}
    # asset-gen's Python on Windows: the same pins, with colorama, which tqdm needs there alone.
    lock = (_godogen().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    assert "colorama==0.4.6 ; sys_platform == 'win32'" in lock


# Linux arm64: every toolchain x86-64 has, the same releases' own arm64 builds at the same places
# (as Game Dev Skills pins them), but for PortAudio, which is lipsync's alone (x86-64's), and
# ImageMagick, whose project builds none there: conda-forge's, unpacked together so each library
# is found beside it, started by this pack's own shim.
def test_linux_arm64_has_every_toolchain():
    m = _godogen().manifest
    arm, x64 = m.install.extra["linux-arm64"], m.install.extra["linux-x64"]
    assert m.install.programs["linux-arm64"] == GODOT.replace("x86_64", "arm64")
    assert set(m.pack.platform_tools["linux-arm64"]) | {"magick"} == set(
        m.pack.platform_tools["linux-x64"])
    own = [d for d in arm if d.to != "imagemagick"]
    assert sorted(d.to for d in own) == sorted(
        d.to for d in x64 if d.to not in ("imagemagick/magick", "portaudio-src"))
    shared = {d.sha256 for d in x64 if "registry.npmjs.org" in d.url}
    assert all("arm64" in d.url or "aarch64" in d.url for d in own if d.sha256 not in shared)
    gamedev = {d.url: d.sha256 for d in registry.get("gamedev-skills").manifest.install.extra[
        "linux-arm64"]}
    assert all(gamedev[d.url] == d.sha256 for d in own if "/dotnet/" in d.url or "/dist/" in d.url
               and "rust" in d.url)
    packages = [d for d in arm if d.to == "imagemagick"]
    assert all("/conda-forge/linux-aarch64/" in d.url and d.member for d in packages)
    assert any("bin/magick" in d.only for d in packages)
    assert m.pack.platform_adapter_tools["linux-arm64"] == {"magick": "shim/magick"}
    assert m.pack.env_on("linux-arm64")["MAGICK_HOME"] == "{install}/imagemagick"
    assert m.pack.libraries == ("sysroot/usr/lib",)
    assert any("/linux-aarch64/alsa-lib-" in d.url and d.to == "sysroot/usr" for d in arm)


# Its shim starts ImageMagick from the installation, telling it where its settings and the
# computer's fonts are, with every argument as given.
@pytest.mark.skipif(sys.platform == "win32", reason="Linux arm64's shim is a shell script")
def test_its_arm64_magick_is_told_where_its_settings_are(tmp_path):
    home = tmp_path / "an install" / "imagemagick"
    (home / "bin").mkdir(parents=True)
    program = home / "bin" / "magick"
    program.write_text('#!/bin/sh\necho "$MAGICK_CONFIGURE_PATH|$FONTCONFIG_PATH|$*"\n',
                       encoding="utf-8")
    program.chmod(0o755)
    out = subprocess.run([_godogen().adapter_dir / "shim" / "magick", "a b.png", "-resize", "50%"],
                         env={"PATH": "/usr/bin:/bin", "MAGICK_HOME": str(home)},
                         capture_output=True, text=True, check=True).stdout.strip()
    where, fonts, args = out.split("|")
    assert where.split(":")[0] == f"{home}/etc/ImageMagick-7"
    assert (fonts, args) == ("/etc/fonts", "a b.png -resize 50%")


# godogen_assets and what its parts fetch are Linux x86-64's alone (its setup, launchers, CUDA
# environments and programs): on Windows none is asked about, fetched or shown, and its briefs
# say asset-gen has the paid APIs there. (asset-gen's own GPU layer, cuda, is on Windows too.)
def test_godogen_assets_is_for_linux_alone(tmp_path, monkeypatch):
    from harness.entries import optional_terms
    from harness.entries import run as entry_run

    e = _godogen()
    sets = e.manifest.install.optional_data
    assert sets and all(d.platforms == ("linux-x64",) for d in sets.values())
    assert all(env.platforms == ("linux-x64",) for name, env in
               e.manifest.install.environments.items() if name != "cuda")
    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    with pytest.raises(InstallError, match="linux-x64 only"):
        install.fetch_optional(e, "godogen-assets")
    assert optional_terms.status(e, 0) == []
    events = []
    entry_run._pack_first_use(e, None, events.append)
    assert events == []
    for f in sorted(e.adapter_dir.glob("brief*.md")):
        text = packs.platform_sections(f.read_text(encoding="utf-8"), True)
        assert "GODOGEN_ASSETS" not in text and "/tmp/godogen" not in text, f.name
        assert "the paid APIs" in text and "`bash` on your PATH is a POSIX shell" in text, f.name
        linux = packs.platform_sections(f.read_text(encoding="utf-8"), False)
        assert "GODOGEN_ASSETS" in linux and "Your shell." not in linux, f.name


# Returns: The adapter's shim ``name`` (shim/<name>.py) loaded as a module.
def _shim(name: str):
    import importlib.util

    path = _godogen().adapter_dir / "shim" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"godogen_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: Haskap's rsync for publish.sh on Windows (shim/rsync.py).
def _rsync():
    return _shim("rsync")


# Haskap's rsync does what publish.sh asks of it as rsync does: a folder's contents copied (its
# name with a / at its end), names left out on both sides, what the source lacks removed with
# --delete; and anything else is refused, never done another way.
def test_its_rsync_does_what_publish_sh_asks_as_rsync_does(tmp_path):
    rsync = _rsync()
    src = tmp_path / "asset-gen"
    for rel, text in {"SKILL.md": "skill", "tools/a.py": "a", "tools/__pycache__/a.pyc": "x",
                      "__pycache__/b.pyc": "y"}.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text, encoding="utf-8")
    dst = tmp_path / "skills" / "asset-gen"
    (dst / "old").mkdir(parents=True)
    (dst / "old" / "gone.txt").write_text("old", encoding="utf-8")
    (dst / "__pycache__").mkdir()
    (dst / "__pycache__" / "kept.pyc").write_text("kept", encoding="utf-8")
    assert rsync.main(["-a", "--delete", "--exclude=__pycache__/", f"{src}/", f"{dst}/"]) == 0
    got = sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*") if p.is_file())
    # (An excluded name is neither copied nor removed, as rsync leaves it.)
    assert got == ["SKILL.md", "__pycache__/kept.pyc", "tools/a.py"]
    # Without its / a folder is copied as itself, inside the other.
    out = tmp_path / "out"
    assert rsync.main(["-a", str(src / "tools"), str(out)]) == 0
    assert (out / "tools" / "a.py").read_text(encoding="utf-8") == "a"
    for bad in (["-av", f"{src}/", f"{dst}/"], ["--delete", f"{src}/", f"{dst}/"],
                ["-a", "--exclude=*.pyc", f"{src}/", f"{dst}/"], ["-a", f"{src}/"],
                ["-a", "host:x/", f"{dst}/"]):
        assert rsync.main(bad) != 0, bad


# Haskap's nvidia-smi asks NVIDIA's own first and passes on whatever it answers (any question,
# its output, error output and exit status as they are); only when NVIDIA's cannot name the GPUs
# for rembg_matting.py's one question, on a PC with NVIDIA's driver, are they named by CUDA's
# driver, or, when CUDA cannot start either, the GPU is named still, so rembg tries it and says
# plainly that it cannot use it; without NVIDIA's driver NVIDIA's own failure stands.
def test_its_nvidia_smi_names_the_gpu_rembg_can_use_or_lets_it_say_why_not(
        tmp_path, monkeypatch, capsys):
    smi = _shim("nvidia_smi")
    real_own, real_cuda = smi.own, smi.cuda_names
    ask = ["--query-gpu=name", "--format=csv,noheader"]
    assert smi.asks_names(ask) and smi.asks_names(["--format", "csv,noheader", "--query-gpu",
                                                   "name"])
    assert not smi.asks_names(["--query-gpu=name,memory.total", "--format=csv,noheader"])
    assert not smi.asks_names([]) and not smi.asks_names(["-L"])
    driver = tmp_path / "nvcuda.dll"
    driver.write_bytes(b"")
    calls = []

    # NVIDIA's own answers ``rc``, ``out``, ``err`` from now on (each question kept in calls).
    def answers(rc, out, err):
        def own(args, program=""):
            calls.append(args)
            return rc, out, err
        monkeypatch.setattr(smi, "own", own)

    # CUDA's driver gives ``names`` (or none, ``why``) from now on.
    def cuda(names, why=""):
        monkeypatch.setattr(smi, "cuda_names", lambda path="": (names, why))

    # NVIDIA's own answers: passed on as it is, CUDA never asked.
    answers(0, "NVIDIA GeForce RTX 4070\n", "")
    cuda([], "must not be asked")
    assert smi.main(ask, driver=str(driver)) == 0
    assert capsys.readouterr().out == "NVIDIA GeForce RTX 4070\n"
    assert calls == [ask]
    # It cannot answer in the sandbox: CUDA's driver names the GPUs, and says why on stderr.
    answers(9, "", "NVIDIA-SMI has failed because you do not have suffient permissions.")
    cuda(["NVIDIA GeForce RTX 4070", "NVIDIA RTX A2000"])
    assert smi.main(ask, driver=str(driver)) == 0
    got = capsys.readouterr()
    assert got.out == "NVIDIA GeForce RTX 4070\nNVIDIA RTX A2000\n"
    assert "suffient permissions" in got.err and "CUDA's driver" in got.err
    # CUDA cannot start here either: the GPU is named still, so rembg says it cannot use it.
    cuda([], "CUDA's driver did not start here (cuInit returned 100)")
    assert smi.main(ask, driver=str(driver)) == 0
    got = capsys.readouterr()
    assert got.out.strip() and "cuInit returned 100" in got.err
    # Any other question: NVIDIA's own failure stands.
    assert smi.main(["-L"], driver=str(driver)) == 9
    assert capsys.readouterr().out == ""
    # No NVIDIA driver on this PC: its failure stands, so rembg runs on the CPU as upstream.
    cuda(["must not be asked"])
    assert smi.main(ask, driver=str(tmp_path / "none.dll")) == 9
    assert capsys.readouterr().out == ""
    # NVIDIA's own, run for real: its output and status passed on; missing, it cannot answer.
    # (Time enough for a Python to start on a busy test machine.)
    monkeypatch.setattr(smi, "OWN_TIMEOUT_S", 120.0)
    rc, out, err = real_own(["-c", "print('GPU 0')"], program=sys.executable)
    assert (rc, out) == (0, "GPU 0\n"), err
    assert real_own(ask, program=str(tmp_path / "nvidia-smi.exe"))[0] == smi.NO_DRIVER
    assert real_cuda(str(tmp_path / "none.dll")) == ([], "nvcuda.dll is not in System32")


# Godot's console wrapper runs the Godot of its own name less "_console" and refuses any other
# name, so the installation gives it no copy named godot.exe (the broker's launcher of that
# name runs it where it is); Bun-style tools of another name still get their copy.
def test_godots_console_wrapper_keeps_its_own_name(tmp_path):
    e = _godogen()
    for rel in (WIN_GODOT, "mono/Godot_v4.7.2-stable_mono_win64_console.exe",
                "node/node.exe"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"MZ")
    install._windows_command_names(e, tmp_path, "windows-x64")
    assert not (tmp_path / "bin" / "godot.exe").exists()
    assert not (tmp_path / "mono" / "godot-mono.exe").exists()
    assert sorted(p.name for p in (tmp_path / "bin").iterdir()) == [Path(WIN_GODOT).name]


def _windows_jail_ready() -> bool:
    from tests.support import pack_jail

    e = registry.get("godogen")
    return (sys.platform == "win32" and e is not None and install.installed(e) is not None
            and pack_jail.jail_works())


# The real Windows jail, offline: its POSIX shell (`bash`, as the host is told) runs godogen's
# own publish.sh from its read-only source, which copies its skill with Haskap's rsync and
# renders it with asset-gen's Python; the pinned Godot and ImageMagick run from PATH.
@pytest.mark.skipif(not _windows_jail_ready(), reason="needs Windows with godogen installed")
def test_the_windows_jail_runs_godogens_publisher_and_the_pinned_godot(tmp_path):
    from harness.runtime.run_env import subprocess_env
    from tests.support import pack_jail

    src = _godogen().source_dir.as_posix()
    line = (f"set -e; bash {src}/publish.sh --engine godot-gdscript --agent claude --out .; "
            "test -f CLAUDE.md; test -f godot-gdscript.md; "
            "test -f .claude/skills/asset-gen/SKILL.md; "
            "! grep -rqF '{GODOGEN_ASSETS}' .claude/skills/asset-gen; "
            "timeout 120 godot --headless --version; magick -version | head -1; "
            "python3 -c 'import rembg, xai_sdk, google.genai; print(\"asset-gen-python\")'; "
            f"touch {src}/x 2>/dev/null || echo source-read-only")
    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "godogen", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*pack_jail.shell(run, posix=True), line],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws), "USERPROFILE": str(ws)},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    screen = b.display_for(req)
    cmd, env, tok = b.command(req, display=screen)
    screen.start()
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=900, check=False)
    finally:
        screen.close()
        relay.close()
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "4.7.2.stable.official" in proc.stdout
    assert "ImageMagick 7.1.2-35" in proc.stdout and "source-read-only" in proc.stdout
    assert "asset-gen-python" in proc.stdout
    assert_source(_godogen())
