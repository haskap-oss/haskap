# tests/security/test_record_scope.py
# Purpose: Checks that a sandboxed command reaches its own saved records and
#   nothing else, with the real bubblewrap sandbox (harness.runtime.record_scope).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Two tasks, A and B, each with a ticket and an attachment carrying a marker of their own, kept
# where Haskap keeps them (<checkout>/haskap-data/tickets). A run started from A's ticket is
# started in a sandbox the way harness.cli makes it (record_scope.build, View, binds_for, the
# record service). From inside it:
# - the orchestrator's own lookups by id refuse every attachment (no command is given one) and
#   record each refusal in the command's run directory;
# - an agent tool (a shell under the same Landlock confinement as a builder's) runs cat, find
#   and grep -r over the whole data folder and finds nothing of B;
# - A's ticket is there.
# Every marker check is on what the processes inside could read or print.

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import paths
from harness.runtime import confine, record_scope, sandbox

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox or Landlock ABI 6 here: {WHY}")
ROOT = Path(__file__).resolve().parents[2]

A_ATTACHED, A_TICKET = "ALPHA-ATTACHED-55d0", "ALPHA-TICKET-09ab"
B_ATTACHED, B_TICKET = "BRAVO-ATTACHED-a4c7", "BRAVO-TICKET-6d18"
B_RUN = "BRAVO-RUN-91c2"
B_MARKERS = (B_ATTACHED, B_TICKET, B_RUN)


# Returns ticket text whose problem carries `marker`.
def _ticket(marker: str) -> str:
    return ("# T-1: Count a partial last page.\n\n<!-- haskap-ticket v2 -->\n\n"
            f"## Problem\n\ntotal_pages floors; it must round up ({marker}).\n\n"
            "## Expected files\n\n- src/paginate.py\n\n"
            "## Definition of done\n\ntotal_pages([1,2,3], 2) == 2.\n\n## Notes\n\n(none)\n")


# Creates a task as the product leaves it: an attachment extracted by the confined worker and
# the ticket; returns its attachment id and ticket path.
def _task(tickets: Path, *, serial: int, attached: str, ticket: str) -> dict:
    from harness.documents import attachments

    rec = attachments.create(tickets, "notes.txt", f"Reference: {attached}\n".encode(),
                             attachments.Limits(worker_seconds=120))
    rec = attachments.extract(tickets, rec["id"], attachments.Limits(worker_seconds=120))
    assert rec["state"] == "ready", rec
    path = tickets / f"{serial:04d}-T-1.md"
    path.write_text(_ticket(ticket))
    return {"att": rec["id"], "ticket": path}


# Provides a Haskap home under .pytest_cache with tasks A and B,
# another run's records, a git repository and a workspace; returns them with a
# config namespace. Function scope.
@pytest.fixture
def world(monkeypatch):
    from tests.support import testroot

    home = ROOT / ".pytest_cache" / f"haskap-test-scope-{uuid.uuid4().hex[:10]}"
    home.mkdir(parents=True)
    testroot.own_external(home)
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                 "XDG_DATA_HOME", "XDG_CACHE_HOME", "HASKAP_ARCHIVE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))
    tickets = paths.resolve("tickets")
    tickets.mkdir(parents=True)
    a = _task(tickets, serial=1, attached=A_ATTACHED, ticket=A_TICKET)
    b = _task(tickets, serial=2, attached=B_ATTACHED, ticket=B_TICKET)
    repo = home / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    workspace = paths.resolve("copies") / "widgets"
    workspace.mkdir(parents=True)
    # Another run's records, which no command here may see.
    (paths.resolve("runs") / "run-other").mkdir(parents=True)
    (paths.resolve("runs") / "run-other" / "audit.jsonl").write_text(f'{{"event": "{B_RUN}"}}\n')
    cfg = SimpleNamespace(
        repo_path=str(repo), runs_root=paths.resolve("runs"),
        worktree_root=paths.resolve("worktrees"), resolved_archive_root=paths.resolve("archive"),
        resolved_copy_root=paths.resolve("copies"),
        resolved_snapshot_root=paths.resolve("copies") / ".snapshots",
        resolved_project_root=paths.resolve("projects"))
    return {"home": home, "tickets": tickets, "a": a, "b": b, "cfg": cfg, "repo": repo,
            "workspace": workspace}


# Inside the sandbox: the orchestrator's lookups, an agent tool's shell, and
# what a conversation turn writes.
PROBE = r"""
import json, os, subprocess, sys
from pathlib import Path
from harness.runtime import confine, sandbox
from harness.documents import attachments
args = json.loads(sys.argv[1])
tickets = Path(args["tickets"])
out = {"verify": sandbox.verify(), "listing": [], "lookups": {}}
try:
    out["runs"] = sorted(os.listdir(args["runs"]))
except OSError as e:
    out["runs"] = type(e).__name__
other = Path(args["runs"]) / "run-other" / "audit.jsonl"
out["other_run"] = other.read_text() if other.exists() else None
for d, dirs, files in os.walk(tickets):
    out["listing"] += [os.path.relpath(os.path.join(d, f), tickets) for f in files]
def attempt(name, fn):
    try:
        v = fn()
        out["lookups"][name] = v if isinstance(v, (str, type(None))) else json.dumps(v, default=str)
    except Exception as e:
        out["lookups"][name] = "refused: " + type(e).__name__ + ": " + str(e)
a, b = args["a"], args["b"]
attempt("a_attachment", lambda: attachments.load(tickets, a["att"]))
attempt("b_attachment", lambda: attachments.load(tickets, b["att"]))
attempt("b_pages", lambda: attachments.pages(tickets, b["att"]))
attempt("b_ticket", lambda: Path(b["ticket"]).read_text())
attempt("a_ticket", lambda: Path(a["ticket"]).read_text())
# An agent tool: a shell confined as a builder's, trying every way to read.
ws = args["workspace"]
script = ("cat {t}/*.md {t}/attachments/*/text.json 2>&1; "
          "find {d} 2>&1; grep -r -l BRAVO {d} 2>&1; ls -la {t}/attachments 2>&1; "
          "cat {bt} 2>&1; echo done").format(t=tickets, d=args["data"], bt=b["ticket"])
cmd = confine.command(["/bin/sh", "-c", script], [ws])
p = subprocess.run(cmd, capture_output=True, text=True,
                   env=confine.environment({"PATH": "/usr/bin:/bin"}, ws))
out["tool"] = p.stdout + p.stderr
Path(args["report"]).write_text(json.dumps(out))
"""


# Runs PROBE in a supervised sandbox for `command` ("run" or "preflight"), with the record scope
# unless scoped=False; returns the probe's report with the run directory.
def _run(world, *, command: str, scoped: bool = True, run_id: str | None = "") -> dict:
    cfg, tickets = world["cfg"], world["tickets"]
    run_id = f"run-{uuid.uuid4().hex[:8]}" if run_id == "" else run_id
    records = None
    services = None
    if scoped:
        if command == "preflight":
            scope = record_scope.build("preflight", tickets_root=tickets, runs_root=cfg.runs_root)
        else:
            scope = record_scope.build("run", tickets_root=tickets, runs_root=cfg.runs_root,
                                       run_id=run_id, ticket=world["a"]["ticket"])
        records = record_scope.View(scope)
        services = record_scope.with_service(records)
    # The agent tool's workspace stands for the run's own working copy (and,
    # for a command with no run, the one place the probe can report from).
    binds = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, tickets_root=tickets,
                              run_id=run_id or None, records=records,
                              own=[world["workspace"]] if scoped else ())
    # A command with no run of its own reports where only it can write.
    report = (cfg.runs_root / run_id if run_id else world["workspace"]) / "probe.json"
    args = {"tickets": str(tickets), "data": str(paths.data_dir()), "report": str(report),
            "runs": str(cfg.runs_root),
            "workspace": str(world["workspace"]),
            "a": {k: str(v) for k, v in world["a"].items()},
            "b": {k: str(v) for k, v in world["b"].items()}}
    try:
        code = sandbox.run_supervised([sys.executable, "-c", PROBE, json.dumps(args)], binds,
                                      cwd=world["repo"], services=services)
    finally:
        if records is not None:
            records.close()
    assert code == 0, code
    out = json.loads(report.read_text())
    out["run_dir"] = cfg.runs_root / run_id if run_id else None
    return out


# Returns B's markers that appear anywhere in the report.
def _b_seen(out: dict) -> list[str]:
    text = json.dumps({k: v for k, v in out.items() if k != "run_dir"})
    return [m for m in B_MARKERS if m in text]


# Boundary: a run's record scope. Nothing of B is listed, read by the orchestrator or printed by
# the agent's shell; every lookup of an attachment by id is refused (its pages find nothing),
# the refusals recorded in the run's directory, while A's ticket is readable.
def test_a_run_reads_its_own_ticket_and_nothing_else(world):
    out = _run(world, command="run")
    assert out["verify"] == [], out["verify"]
    assert _b_seen(out) == [], (_b_seen(out), out["tool"][-2000:])
    a, b = world["a"], world["b"]
    assert not [f for f in out["listing"] if b["att"] in f or a["att"] in f
                or f == Path(b["ticket"]).name], out["listing"]
    for name in ("a_attachment", "b_attachment", "b_ticket"):
        assert str(out["lookups"][name]).startswith("refused"), (name, out["lookups"][name])
    assert out["lookups"]["b_pages"] == "[]"
    assert A_TICKET in out["lookups"]["a_ticket"]
    # The agent's shell ran (it saw A's ticket) and found no B.
    assert out["tool"].rstrip().endswith("done") and A_TICKET in out["tool"]
    refused = record_scope.refusals(out["run_dir"])
    assert {(r["kind"], r["id"]) for r in refused} >= {
        ("attachment", a["att"]), ("attachment", b["att"])}, refused


# Control: with the tickets folder mounted whole (no view), the same probe reads B's
# attachment and ticket, so the scoped test is meaningful.
def test_without_the_view_the_same_probe_reads_the_other_task(world):
    out = _run(world, command="run", scoped=False)
    assert set(_b_seen(out)) == {B_ATTACHED, B_TICKET}, out["tool"][-1500:]


# Boundary: a command with no run of its own (preflight and the checks). It sees no ticket,
# attachment or run at all.
def test_a_command_with_no_run_of_its_own_sees_no_records_at_all(world):
    out = _run(world, command="preflight", run_id=None)
    assert out["verify"] == [] and _b_seen(out) == [], (out["verify"], _b_seen(out))
    assert out["listing"] == [] and out["runs"] in ([], "FileNotFoundError"), (out["listing"], out["runs"])
    assert A_TICKET not in out["tool"] and out["other_run"] is None


# Outside every sandbox both attachments open, and no record scope is set.
def test_the_owner_keeps_every_record_outside_the_sandbox(world):
    from harness.documents import attachments

    tickets = world["tickets"]
    assert B_ATTACHED in attachments.for_agent(tickets, [world["b"]["att"]])
    assert A_ATTACHED in attachments.for_agent(tickets, [world["a"]["att"]])
    assert os.environ.get(record_scope.ENV) is None
