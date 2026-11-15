# tests/entries/test_graphviz_adapter.py
# Purpose: Runs the real, pinned Graphviz through its adapter in its own bubblewrap jail
#   (Haskap's entry broker, no network: it calls no model): it draws the DOT files of its
#   workspace or sources folder (or the ```dot blocks of the task) as SVG, PNG and PDF with
#   every layout engine Graphviz ships, names each source it could not draw with dot's own
#   words and keeps no partial file of it, reads nothing of the computer outside its jail,
#   holds each dot to a memory limit, and leaves its sources unchanged. Also checks its
#   manifest, its pinned upstream copy, the runner's choice of what to draw, and the
#   installer's unpacking of a Debian package (Graphviz's Linux builds are .deb only).
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where Graphviz
#   is not installed (`harness entries install graphviz`) or bubblewrap cannot start a
#   sandbox.

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import shutil
import socket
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
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_run_entry import _bwrap_works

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
# Returns: (the Outcome, the outputs folder, the broker's exit event).
def render(workspace: Path, run_dir: Path, inputs: dict[str, Path] | None = None):
    entry = registry.entries()[ENTRY]
    ctx = _ctx(workspace, run_dir, dict(inputs or {}))
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxgv-", dir="/tmp"))
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(ptmp / "relay.sock"))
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
    return json.loads((out / "render.json").read_text())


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
    assert e.source_refusal() == ""
    assert m.upstream.licence == "EPL-2.0" and m.upstream.tag == "16.1.1"
    assert m.upstream.repo == "https://gitlab.com/graphviz/graphviz"
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "no-commands"
    assert m.controls["search_cap"] == "blocked" and m.network.hosts == ()
    assert m.sandbox.workspace == "ro"
    assert m.install.method == "release" and m.install.program == "bin/dot"
    assert sorted(m.install.release) == ["linux-x64"]
    build = m.install.release["linux-x64"]
    assert build.unpack == "deb" and "/graphviz-releases/16.1.1/" in build.url
    assert build.size and build.only == ("usr/bin/dot", "usr/lib")
    # GTS for the neato family of layouts, pinned beside it.
    (gts,) = m.install.extra["linux-x64"]
    assert gts.unpack == "deb" and "libgts" in gts.url and gts.to == "lib"
    (point,) = m.entry_points
    assert [(o.name, o.kind) for o in point.outputs] == [
        ("svg", "image"), ("png", "image"), ("pdf", "pdf"), ("summary", "data")]


def test_it_works_on_every_connection_because_it_calls_no_model():
    m = _entry().manifest
    wanted = [c for c in CONNECTIONS if c != "local"]
    assert {c: support.refusal(m, c) for c in wanted} == dict.fromkeys(wanted, "")


def test_its_licence_files_are_the_eclipse_public_license_2():
    src = _entry().source_dir
    for name in _entry().manifest.upstream.licence_files:
        assert (src / name).read_text().startswith("Eclipse Public License - v 2.0")


# ------------------------------------------------------------------ what it draws

def test_it_draws_the_sources_folder_else_the_workspace_else_the_task(tmp_path):
    ws, src = tmp_path / "ws", tmp_path / "src"
    ws.mkdir()
    src.mkdir()
    (ws / ".git").mkdir()
    (ws / ".git" / "hidden.dot").write_text(GOOD)
    task = tmp_path / "task.md"
    task.write_text("Draw it.\n\n```dot\ndigraph { a -> b }\n```\n")
    runner = entry_run.load_runner(registry.entries()[ENTRY])
    plan = runner.prepare(_ctx(ws, tmp_path / "r1", {"task": task}))
    assert plan.argv[plan.argv.index("--task") + 1] == str(task)
    assert str(task) in map(str, plan.ro)
    (ws / "a.gv").write_text(GOOD)
    plan = runner.prepare(_ctx(ws, tmp_path / "r2", {"task": task}))
    assert plan.argv[plan.argv.index("--sources") + 1] == str(ws)
    (src / "b.dot").write_text(GOOD)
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
    task.write_text("Draw me a graph of the system.\n\n```mermaid\ngraph TD; a-->b\n```\n")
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
    assert (work / "lib" / "libx.so.1").is_symlink()
    assert not (work / "postinst").exists() and not (work / "control").exists()


def test_a_debian_package_leading_out_or_without_data_is_refused(tmp_path):
    work = tmp_path / "install"
    d = Download(url="https://example.invalid/x.deb", sha256="0" * 64, unpack="deb")
    escape = tmp_path / "escape.deb"
    escape.write_bytes(_ar({"debian-binary": b"2.0\n",
                            "data.tar.gz": _tar({"../outside": b"x"})}))
    with pytest.raises(InstallError, match="could not be unpacked"):
        install._place(d, escape, work)
    assert not (tmp_path / "outside").exists()
    link_out = tmp_path / "link.deb"
    link_out.write_bytes(_ar({"debian-binary": b"2.0\n",
                              "data.tar.gz": _tar({}, {"./usr/lib/evil": "/etc/passwd"})}))
    with pytest.raises(InstallError, match="could not be unpacked"):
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
def test_each_dot_is_held_to_its_memory_limit(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "g.dot").write_text(GOOD)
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
    (ws / "system.dot").write_text(GOOD)
    (ws / "sub" / "ring.gv").write_text("graph { layout=circo; a -- b -- c -- d -- a }\n")
    before = _tree(ws)
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert "drew 2 of 2" in outcome.detail
    names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert names == ["graphs/sub/ring.pdf", "graphs/sub/ring.png",
                     "graphs/sub/ring.svg", "graphs/system.pdf",
                     "graphs/system.png", "graphs/system.svg", "render.json"]
    svg = (out / "graphs" / "system.svg").read_text()
    assert "<svg" in svg and "Generated by graphviz version 16.1.1" in svg
    assert "back end" in svg and "request" in svg
    assert (out / "graphs" / "system.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert (out / "graphs" / "system.pdf").read_bytes().startswith(b"%PDF-")
    kinds = sorted({(o.name, o.kind) for o in outcome.outputs})
    assert kinds == [("pdf", "pdf"), ("png", "image"), ("summary", "data"), ("svg", "image")]
    rows = {r["source"]: r for r in _summary(out)["graphs"]}
    assert rows["sub/ring.gv"]["outputs"] == ["graphs/sub/ring.svg", "graphs/sub/ring.png",
                                              "graphs/sub/ring.pdf"]
    assert _tree(ws) == before


@needs_graphviz
def test_every_layout_engine_it_ships_draws(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    for k in LAYOUTS:
        (ws / f"{k}.dot").write_text(f"graph {{ layout={k}; a -- b; b -- c; c -- a; c -- d }}\n")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert f"drew {len(LAYOUTS)} of {len(LAYOUTS)}" in outcome.detail
    for k in LAYOUTS:
        assert "<svg" in (out / "graphs" / f"{k}.svg").read_text(), k


@needs_graphviz
def test_it_draws_the_tasks_dot_blocks_when_given_no_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Two views.\n\n```dot\ndigraph { web -> api }\n```\n\nand\n\n"
                    "```graphviz\ndigraph { api -> db }\n```\n")
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    assert sorted(p.name for p in (out / "graphs").iterdir()) == [
        "graph-1.pdf", "graph-1.png", "graph-1.svg",
        "graph-2.pdf", "graph-2.png", "graph-2.svg"]
    assert ">db<" in (out / "graphs" / "graph-2.svg").read_text()
    assert list(ws.iterdir()) == []


@needs_graphviz
def test_a_source_it_cannot_draw_is_named_and_leaves_no_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "good.dot").write_text(GOOD)
    (ws / "broken.dot").write_text(BAD)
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
                      '<text>TOPSECRET</text></svg>')
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    (ws / "peek.dot").write_text(f'digraph {{ a [image="{secret}" label=""]; a -> b }}\n')
    outcome, out, _ = render(ws, tmp_path / "run")
    assert outcome.status == "completed", outcome
    svg = (out / "graphs" / "peek.svg").read_text()
    assert "TOPSECRET" not in svg and str(secret) not in svg
    row = _summary(out)["graphs"][0]
    assert "No such file" in row["warnings"] or "not found" in row["warnings"].lower()


@needs_graphviz
def test_when_nothing_can_be_drawn_it_fails_and_says_why(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.gv").write_text(BAD)
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "failed"
    assert "could not draw any" in outcome.detail
    assert any("broken.gv" in p for p in outcome.problems)
    assert not (out / "graphs").exists() or not any((out / "graphs").rglob("*.svg"))
