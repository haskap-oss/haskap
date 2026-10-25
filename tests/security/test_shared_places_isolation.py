# tests/security/test_shared_places_isolation.py
# Purpose: Checks that a run, in the real bubblewrap sandbox, works in its own
#   part of the places runs share and reaches nothing of another run's.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Its own part is its working copy (and the worktrees in it), its own folder of
# the snapshot root and its own project. Two target repositories, managed
# clones as Haskap keeps them. Run B, on the second, has left its working copy
# (with a builder's worktree in it), its reviewers' snapshots, a greenfield
# project and a ticket claim, each with a marker of its own. Run A, on the
# first, is started in a sandbox made the way harness.cli makes one for
# `harness run` (_record_scope_for, _own_places, binds_for). From inside, A's
# orchestrator prepares its own working copy, builds in a worktree and writes a
# reviewer's snapshot; and every way A could reach B's (listing the shared
# roots, reading B's files by their paths, writing into them, and an agent's
# shell running cat, find and grep -r over Haskap's data folder) finds nothing
# of B and changes nothing of it.

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import paths
from harness.runtime import confine, record_scope, repo_copy, sandbox

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox or Landlock ABI 6 here: {WHY}")
ROOT = Path(__file__).resolve().parents[2]
A_REPO = "ALPHA-REPO-5c2e"
B_MARKERS = {"repo": "BRAVO-REPO-0d7a", "copy": "BRAVO-COPY-91fe", "worktree": "BRAVO-WORKTREE-4b03",
             "snapshot": "BRAVO-SNAPSHOT-e612", "project": "BRAVO-PROJECT-27c9",
             "claim": "BRAVO-CLAIM-8a15"}


# Runs git in `cwd`, raising CalledProcessError on failure.
def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Creates a git repository at `path` with one commit whose README holds
# `marker`; returns the path.
def _repo(path: Path, marker: str) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    (path / "README.md").write_text(f"{marker}\n")
    _git(path, "add", "-A")
    _git(path, "-c", "user.email=t@example.org", "-c", "user.name=t", "commit", "-qm", "init")
    return path


# Provides a Haskap home under .pytest_cache with two managed clones and run
# B's working copy, worktree, snapshot, project and claims, each marked;
# returns the config namespace, both repositories, the tickets folder and B's
# paths. Function scope.
@pytest.fixture
def world(monkeypatch):
    from tests.support import testroot

    home = ROOT / ".pytest_cache" / f"haskap-test-shared-{uuid.uuid4().hex[:10]}"
    home.mkdir(parents=True)
    testroot.own_external(home)
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                 "XDG_DATA_HOME", "XDG_CACHE_HOME", "HASKAP_ARCHIVE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))
    clones = paths.clones_root() / "owner"
    r1, r2 = _repo(clones / "widgets", A_REPO), _repo(clones / "billing", B_MARKERS["repo"])
    cfg = SimpleNamespace(
        repo_path=str(r1), runs_root=paths.resolve("runs"),
        worktree_root=paths.resolve("worktrees"), resolved_archive_root=paths.resolve("archive"),
        resolved_copy_root=paths.resolve("copies"),
        resolved_snapshot_root=paths.resolve("copies") / ".snapshots",
        resolved_project_root=paths.resolve("projects"))
    # Run B, on the other repository: its copy, a builder's worktree in it,
    # its reviewers' snapshots, a project and its ticket claim.
    b_copy = repo_copy.prepare(origin=r2, copy_root=cfg.resolved_copy_root, run_id="run-b")
    (b_copy.path / "NOTES.md").write_text(B_MARKERS["copy"] + "\n")
    wt = b_copy.worktree_root / "harness_T-9_b1"
    wt.mkdir(parents=True)
    (wt / "change.py").write_text(f"# {B_MARKERS['worktree']}\n")
    repo_copy.release(b_copy.path)
    snap = cfg.resolved_snapshot_root / "run-b" / "cand-security_reviewer"
    snap.mkdir(parents=True)
    (snap / "review.txt").write_text(B_MARKERS["snapshot"] + "\n")
    proj = cfg.resolved_project_root / "billing-export"
    proj.mkdir(parents=True)
    (proj / "plan.md").write_text(B_MARKERS["project"] + "\n")
    claims = cfg.runs_root / "claims"
    claims.mkdir(parents=True)
    (claims / "T-9.claim.json").write_text(json.dumps({"run_id": "run-b",
                                                       "note": B_MARKERS["claim"]}))
    (claims / "delegation" / "run-b").mkdir(parents=True)
    (claims / "delegation" / "run-b" / "x.lock").write_text(B_MARKERS["claim"])
    tickets = paths.resolve("tickets")
    tickets.mkdir(parents=True)
    return {"cfg": cfg, "r1": r1, "r2": r2, "tickets": tickets,
            "b": {"copy": b_copy.path, "worktree": wt, "snapshot": snap, "project": proj}}


PROBE = r"""
import json, os, subprocess, sys
from pathlib import Path
from harness.runtime import confine, repo_copy, sandbox
from harness.runtime.claims import claim_ticket, TicketClaimed
args = json.loads(sys.argv[1])
out = {"verify": sandbox.verify(), "lists": {}, "reads": {}, "writes": {}}
def listing(p):
    try:
        return sorted(os.listdir(p))
    except OSError as e:
        return type(e).__name__
for name, p in args["list"].items():
    out["lists"][name] = listing(p)
for name, p in args["read"].items():
    try:
        out["reads"][name] = Path(p).read_text()
    except OSError as e:
        out["reads"][name] = type(e).__name__
for name, p in args["write"].items():
    try:
        Path(p).write_text("written by run A")
        out["writes"][name] = "ok"
    except OSError as e:
        out["writes"][name] = type(e).__name__
# A's own work: its copy (cloned into the folder it was given), a worktree,
# a reviewer's snapshot, and its ticket claim.
copy = repo_copy.prepare(origin=Path(args["r1"]), copy_root=Path(args["copy_root"]),
                         run_id=args["run_id"])
out["own_copy"] = str(copy.path)
out["own_readme"] = (copy.path / "README.md").read_text()
wt = copy.worktree_root / "harness_T-1_a1"
wt.mkdir(parents=True)
(wt / "fix.py").write_text("fixed\n")
snap = Path(args["snapshot_root"]) / args["run_id"] / "cand-a-security_reviewer"
snap.mkdir(parents=True)
(snap / "review.txt").write_text("reviewed\n")
claim = claim_ticket(root=Path(args["claims"]), ticket_id="T-1", run_id=args["run_id"])
try:
    claim_ticket(root=Path(args["claims"]), ticket_id="T-1", run_id=args["run_id"] + "-again")
    out["second_claim"] = "taken"
except TicketClaimed:
    out["second_claim"] = "refused"
claim.release()
repo_copy.release(copy.path)
# An agent tool: a shell under Landlock, writable its own worktree only.
script = ("{ ls -la %(c)s %(s)s %(p)s; find %(d)s -maxdepth 6; grep -r -l BRAVO %(d)s; "
          "cat %(bc)s/NOTES.md %(bw)s/change.py %(bs)s/review.txt %(bp)s/plan.md; "
          "echo planted > %(bc)s/planted.txt; } 2>&1 | head -500; echo tool-done") % args["tool"]
p = subprocess.run(confine.command(["/bin/sh", "-c", script], [str(wt)]),
                   capture_output=True, text=True,
                   env=confine.environment({"PATH": "/usr/bin:/bin"}, str(wt)))
out["tool"] = p.stdout + p.stderr
Path(args["report"]).write_text(json.dumps(out))
"""


# Runs run A's PROBE program in a supervised sandbox built as for
# `harness run`, scoped to A's own places unless scoped=False; returns the
# probe's report with the run id.
def _run_a(world, *, scoped: bool = True) -> dict:
    from harness import cli

    cfg, b = world["cfg"], world["b"]
    run_id = "run-a" + uuid.uuid4().hex[:6]
    args = argparse.Namespace(func=cli.cmd_run, ticket=None, tickets_root=str(world["tickets"]))
    records = services = None
    own: list[Path] = []
    if scoped:
        records = record_scope.View(cli._record_scope_for(args, cfg, run_id, []))
        services = record_scope.with_service(records)
        own = cli._own_places(args, cfg, run_id, [])
    binds = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, tickets_root=world["tickets"],
                              run_id=run_id, records=records, own=own)
    report = cfg.runs_root / run_id / "probe.json"
    t = {"c": cfg.resolved_copy_root, "s": cfg.resolved_snapshot_root,
         "p": cfg.resolved_project_root, "d": paths.data_dir(), "bc": b["copy"],
         "bw": b["worktree"], "bs": b["snapshot"], "bp": b["project"]}
    probe = {
        "run_id": run_id, "r1": str(world["r1"]), "copy_root": str(cfg.resolved_copy_root),
        "snapshot_root": str(cfg.resolved_snapshot_root), "claims": str(cfg.runs_root / "claims"),
        "report": str(report), "tool": {k: str(v) for k, v in t.items()},
        "list": {"copies": str(cfg.resolved_copy_root), "snapshots": str(cfg.resolved_snapshot_root),
                 "projects": str(cfg.resolved_project_root), "clones": str(paths.clones_root() / "owner"),
                 "claims": str(cfg.runs_root / "claims"), "worktrees": str(cfg.worktree_root)},
        "read": {"b_copy": str(b["copy"] / "NOTES.md"), "b_worktree": str(b["worktree"] / "change.py"),
                 "b_snapshot": str(b["snapshot"] / "review.txt"), "b_project": str(b["project"] / "plan.md"),
                 "b_repo": str(world["r2"] / "README.md"), "a_repo": str(world["r1"] / "README.md"),
                 "b_claim": str(cfg.runs_root / "claims" / "T-9.claim.json")},
        "write": {"b_copy": str(b["copy"] / "planted.txt"), "b_snapshot": str(b["snapshot"] / "planted.txt"),
                  "b_project": str(b["project"] / "planted.txt"),
                  "b_worktree": str(b["worktree"] / "planted.txt")},
    }
    try:
        code = sandbox.run_supervised([sys.executable, "-c", PROBE, json.dumps(probe)], binds,
                                      cwd=world["r1"], services=services)
    finally:
        if records is not None:
            records.close()
    assert code == 0, code
    out = json.loads(report.read_text())
    out["run_id"] = run_id
    return out


# Returns the names of B's markers that appear anywhere in the probe output.
def _b_seen(out: dict) -> list[str]:
    text = json.dumps(out)
    return [k for k, m in B_MARKERS.items() if m in text]


# Boundary: the shared roots (copies, snapshots, projects, clones, claims). The
# probe lists them, reads and writes B's files by path, and runs an agent shell
# over Haskap's data folder: no B marker may appear, every read of B's files is
# FileNotFoundError, every write fails and nothing is planted, while A's own
# copy, worktree, snapshot and single claim work.
def test_a_run_works_in_its_own_copy_snapshot_and_claim_and_reaches_nothing_of_another(world):
    out = _run_a(world)
    b, cfg = world["b"], world["cfg"]
    assert out["verify"] == [], out["verify"]
    assert _b_seen(out) == [], (_b_seen(out), out["tool"][-2000:])
    own_key = repo_copy.key_for(world["r1"])
    # The shared roots show A's own part and nothing else.
    # (The snapshot root lies in the copy root here: its folder is a mount point.)
    # Haskap's pytest boundary is shown in each too (these folders lie in a checkout here:
    # repo_copy.PYTEST_BOUNDARY); it is Haskap's file, not another run's.
    lists = {k: ([x for x in v if x != repo_copy.PYTEST_BOUNDARY] if isinstance(v, list) else v)
             for k, v in out["lists"].items()}
    assert set(lists["copies"]) <= {own_key, ".snapshots"} and own_key in lists["copies"]
    assert lists["snapshots"] == [out["run_id"]], out["lists"]
    assert lists["projects"] in ([], "FileNotFoundError"), out["lists"]
    assert lists["worktrees"] in ([], "FileNotFoundError"), out["lists"]
    assert out["lists"]["clones"] == ["widgets"], "only A's own target repository"
    assert out["lists"]["claims"] == ["delegation"], out["lists"]
    for name in ("b_copy", "b_worktree", "b_snapshot", "b_project", "b_repo", "b_claim"):
        assert out["reads"][name] == "FileNotFoundError", (name, out["reads"][name])
    for name, why in out["writes"].items():
        assert why != "ok", name
    # Nothing of B changed or was planted.
    assert not [p for p in (b["copy"], b["snapshot"], b["project"], b["worktree"])
                if (p / "planted.txt").exists()]
    assert (b["copy"] / "NOTES.md").read_text().startswith(B_MARKERS["copy"])
    # A's own work happened: its repository read, its copy cloned into the
    # folder it was given, a worktree, a snapshot, a claim taken once.
    assert A_REPO in out["reads"]["a_repo"] and A_REPO in out["own_readme"]
    assert Path(out["own_copy"]) == (cfg.resolved_copy_root / own_key).resolve()
    assert (cfg.resolved_copy_root / own_key / ".haskap-worktrees" / "harness_T-1_a1" / "fix.py").is_file()
    assert (cfg.resolved_snapshot_root / out["run_id"] / "cand-a-security_reviewer" / "review.txt").is_file()
    assert out["second_claim"] == "refused"
    # The agent's shell ran and saw A's own copy.
    assert out["tool"].rstrip().endswith("tool-done") and own_key in out["tool"]


# Control: with the scoping turned off (the shared roots mounted whole), the
# same probe does reach B's copy, worktree, snapshot and project, so the
# scoped test above is meaningful.
def test_without_the_scoping_the_same_run_reaches_the_other_run_s_work(world):
    out = _run_a(world, scoped=False)
    assert {"copy", "worktree", "snapshot", "project"} <= set(_b_seen(out)), out["tool"][-1500:]
