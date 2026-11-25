# tests/entries/test_remote_entries.py
# Purpose: The catalog's own entries on a machine, for real: each entry whose adapter now
#   runs it on a machine (the scanners, the renderers, Docling, zipline, Spec Kit, the
#   appearance pack) is run through harness.entries.run with ``machine`` set, its pinned
#   installation shipped and kept there by digest, its jail built by the same code, the
#   kernel-level exec check there for an execve-audit entry, its outputs brought back and
#   checked here by its own adapter. The orchestrators and the packs that bring an engine are
#   prepared by their own adapters and checked by the broker's remote launch, which gives
#   them exactly what it gives on this computer (a display there, a memory and process limit
#   there). The "machine" is this computer through LocalTransport (harness.entries.remote),
#   its folder on disk (/var/tmp), never memory, and kept for the whole file so each
#   installation is shipped once.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox or an entry is not installed. Run it alone (one remote test file at a time).

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, remote
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import jail, proxy
from tests.entries.test_run_entry import _bwrap_works
from tests.support.unlisted import list_for_test

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")


# zipline-reloaded is not listed (finance is not Haskap's): its run on a machine is
# tested as it was, answered for by the registry in each test.
@pytest.fixture(autouse=True)
def _listed_here(monkeypatch):
    list_for_test(monkeypatch, "zipline-reloaded")


def _installed(entry_id: str) -> bool:
    try:
        e = registry.entries().get(entry_id)
        return e is not None and install.installed(e) is not None
    except ValueError:
        return False


# The machine's folder, on disk, for the whole file (each installation shipped once).
@pytest.fixture(scope="module")
def machine_root():
    root = Path(tempfile.mkdtemp(prefix="hxr-", dir="/var/tmp"))
    spool = root.parent / (root.name + "-spool")
    spool.mkdir()
    yield root, spool
    shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(spool, ignore_errors=True)


@pytest.fixture
def machine(machine_root, monkeypatch):
    root, spool = machine_root
    # One machine passed its test (the support matrix's "machine" cell), and archives
    # are spooled on disk.
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    monkeypatch.setattr(remote, "spool_dir", lambda: str(spool))
    return root


class _Checker:
    # The run's safety check: refuses a download piped into a shell; records what it is asked.
    def __init__(self, run_dir: Path) -> None:
        self.run_dir, self.asked = str(run_dir), []

    async def check(self, action, **_kw):
        from harness.runtime import risk_checker

        self.asked.append(action.command)
        ok = "| sh" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "a download piped into a shell")


# Runs ``point`` of ``entry_id`` on the machine through harness.entries.run, its folders in
# ``run_dir``. Returns: (the Outcome, the outputs folder, its events).
def on_machine(root: Path, entry_id: str, run_dir: Path, *, workspace: Path,
               inputs: dict[str, Path] | None = None, task: str = "", point: str = ""):
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    t = remote.LocalTransport()
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      machines=lambda _mid: t, remote_root=str(root)).start()
    named = dict(inputs or {})
    if task:
        (run_dir / "task.md").write_text(task)
        named["task"] = run_dir / "task.md"
    events: list[dict] = []
    m = registry.entries()[entry_id].manifest
    try:
        outcome = entry_run.run_entry(
            entry_id, point or m.entry_points[0].id,
            proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=workspace, outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs=named, connection="api_key", model="",
            checker=_Checker(run_dir), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            machine="m1", on_event=events.append)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, run_dir / "out", events


def _folder(run_dir: Path, name: str, files: dict) -> Path:
    # Each file is its text, or a function that makes its bytes (a scanned PDF).
    d = run_dir / name
    d.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        if callable(text):
            (d / rel).write_bytes(text())
        else:
            (d / rel).write_text(text)
    return d


def _scanned_pdf() -> bytes:
    import io

    from PIL import Image, ImageDraw, ImageFont

    page = Image.new("L", (1700, 2200), 255)
    ImageDraw.Draw(page).text((150, 300), "HASKAP BERRIES", fill=0,
                              font=ImageFont.load_default(size=90))
    buf = io.BytesIO()
    page.save(buf, "PDF", resolution=200.0)
    return buf.getvalue()


HTML_BAD = ("<!doctype html><html><head><title>Shop</title></head><body>"
            "<img src='a.png'><a href='about.html'>About</a></body></html>\n")
HTML_GOOD = ("<!doctype html><html lang='en'><head><title>About</title></head><body>"
             "<main><h1>About</h1><p>We sell berries.</p></main></body></html>\n")


# zipline's toy: buy 100 shares on the first bar, on January 2024's NYSE sessions (made
# here: price 100 + i on session i; the 15th, Martin Luther King Jr. Day, closed).
ZIPLINE_STRATEGY = ("from zipline.api import order, symbol\n\n\ndef initialize(context):\n"
                    "    context.done = False\n\n\ndef handle_data(context, data):\n"
                    "    if not context.done:\n        order(symbol('AAA'), 100)\n"
                    "        context.done = True\n")
ZIPLINE_PRICES = "date,open,high,low,close,volume\n" + "".join(
    f"2024-01-{d:02d},{100 + i},{100 + i},{100 + i},{100 + i},1000000\n"
    for i, d in enumerate([2, 3, 4, 5, 8, 9, 10, 11, 12, 16, 17, 18, 19, 22, 23, 24, 25, 26,
                           29, 30, 31]))

# Each entry, the folders and task its run is given, and what its outputs must show.
CASES = {
    "gitleaks": {"ws": {"app.py": "print('no secret here')\n"},
                 "expect": lambda out: any(out.rglob("*.sarif*"))},
    "opengrep": {"ws": {"app.py": "import os\nos.system(input())\n"},
                 "expect": lambda out: any(out.rglob("*.sarif*"))},
    "lychee": {"ws": {"README.md": "See [the notes](notes.md).\n", "notes.md": "# Notes\n"},
               "expect": lambda out: any(out.iterdir())},
    "d2": {"ws": {"flow.d2": "user -> api: request\napi -> db: query\n"},
           "expect": lambda out: any(out.rglob("*.svg")) and any(out.rglob("*.png"))},
    "graphviz": {"ws": {"g.dot": "digraph G { user -> api; api -> db; }\n"},
                 "expect": lambda out: any(out.rglob("*.svg")) and any(out.rglob("*.pdf"))},
    "mermaid-cli": {"ws": {"flow.mmd": "flowchart LR\n  user --> api\n  api --> db\n"},
                    "expect": lambda out: any(out.rglob("*.svg"))},
    "docling": {"ws": {}, "inputs": {"documents": {"page.html": (
        "<html><body><h1>Haskap notes</h1><p>The haskap is a blue honeysuckle.</p>"
        "</body></html>\n")}},
        "expect": lambda out: "# Haskap notes" in "".join(
            p.read_text() for p in out.rglob("*.md"))},
    "spec-kit": {"ws": {"README.md": "# My project\n"},
                 "task": "Set it up.\nintegration: codex\n", "expect": lambda out: True},
    "zipline-reloaded": {"ws": {"strategy.py": ZIPLINE_STRATEGY, "data/AAA.csv": ZIPLINE_PRICES},
                         "task": "capital: 10000\n",
                         "expect": lambda out: json.loads((out / "performance.json").read_text())[
                             "metrics"]["trades"] == 1},
    "axe-core": {"ws": {"index.html": HTML_BAD, "about.html": HTML_GOOD},
                 "expect": lambda out: any(out.rglob("*.sarif*"))},
    "lighthouse-ci": {"ws": {"index.html": HTML_BAD, "about.html": HTML_GOOD},
                      "expect": lambda out: any(out.rglob("*.sarif*"))},
    "duckdb": {"ws": {}, "inputs": {"data": {"sales.csv": "region,amount\nnorth,10\nnorth,7\n"}},
               "task": "SELECT region, sum(amount) AS total FROM 'sales.csv' GROUP BY ALL;",
               "expect": lambda out: (out / "result.csv").read_text().splitlines()
               == ["region,total", "north,17"]},
    "ocrmypdf": {"ws": {"scan.pdf": _scanned_pdf},
                 "expect": lambda out: "HASKAP" in (out / "text.txt").read_text().upper()},
    "bandit": {"ws": {"app.py": "import pickle\n\n\ndef load(b):\n    return pickle.loads(b)\n"},
               "expect": lambda out: "B301" in (out / "findings.sarif.json").read_text()},
    "markdownlint-cli2": {"ws": {"README.md": "# Title\n\n### Skipped\n"},
                          "expect": lambda out: "MD001" in (out / "findings.sarif.json")
                          .read_text()},
    "vale": {"ws": {"README.md": "# Setup\n\nWe will utilize the tool.\n"},
             "expect": lambda out: "Microsoft.Wordiness" in (out / "findings.sarif.json")
             .read_text()},
    "guarddog": {"ws": {"node_modules/ok/package.json": '{"name": "ok"}\n',
                        "node_modules/ok/index.js": "module.exports = 1;\n"},
                 "expect": lambda out: json.loads((out / "guarddog.json").read_text())[
                     "packages"][0]["uri"] == "node_modules/ok"},
    "mutmut": {"ws": {"src/calc.py": "def add(a, b):\n    return a + b\n",
                      "tests/test_calc.py": ("from calc import add\n\n\ndef test_add():\n"
                                             "    assert add(2, 3) == 5\n"),
                      "pyproject.toml": ("[tool.mutmut]\nsource_paths = [\"src/\"]\n"
                                         "[tool.pytest.ini_options]\npythonpath = [\"src\"]\n")},
               "expect": lambda out: json.loads((out / "mutation.json").read_text())[
                   "score_percent"] is not None},
    "pynguin": {"ws": {"src/calc.py": "def add(a, b):\n    return a + b\n"},
                "task": "module: calc\nseconds: 5\n",
                "expect": lambda out: json.loads((out / "pynguin.json").read_text())[
                    "modules"][0]["module"] == "calc"},
}


@pytest.mark.parametrize("entry_id", sorted(CASES))
def test_it_runs_on_a_saved_machine_and_its_outputs_are_checked_here(machine, tmp_path,
                                                                      entry_id):
    if not _installed(entry_id):
        pytest.skip(f"{entry_id} is not installed here")
    case = CASES[entry_id]
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    ws = _folder(run_dir, "ws", case["ws"])
    inputs = {name: _folder(run_dir, name, files)
              for name, files in (case.get("inputs") or {}).items()}
    outcome, out, events = on_machine(machine, entry_id, run_dir, workspace=ws, inputs=inputs,
                                      task=case.get("task", ""))
    assert outcome.status == "completed", outcome
    assert case["expect"](out), sorted(p.name for p in out.rglob("*"))
    started = next(e for e in events if e["event"] == "adapter_started")
    assert started.get("machine") == "m1"
    # Its installation is kept there by its digest; the run's own folder is gone.
    e = registry.entries()[entry_id]
    trees = {p.name for p in (machine / "trees").iterdir()}
    assert remote.tree_digest(install.installed(e).resolve()) in trees
    assert list((machine / "runs").iterdir()) == []
    if entry_id == "spec-kit":
        # Every program it started was checked at the kernel on the machine, and the record
        # came back here.
        from harness.runtime import execve_guard

        rows = execve_guard.read_record(run_dir / execve_guard.RECORD_NAME)
        # Haskap's launch, and its own command: on the machine its program is the shipped
        # copy, so it is checked like any program rather than taken as the one trusted here.
        assert rows and all(r["decision"] == "allow" for r in rows), json.dumps(rows)
        # (And env_exec, which starts it there with its environment read from a descriptor,
        # as on this computer: harness.runtime.env_exec.)
        assert {Path(r["argv"][0]).name for r in rows} <= {"bwrap", "python", "python3"}, \
            json.dumps(rows)
        assert all(r["argv"][2] == jail.ENV_EXEC_INSIDE for r in rows
                   if Path(r["argv"][0]).name == "python3"), json.dumps(rows)
        assert (ws / ".specify" / "integration.json").is_file()


# The entries that call a model, prepared by their own adapters for a run on a machine
# and launched by the broker's remote path up to the machine: the same checks, nothing
# refused, and what only that path adds (a display there, the limits there).
MODEL_ENTRIES = {
    "bernstein": "anthropic/claude-haiku-4-5",
    "crewai": "anthropic/claude-haiku-4-5",
    "ralph-orchestrator": "anthropic/claude-haiku-4-5",
    "blender-mcp": "anthropic/claude-haiku-4-5",
    "godogen": "anthropic/claude-haiku-4-5",
    "godot-ai": "anthropic/claude-haiku-4-5",
    "playwright-test": "anthropic/claude-haiku-4-5",
    "pr-agent": "anthropic/claude-haiku-4-5",
    "goose": "anthropic/claude-haiku-4-5",
    "openhands": "anthropic/claude-haiku-4-5",
    "ui-ux-pro-max": "openai/gpt-5.4",
    "excalidraw-cli": "openai/gpt-5.4",
}


# What a launch is given of the browser Haskap runs on this computer for a machine's run
# (harness.runtime.browser_relay.BrowserService's launch side).
class _StandInRelay:
    wrapped = False

    def mounts(self):
        return []

    def env(self):
        return {"HASKAP_BROWSER_CDP": "http://127.0.0.1:9222"}

    def wrap(self, argv, python):
        self.wrapped = True
        return list(argv)


@pytest.mark.parametrize("entry_id", sorted(MODEL_ENTRIES))
def test_a_model_entry_is_launched_for_a_saved_machine_with_what_it_needs(tmp_path, entry_id,
                                                                           monkeypatch):
    from harness.entries import packs, support

    if not _installed(entry_id):
        pytest.skip(f"{entry_id} is not installed here")
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    model = MODEL_ENTRIES[entry_id]
    entry = registry.entries()[entry_id]
    m = entry.manifest
    assert support.refusal(m, "api_key", "machine") == ""
    pack = None
    if m.kind == "skill-pack":
        pack, entry = entry, packs.choose_host(entry, "api_key", model, compute="machine")
    host = entry.manifest
    run_dir = tmp_path / "run"
    ws, out, scratch = run_dir / "ws", run_dir / "out", run_dir / "scratch"
    for d in (ws, out, scratch):
        d.mkdir(parents=True)
    (run_dir / "task.md").write_text("Say hello in hello.txt.")
    # A pack whose host works in a copy of its tree has it in the scratch, which goes there.
    workdir = packs.prepare_workdir(pack, scratch) if pack else None
    ctx = RunContext(entry=entry, entry_point=host.entry_points[0],
                     install_dir=install.installed(entry), workspace=ws, outputs_dir=out,
                     scratch=scratch, inputs={"task": run_dir / "task.md"},
                     connection="api_key", model=model, proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-test-grant-token-0123456789abcdef",
                     risk_socket=broker.RISK_INSIDE,
                     skills=packs.skills(pack) if pack else (), pack=pack.id if pack else "")
    plan = entry_run.load_runner(entry).prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxl-", dir="/tmp"))
    (ptmp / "relay.sock").touch()
    (ptmp / "risk.sock").touch()
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir])
    needs = tuple(m.sandbox.needs) + tuple(host.sandbox.needs)
    # Its browser runs on this computer (broker._serve_remote starts it); here a stand-in for
    # what the launch is given of it.
    relay = _StandInRelay() if "browser" in needs else None
    try:
        got = b._launch({"op": "launch", "entry": entry.id, "machine": "m1",
                         "pack": pack.id if pack else "",
                         **({"workdir": str(workdir)} if workdir is not None else {}),
                         "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                                  "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                                  "rw": [str(p) for p in plan.rw],
                                  "hidden": [str(p) for p in plan.hidden],
                                  "sealed": [str(p) for p in plan.sealed]},
                         "proxy_socket": "/tmp/relay.sock", "risk_socket": "/tmp/risk.sock"},
                        remote=True, browser=relay)
        if relay is not None:
            # Its CDP client is pointed at the relay, its command behind the relay's forwarder.
            assert got.env["HASKAP_BROWSER_CDP"] == "http://127.0.0.1:9222" and relay.wrapped
        if "display" in needs:
            # Its X server is started there; its jail is told where.
            assert got.env.get("DISPLAY") == ":99"
        if workdir is not None:
            assert str(scratch) in [str(p) for p in plan.rw] and workdir.is_dir()
        if host.compute.max_tasks:
            # Its memory and process limit is set there, as here.
            assert got.memory_mb == host.compute.memory_mb and got.tasks_max == host.compute.max_tasks
        got.unmake()
    finally:
        shutil.rmtree(ptmp, ignore_errors=True)


# The one whose real run here is left to its own tests: OSV-Scanner reaches osv.dev through
# its allow-list (on a machine, the same gate through the tunnel home). It is prepared by its
# own adapter and launched by the broker's remote path: nothing is refused, its way out is the
# one socket that is tunnelled, and the machine's GPU is asked for as here.
@pytest.mark.parametrize("entry_id,task", [("osv-scanner", "")])
def test_a_scanner_with_hosts_is_launched_for_a_saved_machine(
        tmp_path, entry_id, task, monkeypatch):
    from harness.entries import support

    if not _installed(entry_id):
        pytest.skip(f"{entry_id} is not installed here")
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    entry = registry.entries()[entry_id]
    m = entry.manifest
    assert support.refusal(m, "api_key", "machine") == ""
    run_dir = tmp_path / "run"
    ws, out, scratch = run_dir / "ws", run_dir / "out", run_dir / "scratch"
    for d in (ws, out, scratch):
        d.mkdir(parents=True)
    (ws / "requirements.txt").write_text("requests==2.0.0\n")
    inputs = {}
    if task:
        (run_dir / "task.md").write_text(task)
        inputs["task"] = run_dir / "task.md"
    ctx = RunContext(entry=entry, entry_point=m.entry_points[0],
                     install_dir=install.installed(entry), workspace=ws, outputs_dir=out,
                     scratch=scratch, inputs=inputs, connection="api_key", model="",
                     proxy_port=broker.PROXY_PORT, proxy_token="")
    plan = entry_run.load_runner(entry).prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxl-", dir="/tmp"))
    (ptmp / "way.sock").touch()
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir])
    try:
        got = b._launch({"op": "launch", "entry": entry.id, "machine": "m1",
                         "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                                  "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                                  "rw": [str(p) for p in plan.rw]},
                         "proxy_socket": "/tmp/way.sock"}, remote=True)
        if m.network.hosts:
            assert got.layout.forward is not None
            assert got.env.get("HTTPS_PROXY") == f"http://127.0.0.1:{broker.PROXY_PORT}"
        else:
            assert got.layout.forward is None
        assert got.gpu == m.compute.gpu
        got.unmake()
    finally:
        shutil.rmtree(ptmp, ignore_errors=True)
