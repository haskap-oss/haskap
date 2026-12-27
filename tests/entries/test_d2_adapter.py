# tests/entries/test_d2_adapter.py
# Purpose: Runs the real, pinned D2 through its adapter in its own bubblewrap jail (Haskap's
#   entry broker, its one way out a socket nothing answers): it draws the D2 files of its
#   workspace or sources folder (or the ```d2 blocks of the task) as SVG and PNG, a source
#   with layers as one picture per board, names each source it could not draw with d2's own
#   words and keeps no partial picture of it, reaches no network (an image on the web is not
#   fetched), and leaves its sources unchanged. Also checks its manifest, that its upstream
#   copy is the pinned commit unchanged, and the runner's choice of what to draw.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where D2 is not
#   installed (`harness entries install d2`) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from harness.entries import broker, install, needs, registry, support
from harness.entries import kinds as artifacts
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix
from tests.entries.test_run_entry import _bwrap_works
from tests.support.sources import assert_source

GOOD = ("vars: {d2-config: {layout-engine: elk}}\n"
        "user -> api: request\napi -> db: query\ndb: {shape: cylinder}\n")
LAYERED = "overview -> detail\nlayers: {\n  zoomed: {\n    a -> b\n  }\n}\n"
BAD = "x -> \n{{{\n"
# An icon on the web: d2 must fetch it to bundle it, and the jail has no network.
REMOTE = "x -> y\ny: {icon: https://icons.terrastruct.com/essentials/087-display.svg}\n"


def _entry():
    try:
        return registry.entries().get("d2")
    except ValueError:
        return None


def _ready() -> bool:
    e = _entry()
    return (e is not None and install.installed(e) is not None and _bwrap_works()
            # Its jail reads the public web (network web: public), which this computer's
            # sandbox may refuse (on Windows: harness.entries.needs.WINDOWS_NETWORK).
            and not needs.network_problem(e.manifest))


needs_d2 = pytest.mark.skipif(not _ready(), reason=(
    "D2 is not installed here, no sandbox, or this computer's sandbox refuses the public web"))


class _NoGrant:
    # The grant keep-alive the wait loop calls; a renderer holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


# Returns: The context of a run of D2's render entry point over ``workspace`` with
#   ``inputs``, its folders under ``run_dir``.
def _ctx(workspace: Path, run_dir: Path, inputs: dict[str, Path],
         installed: Path | None = None, point: str = "render") -> RunContext:
    entry = registry.entries()["d2"]
    out, scratch = run_dir / "out", run_dir / "scratch"
    for d in (out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    return RunContext(entry=entry, entry_point=next(p for p in entry.manifest.entry_points
                                                    if p.id == point),
                      install_dir=installed or install.installed(entry) or run_dir,
                      workspace=workspace, outputs_dir=out, scratch=scratch, inputs=inputs,
                      connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                      proxy_token="")


# Runs D2 over ``workspace`` in its own jail through the broker, as harness.entries.run
# does after its support check: the adapter's launch plan, the broker's checks and jail,
# outputs collected and checked, the adapter's reading of its exit.
# Returns: (the Outcome, the outputs folder).
def render(workspace: Path, run_dir: Path, inputs: dict[str, Path] | None = None, *,
           make_gate=None, point: str = "render"):
    entry = registry.entries()["d2"]
    ctx = _ctx(workspace, run_dir, dict(inputs or {}), point=point)
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxd2-", dir="/tmp" if os.name != "nt" else None))
    # Without a gate (``make_gate(ptmp)``, a way_out.HostsGate) its one way out is a socket
    # nothing answers: it reaches nothing.
    gate = make_gate(ptmp) if make_gate else None
    dead = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    way = "/tmp/" + (gate.path.relative_to(ptmp).as_posix() if gate else "relay.sock")
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                            "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                            "rw": [str(p) for p in plan.rw]},
                   "proxy_socket": way, "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            _NoGrant(), "", entry_run.Controls(),
                                            ctx.entry_point.timeout_s, lambda _e: None)
    finally:
        b.stop()
        dead.close()
        if gate is not None:
            gate.close()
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


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_calls_no_model_and_draws_typed_pictures():
    e = _entry()
    assert e is not None, "d2 is not listed in adapters/index.yaml"
    m = e.manifest
    assert_source(e)
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "no-commands"
    assert m.controls["search"] == "blocked"
    # The images its diagrams name by URL, on any public page (its icon library among them).
    assert m.network.web == "public" and m.network.hosts == ()
    assert m.sandbox.workspace == "ro"
    assert m.install.method == "release" and m.install.program == "bin/d2"
    assert sorted(m.install.release) == ["darwin-arm64", "darwin-x64", "linux-arm64",
                                         "linux-x64", "windows-arm64", "windows-x64"]
    assert {m.install.programs[p] for p in ("windows-x64", "windows-arm64")} == {"bin/d2.exe"}
    assert all("/v0.9.0/" in d.url for d in m.install.release.values())
    point, fmt, validate, watch = m.entry_points
    assert (fmt.id, fmt.workspace, [o.kind for o in fmt.outputs]) == ("fmt", "rw", ["files"])
    assert (validate.id, [o.kind for o in validate.outputs]) == ("validate", ["data"])
    assert (watch.id, watch.workspace) == ("watch", "rw") and m.sandbox.preview
    assert [(o.name, o.kind) for o in point.outputs] == [
        ("svg", "image"), ("png", "image"), ("more", "data"), ("summary", "data")]
    # The picture kind holds exactly the formats it writes, and a workflow step may declare
    # it (Haskap's own "diagram" kind is only Haskap's).
    assert {"svg", "png"} <= set(artifacts.get("image").formats)
    assert artifacts.agent_output_problem("image") == ""
    assert "png" in artifacts.get("image").formats


def test_it_works_on_every_connection_because_it_calls_no_model():
    m = _entry().manifest
    # (The images its diagrams name on the web, network web: public, go through the way out on
    # Windows too: harness.entries.needs.network_problem.)
    assert {c: support.refusal(m, c) for c in CONNECTIONS if c != "local"} == dict.fromkeys(
        [c for c in CONNECTIONS if c != "local"], "")


# ------------------------------------------------------------------ what it draws

def test_it_draws_the_sources_folder_else_the_workspace_else_the_task(tmp_path):
    ws, src = tmp_path / "ws", tmp_path / "src"
    ws.mkdir()
    src.mkdir()
    (ws / ".git").mkdir()
    (ws / ".git" / "hidden.d2").write_text(GOOD, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Draw it.\n\n```d2\na -> b\n```\n", encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()["d2"])
    # Its program where its installation has it (what it draws needs no real one).
    inst = tmp_path / "install"
    prog = install.program(registry.entries()["d2"], inst)
    prog.parent.mkdir(parents=True)
    prog.write_bytes(b"")
    # Nothing in the workspace but a hidden folder: the task's block.
    plan = runner.prepare(_ctx(ws, tmp_path / "r1", {"task": task}, inst))
    assert plan.argv[plan.argv.index("--task") + 1] == str(task)
    assert str(task) in map(str, plan.ro)
    (ws / "a.d2").write_text(GOOD, encoding="utf-8")
    plan = runner.prepare(_ctx(ws, tmp_path / "r2", {"task": task}, inst))
    assert plan.argv[plan.argv.index("--sources") + 1] == str(ws)
    (src / "b.d2").write_text(GOOD, encoding="utf-8")
    plan = runner.prepare(_ctx(ws, tmp_path / "r3", {"task": task, "sources": src}, inst))
    assert plan.argv[plan.argv.index("--sources") + 1] == str(src)
    # Nothing that could hold a key reaches it: its own folders only.
    assert set(plan.env) == {"HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG",
                             "NO_COLOR", "PATH"}
    assert plan.argv[0] == "/usr/bin/python3" and plan.argv[1] == "-I"


def test_with_nothing_to_draw_it_does_not_start(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Draw me a diagram of the system.\n\n```python\nprint(1)\n```\n", encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()["d2"])
    with pytest.raises(ValueError, match="nothing to draw"):
        runner.prepare(_ctx(ws, tmp_path / "r", {"task": task}))
    with pytest.raises(ValueError, match="must be a folder"):
        runner.prepare(_ctx(ws, tmp_path / "r", {"sources": task}))


# Returns: The module in file ``name`` of D2's adapter folder.
def _module(name: str):
    spec = importlib.util.spec_from_file_location(
        "haskap_test_" + Path(name).stem, registry.entries()["d2"].adapter_dir / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_shim_finds_d2_blocks_by_the_runners_rule():
    shim, runner = _module("shim/haskap_d2_render.py"), _module("runner.py")
    text = "x\n```d2\na -> b\n```\n\n``` d2\nc -> d\n```\n```d2\n\n```\n```mermaid\ne\n```\n"
    assert shim.blocks_in(text) == ["a -> b\n", "c -> d\n"]
    assert shim.FENCE.pattern == runner.FENCE.pattern and shim.FENCE.flags == runner.FENCE.flags


# ------------------------------------------------------------------ jailed runs

@needs_d2
def test_it_draws_every_source_as_svg_and_png_and_each_board_of_a_layered_one(tmp_path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "system.d2").write_text(GOOD, encoding="utf-8")
    (ws / "sub" / "layered.d2").write_text(LAYERED, encoding="utf-8")
    before = _tree(ws)
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert "drew 2 of 2" in outcome.detail
    names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert names == ["diagrams/sub/layered/index.png", "diagrams/sub/layered/index.svg",
                     "diagrams/sub/layered/zoomed.png", "diagrams/sub/layered/zoomed.svg",
                     "diagrams/system.png", "diagrams/system.svg", "render.json"]
    svg = (out / "diagrams" / "system.svg").read_text(encoding="utf-8")
    assert svg.lstrip().startswith("<?xml") and "<svg" in svg and 'data-d2-version="v0.9.0"' in svg
    assert (out / "diagrams" / "system.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    kinds = sorted({(o.name, o.kind) for o in outcome.outputs})
    assert kinds == [("more", "data"), ("png", "image"), ("summary", "data"), ("svg", "image")]
    assert len([o for o in outcome.outputs if o.name == "svg"]) == 3
    rows = {r["source"]: r for r in _summary(out)["diagrams"]}
    assert rows["system.d2"]["status"] == "rendered"
    assert rows["sub/layered.d2"]["outputs"] == [
        "diagrams/sub/layered/index.svg", "diagrams/sub/layered/zoomed.svg",
        "diagrams/sub/layered/index.png", "diagrams/sub/layered/zoomed.png"]
    assert _tree(ws) == before


@needs_d2
def test_it_draws_the_tasks_d2_blocks_when_given_no_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Two views.\n\n```d2\nweb -> api\n```\n\nand\n\n```d2\napi -> db\n```\n", encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    assert sorted(p.name for p in (out / "diagrams").iterdir()) == [
        "diagram-1.png", "diagram-1.svg", "diagram-2.png", "diagram-2.svg"]
    assert "api" in (out / "diagrams" / "diagram-2.svg").read_text(encoding="utf-8")
    assert list(ws.iterdir()) == []


@needs_d2
def test_a_source_it_cannot_draw_is_named_and_leaves_no_picture(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "good.d2").write_text(GOOD, encoding="utf-8")
    (ws / "broken.d2").write_text(BAD, encoding="utf-8")
    (ws / "remote.d2").write_text(REMOTE, encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert "drew 1 of 3" in outcome.detail
    problems = "\n".join(outcome.problems)
    assert "broken.d2: not drawn" in problems and "connection missing destination" in problems
    # Its way out unanswered here: the web icon could not be fetched, so that diagram is not
    # drawn.
    assert "remote.d2: not drawn" in problems and "icons.terrastruct.com" in problems
    pictures = sorted(p.name for p in (out / "diagrams").iterdir())
    assert pictures == ["good.png", "good.svg"]


@needs_d2
def test_when_nothing_can_be_drawn_it_fails_and_says_why(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.d2").write_text(BAD, encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "failed"
    assert "could not draw any" in outcome.detail
    assert any("broken.d2" in p for p in outcome.problems)
    assert not (out / "diagrams").exists() or not any((out / "diagrams").rglob("*.svg"))


@pytest.mark.skipif(os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                    reason="reaches the real icons.terrastruct.com (HASKAP_LIVE_PROVIDER_TESTS=1)")
@needs_d2
def test_it_draws_an_icon_from_its_library_through_exactly_its_host(tmp_path):
    from harness.entries import way_out

    ws = tmp_path / "ws"
    ws.mkdir()
    # An icon its library serves (the one REMOTE names is no longer there: 403).
    (ws / "remote.d2").write_text("x -> y\ny: {icon: https://icons.terrastruct.com/dev/go.svg}\n", encoding="utf-8")
    (ws / "elsewhere.d2").write_text("a: {icon: https://example.com/x.svg}\n", encoding="utf-8")
    gates = []

    def make_gate(ptmp):
        gates.append(way_out.HostsGate(_entry().manifest.network.hosts, parent=ptmp))
        return gates[0]

    outcome, out, _ = render(ws, tmp_path, make_gate=make_gate)
    assert outcome.status == "completed", outcome
    assert sorted(p.name for p in (out / "diagrams").iterdir()) == ["remote.png", "remote.svg"]
    assert "<image" in (out / "diagrams" / "remote.svg").read_text(encoding="utf-8")
    assert "elsewhere.d2: not drawn" in "\n".join(outcome.problems)
    assert gates[0].reached() == ["icons.terrastruct.com:443"]
    assert "example.com:443" in gates[0].refused()



# Its other formats (PDF, PowerPoint, ASCII art) and its options, from the task's lines.
def test_its_formats_and_options_come_from_the_task(tmp_path):
    import dataclasses

    from adapters.d2_adapter import runner
    from tests.entries.test_sbom_config_doc_entries import _ctx

    ctx = _ctx("d2", tmp_path, task="formats: svg, pdf, pptx, txt\nd2: --layout elk --sketch\n")
    (ctx.workspace / "a.d2").write_text("x -> y\n", encoding="utf-8")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert argv[argv.index("--formats") + 1] == "svg,pdf,pptx,txt"
    assert "--opt=--layout" in argv and "--opt=elk" in argv and "--opt=--sketch" in argv
    (tmp_path / "task.md").write_text("formats: bmp\n", encoding="utf-8")
    with pytest.raises(ValueError, match="draws"):
        runner.RUNNER.prepare(ctx)
    (tmp_path / "task.md").write_text("d2: --watch\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Haskap sets"):
        runner.RUNNER.prepare(dataclasses.replace(ctx))


@needs_d2
def test_it_draws_a_pdf_and_ascii_art_when_the_task_asks(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "flow.d2").write_text("web -> api\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("formats: pdf, txt\n", encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    assert (out / "diagrams" / "flow.pdf").read_bytes()[:5] == b"%PDF-"
    art = (out / "diagrams" / "flow.txt").read_text(encoding="utf-8")
    assert "web" in art and "api" in art


# Its formatter (`d2 fmt`) rewrites the working copy's sources in place as it lays them out;
# its validator (`d2 validate`) names each source that does not compile, in d2's words.
@needs_d2
def test_it_formats_the_working_copy_and_validates_each_source(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.d2").write_text("x->y\n  z   :   {shape: circle}\n", encoding="utf-8")
    (ws / "sub").mkdir()
    (ws / "sub" / "b.d2").write_text("p   ->   q\n", encoding="utf-8")

    def run(point):
        shutil.rmtree(tmp_path / "out", ignore_errors=True)
        return render(ws, tmp_path, point=point)

    outcome, _out, _ = run("fmt")
    assert outcome.status == "completed", outcome
    assert (ws / "a.d2").read_text(encoding="utf-8") == "x -> y\nz: {shape: circle}\n"
    assert (ws / "sub" / "b.d2").read_text(encoding="utf-8") == "p -> q\n"
    (ws / "broken.d2").write_text("a -> {\n", encoding="utf-8")
    outcome, out, _ = run("validate")
    assert outcome.status == "failed"
    record = json.loads((out / "validate.json").read_text(encoding="utf-8"))
    assert (record["sources"], record["valid"]) == (3, 2)
    assert [p.split(":")[0] for p in outcome.problems] == ["broken.d2"]
    (ws / "broken.d2").unlink()
    outcome, out, _ = run("validate")
    assert outcome.status == "completed", outcome
