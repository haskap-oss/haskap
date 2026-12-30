# tests/entries/test_library_files_in_jail.py
# Purpose: Checks that files from the person's Library reach an agent in its jail read-only,
#   outside its working copy (harness.entries.run: an entry point's "library" input, bound
#   read-only whatever its runner binds, and named in its task with what each file is): a
#   stand-in agent run for real in its bubblewrap jail through the supervisor's broker reads a
#   spreadsheet it was given, at the path its task names, and cannot change it, add a file
#   beside it or change its mode; nothing appears in its working copy. Also: the agents that
#   read files (the host agents, the skill packs that run on them and the coding agents)
#   declare the input, a manifest that gets it wrong is refused, and an input of files from
#   the Library is never mistaken for documents to work on or an earlier step's folder.
# Used by: pytest (scripts/run_tests.py collects it). The jailed check is skipped where
#   bubblewrap cannot start a sandbox here.

from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from harness.entries import broker, install, manifest, registry, upstream
from harness.entries import run as entry_run
from harness.record import library_inputs
from harness.runtime import proxy
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.entries.test_run_entry import _bwrap_works, _Checker, _Model

SHEET = b"PK\x03\x04 the budget, three sheets"

# The stand-in agent: reads its task, finds the files from the Library it names, reads each,
# and tries to change it, add a file beside it and change its mode; says what happened.
AGENT = r'''
import json, os
task = open(os.environ["TASK"]).read()
paths = [ln[2:].rsplit(" (", 1)[0] for ln in task.splitlines() if ln.startswith("- /")]
out = {"task": task, "files": []}
for p in paths:
    row = {"path": p, "read": open(p, "rb").read().decode("latin-1")}
    for what, act in (("write", lambda: open(p, "ab").write(b"x")),
                      ("add", lambda: open(os.path.join(os.path.dirname(p), "new.txt"), "w").write("x")),
                      ("chmod", lambda: os.chmod(p, 0o666)),
                      ("remove", lambda: os.remove(p))):
        try:
            act()
            row[what] = "done"
        except OSError as exc:
            row[what] = type(exc).__name__ + ":" + str(exc.errno)
    out["files"].append(row)
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(json.dumps(out))
'''

# Its runner binds only its own places: the Library's folder is bound by harness.entries.run.
RUNNER = r'''
from pathlib import Path
from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        env = {**model_env.for_manifest(ctx), "TASK": str(ctx.inputs["task"]),
               "OUT": str(ctx.outputs_dir), "HOME": str(ctx.scratch)}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "agent.py")),
                          env=env, chdir=ctx.workspace,
                          ro=(ctx.entry.source_dir, Path(ctx.inputs["task"]).parent),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


def _manifest() -> dict:
    data = _m()
    data["entry_points"][0]["inputs"] = [
        {"name": "task", "kind": "task"},
        {"name": "library", "kind": "files", "required": False}]
    return data


@pytest.fixture
def jail(tmp_path, monkeypatch):
    if not _bwrap_works() or sys.platform == "win32":
        pytest.skip("bubblewrap cannot start a sandbox here")     # (its echo agent is for Linux)
    from harness.paths import harness_root

    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_manifest()), encoding="utf-8")
    (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "agent.py").write_text(AGENT, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Sum the budget.", encoding="utf-8")
    # The run's copy of a Library item, then the step's, as harness.host.graph stages them.
    sha = __import__("hashlib").sha256(SHEET).hexdigest()
    (run_dir / "ui-library" / sha).mkdir(parents=True)
    (run_dir / "ui-library" / sha / "budget.xlsx").write_bytes(SHEET)
    staged = library_inputs.stage([{"item": sha, "name": "budget.xlsx", "port": "library"}],
                                  run_dir / "ui-library", run_dir / "node" / "inputs-library")
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co).start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"co": co, "run": run_dir, "task": task, "ptmp": ptmp, "port": srv.server_address[1],
           "library": staged["library"], "state": proxy.ProxyState({}, generations={})}
    b.stop()
    srv.shutdown()
    shutil.rmtree(ptmp, ignore_errors=True)


def test_a_jailed_agent_reads_its_library_file_and_cannot_change_it(jail):
    w = jail
    outcome = entry_run.run_entry(
        "echo-agent", "run", proxy_state=w["state"], proxy_port=w["port"], provider="openai",
        workspace=w["run"] / "ws", outputs_dir=w["run"] / "out", scratch=w["run"] / "scratch",
        inputs={"task": w["task"], "library": w["library"]}, connection="api_key",
        model="gpt-x", checker=_Checker(), broker_path=str(w["ptmp"] / broker.SOCKET_NAME),
        tmp=w["ptmp"], base=w["co"])
    assert outcome.status == "completed", outcome
    got = json.loads((w["run"] / "out" / "report.md").read_text(encoding="utf-8"))
    where = str((w["library"] / "budget.xlsx").resolve())
    # Its task says where the file is, read-only and outside its working copy, and what it is.
    assert got["task"].startswith("Sum the budget.\n\nFiles from the person's Library, "
                                  "read-only (outside your working copy"), got["task"]
    assert f"- {where} (a spreadsheet)" in got["task"], got["task"]
    [f] = got["files"]
    assert f["path"] == where and f["read"] == SHEET.decode("latin-1")
    # Read-only in its jail: no change, no new file beside it, no new mode, no removal.
    for what in ("write", "add", "chmod", "remove"):
        assert f[what].startswith(("OSError:30", "PermissionError:13")), (what, f)
    assert (w["library"] / "budget.xlsx").read_bytes() == SHEET
    assert not (w["library"] / "new.txt").exists()
    # Outside its working copy: nothing of it there, so never in a change or pull request.
    assert list((w["run"] / "ws").iterdir()) == []
    assert Path(w["run"] / "ws") not in Path(where).parents


def test_an_input_from_the_library_that_is_a_link_or_missing_is_refused(tmp_path):
    point = manifest.EntryManifest.model_validate(_manifest()).entry_points[0]
    assert entry_run.library_folder(point, {"task": tmp_path}) is None
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    with pytest.raises(entry_run.EntryRefused, match="not a folder Haskap made"):
        entry_run.library_folder(point, {"library": tmp_path / "link"})
    with pytest.raises(entry_run.EntryRefused):
        entry_run.library_folder(point, {"library": tmp_path / "missing"})
    # One its entry point does not declare is not one.
    plain = manifest.EntryManifest.model_validate(_m()).entry_points[0]
    assert entry_run.library_folder(plain, {"library": real}) is None


# Entry points that open a page with no agent (Kimi CLI's tracing visualizer): they take none.
VIEWERS = {("kimi-cli", "vis")}
# Entry points that review the working copy's own version-control state, not the person's
# Library documents (Codex's review of uncommitted changes, a base, a commit or instructions):
# they take no Library input either.
REVIEWS_WORKING_COPY = {("codex", "review")}


def test_the_agents_that_read_files_take_library_files():
    entries = registry.entries()
    for eid, e in entries.items():
        m = e.manifest
        if m.kind not in ("host-agent", "skill-pack"):
            continue
        for p in m.entry_points:
            if (eid, p.id) in VIEWERS or (eid, p.id) in REVIEWS_WORKING_COPY:
                assert library_inputs.port_for(p, "") == "", (eid, p.id)
                continue
            if manifest.own_point(m, p):
                # A skill pack's own page or terminal, where the person works in the working copy
                # themselves: no agent reads documents there, so it takes none.
                assert library_inputs.port_for(p, "") == "", (eid, p.id)
                continue
            if p.service or getattr(p, "scheduled", False):
                # One the person writes to from elsewhere (a messaging channel), or one Haskap starts at
                # its time: nobody is there to give it a document.
                assert library_inputs.port_for(p, "") == "", (eid, p.id)
                continue
            port = library_inputs.port_for(p, "")
            assert port, (eid, p.id)
            assert library_inputs.port_for(p, "pdf") == port
    for eid, point in (("goose", "solve"), ("openhands", "solve"), ("mini-swe-agent", "solve"),
                       ("hermes-agent", "solve"), ("bernstein", "compete"),
                       ("ralph-orchestrator", "build"), ("gascity", "collaborate")):
        p = next(x for x in entries[eid].manifest.entry_points if x.id == point)
        assert library_inputs.port_for(p, "") == "library", eid
    # An entry point the Library has no part in (mutmut tests the working copy's own code)
    # takes none: said plainly on a plan.
    mutmut = entries["mutmut"].manifest.entry_points[0]
    assert library_inputs.port_for(mutmut, "") == ""
    # An entry's own input of documents is still the one a document goes to.
    pdf = entries["pdf-math-translate"].manifest.entry_points[0]
    assert library_inputs.port_for(pdf, "pdf") == "documents"


def test_a_library_input_is_never_documents_to_work_on():
    from harness.ui import host_runs

    claude = registry.get("claude-code").manifest.entry_points[0]
    assert host_runs._documents_input(claude) == ""
    bad = copy.deepcopy(_manifest())
    bad["entry_points"][0]["inputs"][1]["required"] = True
    with pytest.raises(ValueError, match="takes only files from the person's Library"):
        manifest.EntryManifest.model_validate(bad)
    bad["entry_points"][0]["inputs"][1] = {"name": "library", "kind": "data", "required": False}
    with pytest.raises(ValueError, match="takes only files from the person's Library"):
        manifest.EntryManifest.model_validate(bad)


# An entry point that works on files takes the person's Library files as that input when it is
# not given (library_as: its documents, sources, media, data); one that names anything but a
# files input of a point that takes the Library is refused. The scanners that take paths check
# the Library files beside the working copy.
def test_library_files_are_what_a_converter_works_on_and_what_a_scanner_checks(tmp_path):
    from types import SimpleNamespace

    from adapters._shared import scanner
    from adapters.ruff_adapter import runner as ruff

    entries = registry.entries()
    for eid, point, as_ in (("docling", "convert", "documents"), ("d2", "render", "sources"),
                            ("auto-editor", "cut-silence", "media"), ("duckdb", "query", "data"),
                            ("paper-qa", "answer", "documents"), ("ocrmypdf", "ocr", "pdf")):
        p = next(x for x in entries[eid].manifest.entry_points if x.id == point)
        assert p.library_as == as_, eid
    with pytest.raises(ValueError, match="library_as"):
        manifest.EntryPoint(id="x", argv=("x",), outputs=(),
                            inputs=(manifest.Port(name="task", kind="task"),),
                            library_as="task")
    lib = tmp_path / "library"
    lib.mkdir()
    ctx = SimpleNamespace(inputs={"library": lib}, workspace=tmp_path, outputs_dir=tmp_path,
                          install_dir=tmp_path, scratch=tmp_path, entry=entries["ruff"])
    assert scanner.targets(ctx) == [".", str(lib)]
    assert scanner.targets(SimpleNamespace(inputs={})) == ["."]
    from unittest import mock

    with mock.patch.object(scanner, "program", lambda c: "/x/ruff"):
        assert str(lib) in ruff.RUNNER.prepare(ctx).argv
    for eid in ("ruff", "typos", "opengrep", "osv-scanner", "lychee", "bandit", "shellcheck",
                "markdownlint-cli2", "vale", "guarddog"):
        # (Its fix and format entry points change the working copy: no Library files there;
        # nor Bandit's baseline, which compares the working copy's last commit with its parent;
        # nor opengrep's and Vale's test points, which run the rules' own tests kept in the
        # working copy, not Library documents.)
        exempt = {("bandit", "baseline"), ("opengrep", "test"), ("vale", "test")}
        for p in entries[eid].manifest.entry_points:
            if p.workspace != "rw" and (eid, p.id) not in exempt:
                assert library_inputs.port_for(p, "") == "library", (eid, p.id)
