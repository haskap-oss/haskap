# tests/entries/test_mermaid_cli_adapter.py
# Purpose: Runs the real, pinned Mermaid CLI (mmdc on the pinned Node, drawing in the pinned
#   Chrome Headless Shell) through its adapter in its own bubblewrap jail (Haskap's entry
#   broker, no network: it calls no model): it draws the Mermaid files of its workspace or
#   sources folder (or the ```mermaid blocks of the task) as SVG, PNG and PDF, names each
#   source it could not draw with Mermaid's own words and keeps no partial file of it,
#   reaches no network (an image on the web is not fetched), leaves no browser running and
#   leaves its sources unchanged. Also checks its manifest (the same Chrome and Node pins as
#   the playwright-test entry; every package of its lockfile pinned where npm places it),
#   its pinned upstream copy and the runner's choice of what to draw.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where Mermaid
#   is not installed (`harness entries install mermaid-cli`) or bubblewrap cannot start a
#   sandbox.

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from harness.entries import broker, install, needs, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix
from tests.entries.test_run_entry import _bwrap_works
from tests.support.sources import assert_source

ENTRY = "mermaid-cli"
GOOD = "flowchart LR\n  user[User] -->|request| api[API]\n  api --> db[(Database)]\n"
SEQUENCE = "sequenceDiagram\n  Alice->>Bob: Hello Bob\n  Bob-->>Alice: Hi Alice\n"
BAD = "graph TD\n  A --> \n  {{{\n"
# An image on the web: Mermaid must fetch it to measure it, and the jail has no network.
REMOTE = ('flowchart TD\n  A@{ img: "https://mermaid.js.org/mermaid-logo.svg", label: "Logo",'
          ' pos: "t", h: 60 }\n  A --> B[Next]\n')


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _ready() -> bool:
    e = _entry()
    return (e is not None and install.installed(e) is not None and _bwrap_works()
            # Its jail reads the public web (network web: public), which this computer's
            # sandbox may refuse (on Windows: harness.entries.needs.WINDOWS_NETWORK).
            and not needs.network_problem(e.manifest))


needs_mermaid = pytest.mark.skipif(not _ready(), reason=(
    "Mermaid is not installed here, no sandbox, or this computer's sandbox refuses the public "
    "web"))


class _NoGrant:
    # The grant keep-alive the wait loop calls; a renderer holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


# Returns: The context of a run of Mermaid's render entry point over ``workspace`` with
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


# Returns: The pids of pinned Chrome Headless Shell processes running now.
def _browsers() -> set[str]:
    if sys.platform == "win32":
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             ("Get-CimInstance Win32_Process -Filter \"Name='chrome-headless-shell.exe'\" | "
             "Where-Object { $_.ExecutablePath -like '*\\entries\\mermaid-cli\\*' } | "
             "ForEach-Object { $_.ProcessId }")],
            capture_output=True, text=True, check=False)
        return set(done.stdout.split())
    done = subprocess.run(["pgrep", "-f", "entries/mermaid-cli/.*/chrome-headless-shell"],
                          capture_output=True, text=True, check=False)
    return set(done.stdout.split())


# Runs Mermaid over ``workspace`` in its own jail through the broker, as
# harness.entries.run does after its support check: the adapter's launch plan, the broker's
# checks and jail, outputs collected and checked, the adapter's reading of its exit.
# Returns: (the Outcome, the outputs folder, the broker's exit event).
def render(workspace: Path, run_dir: Path, inputs: dict[str, Path] | None = None):
    entry = registry.entries()[ENTRY]
    ctx = _ctx(workspace, run_dir, dict(inputs or {}))
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxmm-", dir="/tmp" if sys.platform != "win32" else None))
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


# Returns: The module in file ``name`` of Mermaid's adapter folder.
def _module(name: str):
    spec = importlib.util.spec_from_file_location(
        "haskap_test_mm_" + Path(name).stem, registry.entries()[ENTRY].adapter_dir / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_calls_no_model_and_draws_typed_pictures():
    e = _entry()
    assert e is not None, "mermaid-cli is not listed in adapters/index.yaml"
    m = e.manifest
    assert_source(e)
    assert m.upstream.licence == "MIT" and m.upstream.tag == "12.2.0"
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "no-commands"
    assert m.controls["search"] == "blocked" and m.network.hosts == ()
    assert m.sandbox.workspace == "ro"
    assert m.install.method == "release"
    assert m.install.program == "packages/node_modules/@mermaid-js/mermaid-cli/src/cli.js"
    (point,) = m.entry_points
    assert [(o.name, o.kind) for o in point.outputs] == [
        ("svg", "image"), ("png", "image"), ("pdf", "pdf"), ("markdown", "data"),
        ("summary", "data")]


def test_it_pins_the_same_chrome_and_node_as_playwright_test():
    mine, theirs = _entry().manifest.install, registry.entries()["playwright-test"].manifest.install
    # On every platform: Chrome Headless Shell and Node for each (on Windows x64, which the
    # playwright-test entry does not pin, the same builds for win64, as its CDN and nodejs.org
    # publish them).
    every = ["darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64"]
    assert sorted(mine.release) == sorted(mine.extra) == [*every, "windows-x64"]
    for p in every:
        a, b = mine.release[p], theirs.release[p]
        # (Playwright Test keeps it where Playwright looks for it, beside its other browsers.)
        assert (a.url, a.sha256, a.unpack) == (b.url, b.sha256, b.unpack), p
        assert mine.extra[p] == theirs.extra[p][:1], p
    win = mine.release["windows-x64"]
    assert win.url == ("https://cdn.playwright.dev/builds/cft/156.0.8078.4/win64/"
                       "chrome-headless-shell-win64.zip")
    assert win.sha256 == "5af4c82cf4b351ec4bad4c71dcf938af14fccea8a0eb0d5c2a7b49ccc922698c"
    (node,) = mine.extra["windows-x64"]
    assert node.url == "https://nodejs.org/dist/v24.21.0/node-v24.21.0-win-x64.zip"
    assert node.sha256 == "158f7685b44de51f6c0df1d153526cbcd3e1bc739a8dfc607721cef75de9e541"
    assert node.only == ("node-v24.21.0-win-x64/node.exe", "node-v24.21.0-win-x64/LICENSE")
    assert _entry().manifest.platforms == ("linux-x64", "linux-arm64", "darwin-x64",
                                           "darwin-arm64", "windows-x64")


def test_every_package_of_its_lockfile_is_pinned_where_npm_places_it():
    e = _entry()
    lock = json.loads((e.adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = lock["packages"]
    assert pkgs[""]["dependencies"] == {"@mermaid-js/mermaid-cli": e.manifest.upstream.tag}
    assert pkgs["node_modules/@mermaid-js/mermaid-cli"]["version"] == e.manifest.upstream.tag
    wanted = {f"packages/{k}": v["resolved"] for k, v in pkgs.items()
              if k and not v.get("optional") and not v.get("dev")}
    data = {d.to: d for d in e.manifest.install.data}
    assert {to: d.url for to, d in data.items()} == wanted
    assert all(d.unpack == "tar.gz" and d.strip == 1 and d.size > 0 for d in data.values())
    assert all(u.startswith("https://registry.npmjs.org/") for u in wanted.values())
    # Puppeteer is there (Mermaid CLI's peer dependency); no install script is ever run.
    assert "packages/node_modules/puppeteer" in data
    assert "packages/node_modules/mermaid" in data


def test_it_works_on_every_connection_because_it_calls_no_model():
    m = _entry().manifest
    wanted = [c for c in CONNECTIONS if c != "local"]
    got = {c: support.refusal(m, c) for c in wanted}
    # Only what this computer's sandbox cannot give its network (the public web, on Windows:
    # harness.entries.needs.WINDOWS_NETWORK) refuses it, the same on each.
    why = needs.network_problem(m)
    if why:
        assert all(why in w for w in got.values()), got
    else:
        assert got == dict.fromkeys(wanted, "")


# ------------------------------------------------------------------ what it draws

def test_it_draws_the_sources_folder_else_the_workspace_else_the_task(tmp_path):
    ws, src = tmp_path / "ws", tmp_path / "src"
    ws.mkdir()
    src.mkdir()
    (ws / ".git").mkdir()
    (ws / ".git" / "hidden.mmd").write_text(GOOD, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Draw it.\n\n```mermaid\ngraph TD; a-->b\n```\n", encoding="utf-8")
    installed = tmp_path / "install"
    mod = _module("runner.py")
    for rel in ("packages/node_modules/@mermaid-js/mermaid-cli/src/cli.js", mod.NODE,
                mod.BROWSER):
        (installed / rel).parent.mkdir(parents=True, exist_ok=True)
        (installed / rel).write_text("", encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()[ENTRY])
    ctx = _ctx(ws, tmp_path / "r1", {"task": task}, installed)
    plan = runner.prepare(ctx)
    assert plan.argv[plan.argv.index("--task") + 1] == str(task)
    assert str(task) in map(str, plan.ro)
    assert plan.argv[plan.argv.index("--node") + 1] == str(installed / mod.NODE)
    # Puppeteer is given the pinned browser, a pipe (on Windows its debugging port: Chrome
    # never answers on the pipe in Windows' sandbox), and no other option.
    config = Path(plan.argv[plan.argv.index("--puppeteer") + 1])
    assert config.parent == ctx.scratch
    assert json.loads(config.read_text(encoding="utf-8")) == {
        "executablePath": str(installed / mod.BROWSER), "pipe": sys.platform != "win32",
        "args": ["--no-sandbox"]}
    (ws / "a.mermaid").write_text(GOOD, encoding="utf-8")
    plan = runner.prepare(_ctx(ws, tmp_path / "r2", {"task": task}, installed))
    assert plan.argv[plan.argv.index("--sources") + 1] == str(ws)
    (src / "b.mmd").write_text(GOOD, encoding="utf-8")
    plan = runner.prepare(_ctx(ws, tmp_path / "r3", {"task": task, "sources": src}, installed))
    assert plan.argv[plan.argv.index("--sources") + 1] == str(src)
    # Nothing that could hold a key reaches it: its own folders only.
    assert set(plan.env) == {"HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG",
                             "NO_COLOR", "PATH"}
    assert plan.argv[0] == "/usr/bin/python3" and plan.argv[1] == "-I"
    # No Mermaid configuration is passed: Mermaid's default, strict security level holds.
    assert not {"-c", "--configFile", "-C", "--cssFile"} & set(plan.argv)


def test_with_nothing_to_draw_it_does_not_start(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Draw me a diagram of the system.\n\n```dot\ndigraph { a -> b }\n```\n", encoding="utf-8")
    runner = entry_run.load_runner(registry.entries()[ENTRY])
    with pytest.raises(ValueError, match="nothing to draw"):
        runner.prepare(_ctx(ws, tmp_path / "r", {"task": task}))
    with pytest.raises(ValueError, match="must be a folder"):
        runner.prepare(_ctx(ws, tmp_path / "r", {"sources": task}))


def test_the_shim_finds_mermaid_blocks_by_the_runners_rule_and_names_without_clashes():
    shim, runner = _module("shim/haskap_mermaid_render.py"), _module("runner.py")
    text = ("x\n```mermaid\ngraph TD; a-->b\n```\n\n``` mermaid\npie\n```\n```mermaid\n\n```\n"
            "```d2\ne\n```\n")
    assert shim.blocks_in(text) == ["graph TD; a-->b\n", "pie\n"]
    assert shim.FENCE.pattern == runner.FENCE.pattern and shim.FENCE.flags == runner.FENCE.flags
    assert shim.SUFFIXES == runner.SUFFIXES
    assert shim.names_for(["a.mmd", "a.mermaid", "sub/b.mmd"]) == {
        "a.mmd": "a.mmd", "a.mermaid": "a.mermaid", "sub/b.mmd": "sub/b"}


# ------------------------------------------------------------------ jailed runs

@needs_mermaid
def test_it_draws_every_source_as_svg_png_and_pdf(tmp_path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "system.mmd").write_text(GOOD, encoding="utf-8")
    (ws / "sub" / "hello.mermaid").write_text(SEQUENCE, encoding="utf-8")
    before = _tree(ws)
    running = _browsers()
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert outcome.problems == ()
    assert "drew 2 of 2" in outcome.detail
    names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert names == ["diagrams/sub/hello.pdf", "diagrams/sub/hello.png",
                     "diagrams/sub/hello.svg", "diagrams/system.pdf", "diagrams/system.png",
                     "diagrams/system.svg", "render.json"]
    svg = (out / "diagrams" / "system.svg").read_text(encoding="utf-8")
    assert "<svg" in svg and "Database" in svg and "request" in svg
    assert "Hello Bob" in (out / "diagrams" / "sub" / "hello.svg").read_text(encoding="utf-8")
    assert (out / "diagrams" / "system.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert (out / "diagrams" / "system.pdf").read_bytes().startswith(b"%PDF-")
    kinds = sorted({(o.name, o.kind) for o in outcome.outputs})
    assert kinds == [("pdf", "pdf"), ("png", "image"), ("summary", "data"), ("svg", "image")]
    rows = {r["source"]: r for r in _summary(out)["diagrams"]}
    assert rows["sub/hello.mermaid"]["outputs"] == [
        "diagrams/sub/hello.svg", "diagrams/sub/hello.png", "diagrams/sub/hello.pdf"]
    assert _tree(ws) == before
    # Every browser it started ended with it.
    assert _browsers() <= running


# Its Markdown mode ("markdown: on"): each Markdown file with ```mermaid blocks drawn by mmdc's
# own Markdown mode, a copy with each block a picture, the pictures beside it.
@needs_mermaid
def test_its_markdown_mode_draws_each_documents_diagrams_in_place(tmp_path):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "design.md").write_text(
        "# Design\n\n```mermaid\nflowchart LR\n  web --> api\n```\n\nThe end.\n", encoding="utf-8")
    (ws / "plain.md").write_text("# No diagrams here\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("markdown: on\nformats: svg\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    doc = (out / "markdown" / "docs" / "design.md").read_text(encoding="utf-8")
    assert "```mermaid" not in doc and "The end." in doc and ".svg" in doc
    pictures = sorted(p.name for p in (out / "markdown" / "docs").glob("*.svg"))
    assert pictures and "api" in (out / "markdown" / "docs" / pictures[0]).read_text(encoding="utf-8")
    assert not (out / "markdown" / "plain.md").exists()
    assert _tree(ws) == before


@needs_mermaid
def test_it_draws_the_tasks_mermaid_blocks_when_given_no_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Two views.\n\n```mermaid\nflowchart LR\n  web --> api\n```\n\nand\n\n"
                    "```mermaid\npie title Share\n  \"api\" : 3\n  \"db\" : 1\n```\n", encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path, {"task": task})
    assert outcome.status == "completed", outcome
    assert sorted(p.name for p in (out / "diagrams").iterdir()) == [
        "diagram-1.pdf", "diagram-1.png", "diagram-1.svg",
        "diagram-2.pdf", "diagram-2.png", "diagram-2.svg"]
    assert "Share" in (out / "diagrams" / "diagram-2.svg").read_text(encoding="utf-8")
    assert list(ws.iterdir()) == []


@needs_mermaid
def test_a_source_it_cannot_draw_is_named_and_leaves_no_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "good.mmd").write_text(GOOD, encoding="utf-8")
    (ws / "broken.mmd").write_text(BAD, encoding="utf-8")
    (ws / "remote.mmd").write_text(REMOTE, encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert "drew 1 of 3" in outcome.detail
    problems = "\n".join(outcome.problems)
    assert "broken.mmd: not drawn" in problems and "Parse error on line 3" in problems
    # No network: the image on the web could not be fetched, so that diagram is not drawn.
    assert "remote.mmd: not drawn" in problems
    assert sorted(p.name for p in (out / "diagrams").iterdir()) == [
        "good.pdf", "good.png", "good.svg"]


@needs_mermaid
def test_when_nothing_can_be_drawn_it_fails_and_says_why(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "broken.mmd").write_text(BAD, encoding="utf-8")
    outcome, out, _ = render(ws, tmp_path)
    assert outcome.status == "failed"
    assert "could not draw any" in outcome.detail
    assert any("broken.mmd" in p and "Parse error" in p for p in outcome.problems)
    assert not (out / "diagrams").exists() or not any((out / "diagrams").rglob("*.svg"))


# Its options from the task (its theme, size, background, its configuration file of the working
# copy), its formats; a configuration that would loosen its securityLevel is refused.
def test_its_options_and_formats_come_from_the_task(tmp_path):
    from adapters.mermaid_cli_adapter import runner
    from tests.entries.test_sbom_config_doc_entries import _ctx

    ctx = _ctx("mermaid-cli", tmp_path, task="formats: svg\nmermaid: -t dark -b transparent "
                                              "-c mermaid.json\n")
    (ctx.workspace / "a.mmd").write_text("graph TD; a-->b\n", encoding="utf-8")
    (ctx.workspace / "mermaid.json").write_text('{"theme": "forest"}', encoding="utf-8")
    ctx.scratch.mkdir(parents=True, exist_ok=True)
    (ctx.install_dir / "node" / "bin").mkdir(parents=True, exist_ok=True)
    (ctx.install_dir / "node" / "bin" / "node").write_text("", encoding="utf-8")
    from unittest import mock

    with mock.patch.object(runner, "puppeteer_options", lambda _i: {}), \
            mock.patch("pathlib.Path.is_file", lambda self: True):
        argv = list(runner.RUNNER.prepare(ctx).argv)
    assert argv[argv.index("--formats") + 1] == "svg"
    assert "--opt=-t" in argv and "--opt=dark" in argv
    assert f"--opt={(ctx.workspace / 'mermaid.json').resolve()}" in argv
    (ctx.workspace / "mermaid.json").write_text('{"securityLevel": "loose"}', encoding="utf-8")
    with pytest.raises(ValueError, match="securityLevel"):
        runner.task_options(ctx)
