# tests/entries/test_graphviz_adapter.py
# Purpose: Runs the real, pinned Graphviz through its adapter in its own bubblewrap jail
#   (Haskap's entry broker, no network: it calls no model): it draws the DOT files of its
#   workspace or sources folder (or the ```dot blocks of the task) as SVG, PNG and PDF with
#   every layout engine Graphviz ships, names each source it could not draw with dot's own
#   words and keeps no partial file of it, reads nothing of the computer outside its jail,
#   holds each dot to a memory limit, and leaves its sources unchanged. Also checks its
#   manifest, its pinned upstream copy, the runner's choice of what to draw, the installer's
#   unpacking of a Debian package (its Linux builds are .deb only), and its builds for each
#   platform: the project's own for Linux x64 and macOS (its zip unpacked with its links),
#   Debian's packages of the same release for Linux arm64 laid out as the x64 build is and,
#   having no plugin configuration of their own, given one for each run (in its jail, the x64
#   build without its config8 standing in), and on a Mac the Homebrew libraries its build
#   loads named before a run starts and no address-space limit asked of macOS.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where Graphviz
#   is not installed (`harness entries install graphviz`) or bubblewrap cannot start a
#   sandbox.

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS, Download
from harness.runtime import winsock_unix
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_run_entry import _bwrap_works
from tests.support.sources import assert_source

ENTRY = "graphviz"
GOOD = ('digraph G {\n  rankdir=LR;\n  user -> api [label="request"];\n  api -> db;\n'
        '  db [shape=cylinder];\n  subgraph cluster_back { label="back end"; api; db; }\n}\n')
BAD = "digraph { a -> ; }\n"
LAYOUTS = ("dot", "neato", "fdp", "sfdp", "circo", "twopi", "osage", "patchwork")


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _ready() -> bool:
    e = _entry()
    return e is not None and install.installed(e) is not None and _bwrap_works()


needs_graphviz = pytest.mark.skipif(not _ready(),
                                    reason="Graphviz is not installed here, or no sandbox")


class _NoGrant:
    # The grant keep-alive the wait loop calls; a renderer holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


# Returns: The context of a run of Graphviz's render entry point over ``workspace`` with
#   ``inputs``, its folders under ``run_dir``.
def _ctx(workspace: Path, run_dir: Path, inputs: dict[str, Path],
         installed: Path | None = None) -> RunContext:
    entry = registry.entries()[ENTRY]
    out, scratch = run_dir / "out", run_dir / "scratch"
    for d in (out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    return RunContext(entry=entry, entry_point=entry.manifest.entry_points[0],
                      install_dir=installed or install.installed(entry) or run_dir,
                      workspace=workspace, outputs_dir=out, scratch=scratch, inputs=inputs,
                      connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                      proxy_token="")


# Runs Graphviz over ``workspace`` in its own jail through the broker, as
# harness.entries.run does after its support check: the adapter's launch plan, the broker's
# checks and jail, outputs collected and checked, the adapter's reading of its exit.
# ``installed``: the installation it runs from (its own, when None).
# Returns: (the Outcome, the outputs folder, the broker's exit event).
def render(workspace: Path, run_dir: Path, inputs: dict[str, Path] | None = None,
           installed: Path | None = None):
    entry = registry.entries()[ENTRY]
    ctx = _ctx(workspace, run_dir, dict(inputs or {}), installed)
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxgv-", dir="/tmp" if os.name != "nt" else None))
    dead = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                            "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                            "rw": [str(p) for p in plan.rw]},
                   "proxy_socket": "/tmp/relay.sock", "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            _NoGrant(), "", entry_run.Controls(),
                                            ctx.entry_point.timeout_s, lambda _e: None)
    finally:
        b.stop()
        dead.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited", exited
    found, problems = collect_outputs.collect(ctx)
    outcome = runner.interpret(ctx, int(exited["returncode"]), found, problems)
    return outcome, ctx.outputs_dir, exited


def _tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _summary(out: Path) -> dict:
    return json.loads((out / "render.json").read_text(encoding="utf-8"))


# Returns: The module in file ``name`` of Graphviz's adapter folder.
def _module(name: str):
    spec = importlib.util.spec_from_file_location(
        "haskap_test_gv_" + Path(name).stem, registry.entries()[ENTRY].adapter_dir / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_calls_no_model_and_draws_typed_pictures():
    e = _entry()
    assert e is not None, "graphviz is not listed in adapters/index.yaml"
    m = e.manifest
    assert_source(e)
    assert m.upstream.licence == "EPL-2.0" and m.upstream.tag == "16.1.1"
    assert m.upstream.repo == "https://gitlab.com/graphviz/graphviz"
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "no-commands"
    assert m.controls["search"] == "blocked" and m.network.hosts == ()
    assert m.sandbox.workspace == "ro"
    assert m.install.method == "release" and m.install.program == "bin/dot"
    assert m.install.programs == {"windows-x64": "bin/dot.exe"}
    (point,) = m.entry_points
    assert [(o.name, o.kind) for o in point.outputs] == [
        ("svg", "image"), ("png", "image"), ("pdf", "pdf"), ("more", "data"),
        ("summary", "data")]


def test_it_works_on_every_connection_because_it_calls_no_model():
    m = _entry().manifest
    wanted = [c for c in CONNECTIONS if c != "local"]
    assert {c: support.refusal(m, c) for c in wanted} == dict.fromkeys(wanted, "")


def test_its_licence_files_are_the_eclipse_public_license_2():
    src = _entry().source_dir
    for name in _entry().manifest.upstream.licence_files:
        assert (src / name).read_text(encoding="utf-8").startswith("Eclipse Public License - v 2.0")


# ------------------------------------------------------------------ what it draws

@pytest.mark.skipif(install.installed(registry.entries()[ENTRY]) is None,
                    reason="Graphviz is not installed here")
def test_it_draws_the_sources_folder_else_the_workspace_else_the_task(tmp_path):
    ws, src = tmp_path / "ws", tmp_path / "src"
    ws.mkdir()
    src.mkdir()
    (ws / ".git").mkdir()
    (ws / ".git" / "hidden.dot").write_text(GOOD, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Draw it.\n\n```dot\ndigraph { a -> b }\n```\n", encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()[ENTRY])
    plan = runner.prepare(_ctx(ws, tmp_path / "r1", {"task": task}))
    assert plan.argv[plan.argv.index("--task") + 1] == str(task)
    assert str(task) in map(str, plan.ro)
    (ws / "a.gv").write_text(GOOD, encoding="utf-8")
    plan = runner.prepare(_ctx(ws, tmp_path / "r2", {"task": task}))
    assert plan.argv[plan.argv.index("--sources") + 1] == str(ws)
    (src / "b.dot").write_text(GOOD, encoding="utf-8")
    plan = runner.prepare(_ctx(ws, tmp_path / "r3", {"task": task, "sources": src}))
    assert plan.argv[plan.argv.index("--sources") + 1] == str(src)
    assert plan.argv[plan.argv.index("--memory-mb") + 1] == "1024"
    # Nothing that could hold a key reaches it: its own folders only.
    assert set(plan.env) == {"HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG",
                             "NO_COLOR", "PATH"}
    assert plan.argv[0] == "/usr/bin/python3" and plan.argv[1] == "-I"


def test_with_nothing_to_draw_it_does_not_start(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Draw me a graph of the system.\n\n```mermaid\ngraph TD; a-->b\n```\n", encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()[ENTRY])
    with pytest.raises(ValueError, match="nothing to draw"):
        runner.prepare(_ctx(ws, tmp_path / "r", {"task": task}))
    with pytest.raises(ValueError, match="must be a folder"):
        runner.prepare(_ctx(ws, tmp_path / "r", {"sources": task}))


def test_the_shim_finds_dot_blocks_by_the_runners_rule():
    shim, runner = _module("shim/haskap_graphviz_render.py"), _module("runner.py")
    text = ("x\n```dot\ndigraph{a}\n```\n\n``` graphviz\ngraph{b}\n```\n```gv\n\n```\n"
            "```d2\ne\n```\n")
    assert shim.blocks_in(text) == ["digraph{a}\n", "graph{b}\n"]
    assert shim.FENCE.pattern == runner.FENCE.pattern and shim.FENCE.flags == runner.FENCE.flags
    assert shim.SUFFIXES == runner.SUFFIXES
    # A source's files are named by its path without its suffix, unless that would clash.
    assert shim.names_for(["a.dot", "a.gv", "sub/b.gv"]) == {
        "a.dot": "a.dot", "a.gv": "a.gv", "sub/b.gv": "sub/b"}


# ------------------------------------------------------------------ its builds by platform

# The Graphviz project's own builds of its release, in its GitLab package registry.
REGISTRY = "https://gitlab.com/api/v4/projects/4207231/packages/generic/graphviz-releases/16.1.1/"
# Debian's arm64 packages of the same release (16.1.1-1), each kept at snapshot.debian.org.
DEBIAN = "https://snapshot.debian.org/archive/debian/20261113T203523Z/pool/main/g/graphviz/"
# Debian's packages pinned for Linux arm64 beside its graphviz package (dot, gvpr, nop): its
# other tools, then its libraries and every plugin the project's x64 build carries that
# Debian builds.
DEBIAN_EXTRAS = ("graphviz-tools", "libcdt6", "libcgraph10", "libpathplan4", "libxdot5",
                 "libgvc7", "libgvpr2", "libgvplugin-pango8", "libgvplugin-gd8",
                 "libgvplugin-neato-layout8", "libgvplugin-rsvg8", "libgvplugin-webp8",
                 "libgvplugin-xlib8", "libgvplugin-vt8", "libgvplugin-devil8",
                 "libgvplugin-gs8", "libgvplugin-poppler8")
# GTS for the neato family of layouts on arm64: Ubuntu 26.04's own build.
GTS = "https://launchpad.net/ubuntu/+archive/primary/+files/libgts-0.7-5t64_0.7.6+darcs121130-5.2build2_arm64.deb"


def test_its_builds_are_pinned_for_linux_x64_linux_arm64_macos_and_windows_x64():
    i = _entry().manifest.install
    assert sorted(i.release) == ["darwin-arm64", "linux-arm64", "linux-x64", "windows-x64"]
    assert sorted(i.extra) == ["linux-arm64", "linux-x64"]
    every = [*i.release.values(), *(d for ds in i.extra.values() for d in ds)]
    assert all(len(d.sha256) == 64 and d.size for d in every)
    # Linux x64: the project's own Ubuntu 22.04 build, and every library it loads beside it, so
    # it starts on another Linux too: conda-forge's builds, and Ubuntu's for what it has not.
    x64 = i.release["linux-x64"]
    assert x64.url == REGISTRY + "ubuntu_22.04_graphviz-16.1.1-cmake.deb"
    assert (x64.sha256, x64.size) == (
        "5fecfc3fe4f6bb1a199ba05adb414bc90d99f6b29b5dbf42f1427da295c2c7c7", 7830414)
    assert x64.unpack == "deb" and x64.strip == 1 and x64.only == ("usr/bin", "usr/lib")
    beside = {Path(d.url).name.split("-")[0].split("_")[0]: d for d in i.extra["linux-x64"]}
    assert {"gts", "cairo", "libpango", "libexpat", "libltdl", "librsvg", "poppler", "libgd",
            "gtk3", "libaa1", "libdevil1c2", "liblasi0", "libann0"} <= set(beside)
    assert all(d.to == "lib" and d.url.startswith((
        "https://conda.anaconda.org/conda-forge/", "https://snapshot.ubuntu.com/ubuntu/"))
        for d in beside.values())
    # Linux arm64: Debian's packages of the same release (the project publishes none), their
    # programs into bin/, their libraries and plugins into lib/ and lib/graphviz/, as on x64.
    arm = i.release["linux-arm64"]
    assert arm.url == DEBIAN + "graphviz_16.1.1-1_arm64.deb"
    assert (arm.sha256, arm.size) == (
        "71eb92ce2b481bc2453d74ccc4a87e62064c10055f07bc3e80aa5263e7728aff", 64680)
    assert arm.unpack == "deb" and arm.strip == 1
    assert arm.only == ("usr/bin", "usr/share/doc/graphviz/copyright")
    *debs, gts, source = i.extra["linux-arm64"]
    assert [d.url for d in debs] == [DEBIAN + f"{n}_16.1.1-1_arm64.deb" for n in DEBIAN_EXTRAS]
    tools, *libs = debs
    assert tools.strip == 1 and tools.only == ("usr/bin",) and tools.to == ""
    assert all(d.unpack == "deb" and d.to == "lib" and d.strip == 3
               and d.only == ("usr/lib/aarch64-linux-gnu",) for d in libs)
    assert gts.url == GTS and gts.to == "lib" and gts.strip == 3
    assert (gts.sha256, gts.size) == (
        "6f4ab98230f2b6075e3adecd73ec9ca6a89e79a985923a7e50df36245aa85bbd", 151742)
    assert all("aarch64-linux-gnu" in o for o in gts.only if o.startswith("usr/lib"))
    # The three programs Debian leaves out, built from the release's own source.
    assert source.url == REGISTRY + "graphviz-16.1.1.tar.xz" and source.to == "graphviz-src"
    assert sorted(i.builds) == ["linux-arm64"]
    (built,) = i.builds["linux-arm64"]
    assert set(built.makes) == {"bin/acyclic", "bin/cluster", "bin/dijkstra"}
    # macOS (Apple silicon): the project's own build, its bin/ and lib/.
    mac = i.release["darwin-arm64"]
    assert mac.url == REGISTRY + "Darwin_24.6.0_Graphviz-16.1.1-Darwin.zip"
    assert (mac.sha256, mac.size) == (
        "901d6f7517d5c46c6855adb2574cc63e86a7e6537254ff82b4aba5adb4c10d8b", 2641828)
    assert mac.unpack == "zip" and mac.strip == 1
    assert mac.only == ("Graphviz-16.1.1-Darwin/bin", "Graphviz-16.1.1-Darwin/lib")
    # Windows x64: the project's own build, its bin/ alone (its libraries, plugins and their
    # configuration are all there).
    win = i.release["windows-x64"]
    assert win.url == REGISTRY + "windows_10_cmake_Release_Graphviz-16.1.1-win64.zip"
    assert (win.sha256, win.size) == (
        "72b1f3a9a1fd3f6e726478c1e044a95483a8fbddec13ba2fb395438d75d001b4", 9765989)
    assert win.unpack == "zip" and win.strip == 1
    assert win.only == ("Graphviz-16.1.1-win64/bin",)


# Returns: A .deb whose data archive holds ``files`` and ``links`` (paths under ./).
def _deb(files: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    return _ar({"debian-binary": b"2.0\n", "control.tar.gz": _tar({"./control": b"x\n"}),
                "data.tar.xz": _tar({f"./{k}": v for k, v in files.items()},
                                    {f"./{k}": v for k, v in (links or {}).items()}, "xz")})


def test_debians_arm64_packages_unpack_as_the_x64_build_is_laid_out(tmp_path):
    i = _entry().manifest.install
    lib = "usr/lib/aarch64-linux-gnu"
    made = {
        "graphviz": _deb({"usr/bin/dot": b"\x7fELF", "usr/bin/gvpr": b"\x7fELF",
                          "usr/share/doc/graphviz/copyright": b"EPL-2.0",
                          "usr/share/doc/graphviz/changelog.Debian.gz": b"x",
                          "usr/share/man/man1/dot.1.gz": b"x"}, {"usr/bin/neato": "dot"}),
        "graphviz-tools": _deb({"usr/bin/tred": b"\x7fELF", "usr/share/man/man1/tred.1": b"x"}),
        "libgvc7": _deb({f"{lib}/libgvc.so.7.0.15": b"\x7fELF",
                         f"{lib}/graphviz/libgvplugin_core.so.8.0.16": b"\x7fELF",
                         "usr/share/doc/libgvc7/copyright": b"EPL-2.0"},
                        {f"{lib}/libgvc.so.7": "libgvc.so.7.0.15",
                         f"{lib}/graphviz/libgvplugin_core.so.8":
                             "libgvplugin_core.so.8.0.16"}),
    }
    work = tmp_path / "install"
    downloads = [i.release["linux-arm64"], *i.extra["linux-arm64"]]
    for name, body in made.items():
        (d,) = [d for d in downloads if Path(d.url).name.startswith(f"{name}_16.1.1-1_")]
        deb = tmp_path / f"{name}.deb"
        deb.write_bytes(body)
        install._place(d, deb, work)
    got = {p.relative_to(work).as_posix(): (p.readlink().as_posix() if p.is_symlink() else "")
           for p in work.rglob("*") if not p.is_dir()}
    want = {"bin/dot": "", "bin/gvpr": "", "bin/neato": "dot", "bin/tred": "",
            "share/doc/graphviz/copyright": "",
            "lib/libgvc.so.7.0.15": "", "lib/libgvc.so.7": "libgvc.so.7.0.15",
            "lib/graphviz/libgvplugin_core.so.8.0.16": "",
            "lib/graphviz/libgvplugin_core.so.8": "libgvplugin_core.so.8.0.16"}
    if sys.platform == "win32":
        # Windows unpacks a link as a copy of what it leads to (install._untar_plain).
        for link, to in want.items():
            if to:
                assert (work / link).read_bytes() == (work / link).with_name(to).read_bytes()
        want = dict.fromkeys(want, "")
    assert got == want
    # (The program this computer's build names: dot.exe on Windows.)
    assert install.program(_entry(), work) == work / "bin" / f"dot{EXE}"


def test_the_macos_zip_unpacks_its_bin_and_lib_with_their_links(tmp_path):
    import zipfile

    top = "Graphviz-16.1.1-Darwin/"
    archive = tmp_path / "gv.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for name, body, mode in (("bin/dot", b"\xcf\xfa\xed\xfe", 0o100755),
                                 ("lib/libgvc.7.0.15.dylib", b"\xcf\xfa\xed\xfe", 0o100644),
                                 ("lib/graphviz/config8", b"# dot -c\n", 0o100644),
                                 ("include/graphviz/gvc.h", b"/* */", 0o100644),
                                 ("share/man/man1/dot.1.gz", b"x", 0o100644),
                                 ("bin/neato", b"dot", 0o120777),
                                 ("lib/libgvc.7.dylib", b"libgvc.7.0.15.dylib", 0o120777)):
            info = zipfile.ZipInfo(top + name)
            info.external_attr = mode << 16
            z.writestr(info, body)
    work = tmp_path / "install"
    install._place(_entry().manifest.install.release["darwin-arm64"], archive, work)
    got = {p.relative_to(work).as_posix(): (p.readlink().as_posix() if p.is_symlink() else "")
           for p in work.rglob("*") if not p.is_dir()}
    assert got == {"bin/dot": "", "bin/neato": "dot", "lib/libgvc.7.0.15.dylib": "",
                   "lib/libgvc.7.dylib": "libgvc.7.0.15.dylib", "lib/graphviz/config8": ""}
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (work / "bin" / "dot").stat().st_mode & 0o111


# Each program's name in a build for this computer (dot.exe on Windows).
EXE = ".exe" if sys.platform == "win32" else ""


# Returns: A stand-in installation under ``root``: bin/dot and ``tools`` beside it, and a
#   lib/graphviz/config8 when ``configured`` (as the project's own builds carry one).
def _fake_install(root: Path, configured: bool, tools=("tred",)) -> Path:
    (root / "bin").mkdir(parents=True)
    (root / "lib" / "graphviz").mkdir(parents=True)
    for name in ("dot", *tools):
        (root / "bin" / (name + EXE)).write_bytes(b"\x7fELF")
    if configured:
        (root / "lib" / "graphviz" / "config8").write_text("# dot -c\n", encoding="utf-8")
    return root


def test_a_build_with_no_plugin_configuration_is_given_its_libraries(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.dot").write_text(GOOD, encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()[ENTRY])
    own = _fake_install(tmp_path / "own", configured=True)
    argv = list(runner.prepare(_ctx(ws, tmp_path / "r1", {}, own)).argv)
    assert "--libs" not in argv and argv[argv.index("--dot") + 1] == str(own / "bin" / f"dot{EXE}")
    debian = _fake_install(tmp_path / "debian", configured=False)
    argv = list(runner.prepare(_ctx(ws, tmp_path / "r2", {}, debian)).argv)
    assert argv[argv.index("--libs") + 1] == str(debian / "lib")
    # So is one with the libraries it loads put beside it (Linux x64).
    (own / "lib" / "libcairo.so.2").write_bytes(b"\x7fELF")
    argv = list(runner.prepare(_ctx(ws, tmp_path / "r3", {}, own)).argv)
    assert argv[argv.index("--libs") + 1] == str(own / "lib")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts, for Linux")
def test_the_libraries_beside_it_use_this_computers_fonts_and_its_own_picture_formats(tmp_path):
    shim = _module("shim/haskap_graphviz_render.py")
    own = _fake_install(tmp_path / "own", configured=True)
    libs = own / "lib"
    env = shim.runtime_env(str(own / "bin" / "dot"), libs, 5, 64)
    assert env["LD_LIBRARY_PATH"] == str(libs) and "GVBINDIR" not in env
    assert env["FONTCONFIG_FILE"] == "/etc/fonts/fonts.conf"
    assert "GDK_PIXBUF_MODULE_FILE" not in env
    loaders = libs / "gdk-pixbuf-2.0" / "2.10.0" / "loaders"
    loaders.mkdir(parents=True)
    (loaders / "libpixbufloader-bmp.so").write_bytes(b"\x7fELF")
    lister = libs / "gdk-pixbuf-query-loaders"
    lister.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    lister.chmod(0o755)
    env = shim.runtime_env(str(own / "bin" / "dot"), libs, 5, 64)
    listed = Path(env["GDK_PIXBUF_MODULE_FILE"]).read_text(encoding="utf-8").split()
    assert listed == [str(loaders / "libpixbufloader-bmp.so")]


def test_a_pipe_tool_its_build_lacks_is_named_before_it_starts(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.dot").write_text(GOOD, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("pipe: acyclic\npipe: tred\n", encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()[ENTRY])
    debian = _fake_install(tmp_path / "debian", configured=False, tools=("tred",))
    with pytest.raises(ValueError, match="acyclic is not in Graphviz's build"):
        runner.prepare(_ctx(ws, tmp_path / "r", {"task": task}, debian))
    task.write_text("pipe: tred\n", encoding="utf-8")
    assert "--pipe" in runner.prepare(_ctx(ws, tmp_path / "r2", {"task": task}, debian)).argv


def test_on_a_mac_a_missing_homebrew_library_is_named_before_it_starts(tmp_path, monkeypatch):
    from types import SimpleNamespace

    runner = _module("runner.py")
    opt = tmp_path / "opt"
    for formula, libs in runner.HOMEBREW.items():
        for lib in libs:
            (opt / formula / "lib").mkdir(parents=True, exist_ok=True)
            (opt / formula / "lib" / lib).write_bytes(b"\xcf\xfa\xed\xfe")
    assert runner.homebrew_missing(opt) == []
    (opt / "libtool" / "lib" / "libltdl.7.dylib").unlink()
    (opt / "glib" / "lib" / "libgthread-2.0.0.dylib").unlink()
    assert runner.homebrew_missing(opt) == ["libtool", "glib"]
    # Every library the build loads from Homebrew to start, lay out and draw PNG and PDF.
    assert set(runner.HOMEBREW) == {"libtool", "gts", "glib", "gettext", "pango", "cairo",
                                    "harfbuzz"}
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.dot").write_text(GOOD, encoding="utf-8")
    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(runner, "HOMEBREW_OPT", opt)
    mac = _fake_install(tmp_path / "mac", configured=True)
    ctx = _ctx(ws, tmp_path / "r", {}, mac)
    with pytest.raises(ValueError, match="brew install libtool glib"):
        runner.RUNNER.prepare(ctx)
    for lib in ("libtool/lib/libltdl.7.dylib", "glib/lib/libgthread-2.0.0.dylib"):
        (opt / lib).write_bytes(b"\xcf\xfa\xed\xfe")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert "--libs" not in argv


def test_on_a_mac_dot_is_held_to_its_time_but_not_an_address_space_limit(monkeypatch):
    from types import SimpleNamespace

    shim = _module("shim/haskap_graphviz_render.py")
    calls = []
    fake = SimpleNamespace(RLIMIT_AS=9, RLIMIT_CPU=0,
                           setrlimit=lambda which, value: calls.append((which, value)))
    # (Windows has no resource module: the shim imports it only elsewhere.)
    monkeypatch.setattr(shim, "resource", fake, raising=False)
    monkeypatch.setattr(shim, "sys", SimpleNamespace(platform="darwin"))
    shim._limits(64, 5)["preexec_fn"]()
    assert calls == [(0, (5, 10))]
    monkeypatch.setattr(shim, "sys", SimpleNamespace(platform="linux"))
    calls.clear()
    shim._limits(64, 5)["preexec_fn"]()
    assert calls == [(9, (64 << 20, 64 << 20)), (0, (5, 10))]
    # On Windows no function runs in a new process: its jail's job holds the memory.
    monkeypatch.setattr(shim, "sys", SimpleNamespace(platform="win32"))
    assert shim._limits(64, 5) == {}


# ------------------------------------------------------------------ Debian packages

# Returns: An ar archive (a .deb) holding ``members`` ({name: bytes}) in order.
def _ar(members: dict[str, bytes]) -> bytes:
    out = b"!<arch>\n"
    for name, body in members.items():
        out += (f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(body):<10}`\n"
                .encode())
        out += body + (b"\n" if len(body) % 2 else b"")
    return out


# Returns: A tar archive compressed with ``mode`` ("gz", "xz" or "" ) holding ``files``
#   ({name: bytes}) and ``links`` ({name: target}).
def _tar(files: dict[str, bytes], links: dict[str, str] | None = None, mode: str = "gz"
         ) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=f"w:{mode}" if mode else "w") as tar:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return buf.getvalue()


@pytest.mark.parametrize("compression", ["gz", "xz", "zst"])
def test_a_debian_package_is_unpacked_from_its_data_archive_only(tmp_path, compression):
    data = _tar({"./usr/bin/tool": b"#!/bin/sh\n", "./usr/lib/libx.so.1.0": b"\x7fELF",
                 "./usr/share/doc/x/copyright": b"MIT"}, {"./usr/lib/libx.so.1": "libx.so.1.0"},
                mode="" if compression == "zst" else compression)
    if compression == "zst":
        zstandard = pytest.importorskip("zstandard")
        data = zstandard.ZstdCompressor().compress(data)
    control = _tar({"./control": b"Package: x\n", "./postinst": b"#!/bin/sh\ntouch /pwned\n"})
    deb = tmp_path / "x.deb"
    deb.write_bytes(_ar({"debian-binary": b"2.0\n", "control.tar.gz": control,
                         f"data.tar.{compression}": data}))
    work = tmp_path / "install"
    d = Download(url="https://example.invalid/x.deb", sha256="0" * 64, unpack="deb",
                 strip=1, only=("usr/bin/tool", "usr/lib"))
    install._place(d, deb, work)
    got = sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if not p.is_dir())
    # Only the chosen data members; nothing of its control archive (its scripts never run).
    assert got == ["bin/tool", "lib/libx.so.1", "lib/libx.so.1.0"]
    if sys.platform != "win32":
        assert (work / "lib" / "libx.so.1").is_symlink()
    else:  # Windows unpacks a link as a copy of what it leads to (install._untar_plain)
        assert (work / "lib" / "libx.so.1").read_bytes() == b"\x7fELF"
    assert not (work / "postinst").exists() and not (work / "control").exists()


def test_a_debian_package_leading_out_or_without_data_is_refused(tmp_path):
    work = tmp_path / "install"
    d = Download(url="https://example.invalid/x.deb", sha256="0" * 64, unpack="deb")
    escape = tmp_path / "escape.deb"
    escape.write_bytes(_ar({"debian-binary": b"2.0\n",
                            "data.tar.gz": _tar({"../outside": b"x"})}))
    # Windows unpacks with install._untar_plain, which says what it refused.
    win = sys.platform == "win32"
    with pytest.raises(InstallError, match="not a plain file inside it" if win
                       else "could not be unpacked"):
        install._place(d, escape, work)
    assert not (tmp_path / "outside").exists()
    link_out = tmp_path / "link.deb"
    link_out.write_bytes(_ar({"debian-binary": b"2.0\n",
                              "data.tar.gz": _tar({}, {"./usr/lib/evil": "/etc/passwd"})}))
    with pytest.raises(InstallError, match="a link that leads out of it" if win
                       else "could not be unpacked"):
        install._place(d, link_out, tmp_path / "install2")
    empty = tmp_path / "empty.deb"
    empty.write_bytes(_ar({"debian-binary": b"2.0\n", "control.tar.gz": _tar({})}))
    with pytest.raises(InstallError, match="holds no data archive"):
        install._place(d, empty, tmp_path / "install3")
    notdeb = tmp_path / "not.deb"
    notdeb.write_bytes(b"PK\x03\x04")
    with pytest.raises(InstallError, match="not a Debian package"):
        install._place(d, notdeb, tmp_path / "install4")


# ------------------------------------------------------------------ its limits

@pytest.mark.skipif(_entry() is None or install.installed(_entry()) is None,
                    reason="Graphviz is not installed here")
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows has no address-space limit for one process: there its "
                           "jail's job object holds every process to the entry's memory")
def test_each_dot_is_held_to_its_memory_limit(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "g.dot").write_text(GOOD, encoding="utf-8")
    dot = install.program(_entry(), install.installed(_entry()))
    shim = _entry().adapter_dir / "shim" / "haskap_graphviz_render.py"
    run = [sys.executable, "-I", str(shim), "--dot", str(dot), "--sources", str(src),
           "--formats", "png"]
    # Too little for its cairo and pango renderers to load: no PNG, and it says so.
    done = subprocess.run([*run, "--out", str(tmp_path / "small"), "--memory-mb", "8"],
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 3, done.stdout + done.stderr
    assert not list((tmp_path / "small").rglob("*.png"))
    done = subprocess.run([*run, "--out", str(tmp_path / "enough"), "--memory-mb", "1024"],
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "enough" / "graphs" / "g.png").is_file()


# ------------------------------------------------------------------ jailed runs

@needs_graphviz
def test_it_draws_every_source_as_svg_png_and_pdf(tmp_path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "system.dot").write_text(GOOD, encoding="utf-8")
    (ws / "sub" / "ring.gv").write_text("graph { layout=circo; a -- b -- c -- d -- a }\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert "drew 2 of 2" in outcome.detail
    names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert names == ["graphs/sub/ring.pdf", "graphs/sub/ring.png",
                     "graphs/sub/ring.svg", "graphs/system.pdf",
                     "graphs/system.png", "graphs/system.svg", "render.json"]
    svg = (out / "graphs" / "system.svg").read_text(encoding="utf-8")
    assert "<svg" in svg and "Generated by graphviz version 16.1.1" in svg
    assert "back end" in svg and "request" in svg
    assert (out / "graphs" / "system.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert (out / "graphs" / "system.pdf").read_bytes().startswith(b"%PDF-")
    kinds = sorted({(o.name, o.kind) for o in outcome.outputs})
    assert kinds == [("more", "data"), ("pdf", "pdf"), ("png", "image"), ("summary", "data"),
                     ("svg", "image")]
    rows = {r["source"]: r for r in _summary(out)["graphs"]}
    assert rows["sub/ring.gv"]["outputs"] == ["graphs/sub/ring.svg", "graphs/sub/ring.png",
                                              "graphs/sub/ring.pdf"]
    assert _tree(ws) == before


@needs_graphviz
def test_every_layout_engine_it_ships_draws(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    for k in LAYOUTS:
        (ws / f"{k}.dot").write_text(f"graph {{ layout={k}; a -- b; b -- c; c -- a; c -- d }}\n", encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert f"drew {len(LAYOUTS)} of {len(LAYOUTS)}" in outcome.detail
    for k in LAYOUTS:
        assert "<svg" in (out / "graphs" / f"{k}.svg").read_text(encoding="utf-8"), k


@needs_graphviz
def test_it_draws_the_tasks_dot_blocks_when_given_no_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Two views.\n\n```dot\ndigraph { web -> api }\n```\n\nand\n\n"
                    "```graphviz\ndigraph { api -> db }\n```\n", encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    assert sorted(p.name for p in (out / "graphs").iterdir()) == [
        "graph-1.pdf", "graph-1.png", "graph-1.svg",
        "graph-2.pdf", "graph-2.png", "graph-2.svg"]
    assert ">db<" in (out / "graphs" / "graph-2.svg").read_text(encoding="utf-8")
    assert list(ws.iterdir()) == []


@needs_graphviz
def test_a_source_it_cannot_draw_is_named_and_leaves_no_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "good.dot").write_text(GOOD, encoding="utf-8")
    (ws / "broken.dot").write_text(BAD, encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert "drew 1 of 2" in outcome.detail
    problems = "\n".join(outcome.problems)
    assert "broken.dot: not drawn" in problems and "syntax error" in problems
    assert sorted(p.name for p in (out / "graphs").iterdir()) == [
        "good.pdf", "good.png", "good.svg"]


@needs_graphviz
def test_it_reads_nothing_of_the_computer_outside_its_jail(tmp_path):
    # An image named by its path outside what the jail binds is not there to read: dot
    # warns and draws the node without it.
    secret = tmp_path / "secret.svg"
    secret.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9">'
                      '<text>TOPSECRET</text></svg>', encoding="utf-8")
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    (ws / "peek.dot").write_text(f'digraph {{ a [image="{secret}" label=""]; a -> b }}\n', encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path / "run")
    assert outcome.status == "completed", outcome
    svg = (out / "graphs" / "peek.svg").read_text(encoding="utf-8")
    assert "TOPSECRET" not in svg and str(secret) not in svg
    row = _summary(out)["graphs"][0]
    # (Not there, in a Linux or macOS jail; there but not its to open, in Windows' AppContainer.)
    assert any(w in row["warnings"].lower()
               for w in ("no such file", "not found", "permission denied"))


@needs_graphviz
def test_when_nothing_can_be_drawn_it_fails_and_says_why(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.gv").write_text(BAD, encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "failed"
    assert "could not draw any" in outcome.detail
    assert any("broken.gv" in p for p in outcome.problems)
    assert not (out / "graphs").exists() or not any((out / "graphs").rglob("*.svg"))



# Its other formats and its own options (its layout engine, attributes), from the task.
def test_its_formats_and_options_come_from_the_task(tmp_path):
    from adapters.graphviz_adapter import runner
    from tests.entries.test_sbom_config_doc_entries import _ctx

    ctx = _ctx("graphviz", tmp_path, task="formats: svg, json, xdot\ngraphviz: -Kneato "
                                           "-Grankdir=LR -Nshape=box\n")
    (ctx.workspace / "a.dot").write_text("digraph { a -> b }\n", encoding="utf-8")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert argv[argv.index("--formats") + 1] == "svg,json,xdot"
    assert {"--opt=-Kneato", "--opt=-Grankdir=LR", "--opt=-Nshape=box"} <= set(argv)
    (tmp_path / "task.md").write_text("graphviz: -o /etc/x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Haskap sets"):
        runner.RUNNER.prepare(ctx)


# Its other -T output formats, and a renderer named per format (png:cairo), are accepted from a
# formats: line; a format this release no longer has is refused with dot's real list.
def test_it_accepts_other_output_formats_and_a_renderer_choice(tmp_path):
    from adapters.graphviz_adapter import runner
    from tests.entries.test_sbom_config_doc_entries import _ctx

    ctx = _ctx("graphviz", tmp_path, task="formats: ascii, dot_json, png:cairo\n")
    (ctx.workspace / "a.dot").write_text("digraph { a -> b }\n")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert argv[argv.index("--formats") + 1] == "ascii,dot_json,png:cairo"
    assert "ascii" in runner.ALL_FORMATS and "svg_inline" in runner.ALL_FORMATS
    # vdx, vml and mp are gone from this Graphviz, so the allow-list no longer offers them.
    assert not {"vdx", "vml", "mp"} & set(runner.ALL_FORMATS)
    (tmp_path / "task.md").write_text("formats: vdx\n")
    with pytest.raises(ValueError, match="dot writes no vdx"):
        runner.RUNNER.prepare(ctx)


# A GraphML sample, which Graphviz's graphml2gv converter turns into DOT before dot draws it.
GRAPHML = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">\n'
           '  <graph id="G" edgedefault="directed">\n'
           '    <node id="web"/><node id="db"/>\n'
           '    <edge source="web" target="db"/>\n'
           '  </graph>\n</graphml>\n')


# A graph file that is not DOT (GraphML here) is turned into DOT by its converter, in the jail,
# then drawn like any other source; the runner and shim agree on the formats they accept.
@needs_graphviz
def test_it_draws_a_graphml_file_through_its_converter(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "g.graphml").write_text(GRAPHML)
    task = tmp_path / "task.md"
    task.write_text("formats: svg\n")
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    assert "drew 1 of 1" in outcome.detail
    svg = (out / "graphs" / "g.svg").read_text()
    assert "<svg" in svg
    assert {".graphml", ".gml", ".gxl", ".mtx"} <= set(_module("runner.py").SUFFIXES)


# Graphviz's own tools as "pipe:" lines, in order, before dot draws the result (kept as
# <name>.piped.gv); only its tools, never one writing elsewhere, a gvpr program of the working
# copy alone.
def test_its_tools_pipe_each_source_before_it_is_drawn(tmp_path):
    from types import SimpleNamespace

    from adapters.graphviz_adapter import runner

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "p.gvpr").write_text("N { label = name }\n", encoding="utf-8")
    ctx = SimpleNamespace(workspace=ws)
    assert runner.pipe_of(ctx, "pipe: unflatten -l 3\npipe: tred\n") == [
        ["unflatten", "-l", "3"], ["tred"]]
    assert runner.pipe_of(ctx, "pipe: gvpr -c -f p.gvpr\n") == [
        ["gvpr", "-c", "-f", str((ws / "p.gvpr").resolve())]]
    for bad in ("pipe: rm -rf /\n", "pipe: tred -o x\n", "pipe: gvpr -f ../x\n"):
        with pytest.raises(ValueError):
            runner.pipe_of(ctx, bad)


@pytest.mark.skipif(not _ready(), reason="Graphviz is not installed here, or no sandbox")
def test_tred_removes_a_redundant_edge_in_its_jail(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "g.dot").write_text("digraph { a -> b; b -> c; a -> c; }\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("pipe: tred\nformats: svg\n", encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    piped = (out / "graphs" / "g.piped.gv").read_text(encoding="utf-8")
    assert "a -> b" in piped and "b -> c" in piped and "a -> c" not in piped
    assert (out / "graphs" / "g.svg").read_text(encoding="utf-8").count("class=\"edge\"") == 2


# Debian's arm64 build carries no plugin configuration and no run path: the project's x64 build
# without its config8 stands in for it (its programs then find no plugin: "dot -c needs to be
# run"), and in its jail the shim gives each program its libraries and a configuration of the
# run's own, so every layout and tool still works.
@pytest.mark.skipif(not _ready(), reason="Graphviz is not installed here, or no sandbox")
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Debian's layout (shared objects found through LD_LIBRARY_PATH) is "
                           "Linux arm64's; the Windows build carries its DLLs beside dot")
def test_a_build_laid_out_as_debians_draws_in_its_jail(tmp_path):
    own = install.installed(_entry())
    # Inside the run's own folder, which its jail may read.
    debian = tmp_path / "debian"
    shutil.copytree(own, debian, symlinks=True)
    (debian / "lib" / "graphviz" / "config8").unlink()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "g.dot").write_text("digraph { a -> b; b -> c; a -> c; }\n", encoding="utf-8")
    (ws / "n.dot").write_text("digraph { layout=neato; a -> b -> c; c -> a }\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("pipe: tred\n", encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path, {"task": task}, installed=debian)
    assert outcome.status == "completed", outcome
    assert "drew 2 of 2" in outcome.detail
    for name in ("g", "n"):
        assert "<svg" in (out / "graphs" / f"{name}.svg").read_text(encoding="utf-8")
        assert (out / "graphs" / f"{name}.png").read_bytes().startswith(b"\x89PNG")
        assert (out / "graphs" / f"{name}.pdf").read_bytes().startswith(b"%PDF-")
    assert "a -> c" not in (out / "graphs" / "g.piped.gv").read_text(encoding="utf-8")
    assert not (debian / "lib" / "graphviz" / "config8").exists()


# The three programs built for Linux arm64 from the release's source (install.builds), built here
# for this computer in the installer's own build jail: each writes what the project's own build of
# it writes, for every graph. Skipped without its x64 build or gitlab.com.
@pytest.mark.skipif("gitlab.com" not in __import__("os").environ.get(
    "HASKAP_NETWORK_ALLOW", "").split(","), reason="its source is on gitlab.com "
    "(HASKAP_NETWORK_ALLOW)")
@pytest.mark.skipif(not sys.platform.startswith("linux")
                    or install.installed(registry.entries()[ENTRY]) is None,
                    reason="graphviz is not installed here")
def test_the_programs_debian_leaves_out_are_built_as_the_project_builds_them(tmp_path):
    from harness.entries import source_build
    i, work = _entry().manifest.install, tmp_path / "install"
    source = i.extra["linux-arm64"][-1]
    got = tmp_path / "source.tar.xz"
    install._fetch(source.url, source.sha256, got, "", source.size)
    install._place(source, got, work)
    (work / "bin").mkdir()
    (tmp_path / "scratch").mkdir()
    source_build.build(_entry(), i.builds["linux-arm64"][0], work, tmp_path / "dest",
                       tmp_path / "scratch")
    assert not (work / "graphviz-src").exists()
    own = install.installed(_entry())
    graphs = {"d": "digraph { a -> b -> c -> a; c -> d; d -> e; e -> d }",
              "u": "graph { a -- b -- c -- a; c -- d; d -- e -- f -- d; f -- g [len=3] }"}
    for name, text in graphs.items():
        (tmp_path / f"{name}.gv").write_text(text, encoding="utf-8")
    for words in (["acyclic", "d.gv"], ["acyclic", "-n", "d.gv"], ["dijkstra", "a", "u.gv"],
                  ["dijkstra", "-d", "a", "d.gv"], ["cluster", "u.gv"], ["cluster", "-C2", "u.gv"]):
        ours, theirs = (subprocess.run([str(root / "bin" / words[0]), *words[1:]], cwd=tmp_path,
                                       capture_output=True, text=True, timeout=60, check=False)
                        for root in (work, own))
        assert (ours.returncode, ours.stdout) == (theirs.returncode, theirs.stdout), words
        assert ours.returncode in (0, 1) and (ours.stdout or "-n" in words), ours.stderr


# Its Linux arm64 build on an arm64 userland: Debian's pinned packages, fetched and unpacked by
# the real installer, run by the adapter's own program under user-mode emulation
# (HASKAP_QEMU_AARCH64, a qemu-aarch64; HASKAP_ARM64_SYSROOT, an arm64 Debian root with the
# libraries Graphviz loads from the computer: cairo, pango, expat, ltdl, gd, rsvg, webp...): dot
# -c writes its plugin configuration, every layout engine draws in each format, and its graph
# tools pipe. Skipped without both, and snapshot.debian.org and launchpad.net (its GTS, which
# redirects to launchpadlibrarian.net) for its downloads (HASKAP_NETWORK_ALLOW).
@pytest.mark.skipif(not (__import__("os").environ.get("HASKAP_QEMU_AARCH64")
                         and __import__("os").environ.get("HASKAP_ARM64_SYSROOT")
                         and {"snapshot.debian.org", "launchpad.net",
                              "launchpadlibrarian.net"} <= set(__import__("os").environ.get(
                                  "HASKAP_NETWORK_ALLOW", "").split(","))),
                    reason="no arm64 emulator and sysroot (HASKAP_QEMU_AARCH64, "
                           "HASKAP_ARM64_SYSROOT), or not its download hosts "
                           "(HASKAP_NETWORK_ALLOW)")
def test_its_linux_arm64_build_draws_on_an_arm64_userland(tmp_path):
    import os

    qemu, root = os.environ["HASKAP_QEMU_AARCH64"], os.environ["HASKAP_ARM64_SYSROOT"]
    i = _entry().manifest.install
    work = tmp_path / "install"
    for d in [i.release["linux-arm64"], *i.extra["linux-arm64"]]:
        got = tmp_path / Path(d.url).name
        install._fetch(d.url, d.sha256, got, "", d.size or 0)
        install._place(d, got, work)
    assert not (work / "lib" / "graphviz" / "config8").exists()
    # Each of its programs started by the emulator, from where the installer put it.
    (work / "bin").rename(work / "arm64")
    (work / "bin").mkdir()
    for p in sorted((work / "arm64").iterdir()):
        w = work / "bin" / p.name
        w.write_text(f'#!/bin/sh\nexec "{qemu}" -L "{root}" "{p}" "$@"\n', encoding="utf-8")
        w.chmod(0o755)
    ws = tmp_path / "ws"
    ws.mkdir()
    engines = ("dot", "neato", "fdp", "sfdp", "circo", "twopi", "osage", "patchwork")
    for k in engines:
        (ws / f"{k}.dot").write_text(f"digraph {{ layout={k}; a -> b; b -> c; a -> c }}\n", encoding="utf-8")
    shim = Path(entry_run.__file__).parents[2] / "adapters" / "graphviz_adapter" / "shim" \
        / "haskap_graphviz_render.py"
    out = tmp_path / "out"
    # (No address-space limit: the emulator reserves the guest's whole address space.)
    done = subprocess.run(
        [sys.executable, "-I", str(shim), "--dot", str(work / "bin" / "dot"), "--libs",
         str(work / "lib"), "--pipe", json.dumps([["tred"], ["unflatten", "-l", "2"]]),
         "--out", str(out), "--sources", str(ws), "--formats", "svg,png,pdf,jpg,json",
         "--timeout", "300", "--memory-mb", "0"],
        capture_output=True, text=True, timeout=1800, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    summary = json.loads((out / "render.json").read_text(encoding="utf-8"))
    assert summary["rendered"] == len(engines), summary
    for k in engines:
        assert "<svg" in (out / "graphs" / f"{k}.svg").read_text(encoding="utf-8")
        assert (out / "graphs" / f"{k}.png").read_bytes().startswith(b"\x89PNG")
        assert (out / "graphs" / f"{k}.pdf").read_bytes().startswith(b"%PDF-")
        assert (out / "graphs" / f"{k}.jpg").read_bytes().startswith(b"\xff\xd8")
        assert "a -> c" not in (out / "graphs" / f"{k}.piped.gv").read_text(encoding="utf-8")
