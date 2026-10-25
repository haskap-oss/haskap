# tests/storage/test_sibling_copies.py
# Purpose: Checks that the extra working copies Haskap makes while another run holds a
#   repository's copy (<key>-2 and on, harness.runtime.repo_copy.place_for) are removed once
#   nothing needs them, when the next run takes its place, and that none is removed that a
#   live run holds, that a paused or approvable run can still use, or that holds work the
#   repository does not have; the repository's first copy always stays.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real git repositories and copies under tmp_path; run records are a few audit events and the
# working-state index a run writes (harness.runtime.workcopy_state.record_copy).

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from harness import cli
from harness.decide import retention
from harness.runtime import repo_copy, workcopy_state
from tests.storage.test_repo_copy import _branch, _repo
from tests.support import audit_fixture as af


# Writes run run_id under runs: its copy at copy_path, ending in status (no outcome: None).
def _run(runs: Path, run_id: str, copy, origin: Path, status: str | None) -> None:
    d = runs / run_id
    af.write(d, af.run_start(), *([af.outcome(status), af.run_end()] if status else []))
    workcopy_state.record_copy(d, path=copy.path, origin=origin, base_sha=copy.base_sha, empty_base=False)


# The first copy and four extra ones: one whose run failed (needed by nothing), one a paused run
# can resume from, one a run still holds, one holding a branch with work the repository lacks,
# and one awaiting approval. Only the failed run's copy goes, when the next run takes its place
# (cli._copy_place) and when asked directly; the first copy stays.
def test_extra_copies_nothing_needs_are_removed_and_needed_ones_stay(tmp_path):
    origin = tmp_path / "origin"
    _repo(origin, {"a.py": "x = 1\n"})
    root, runs = tmp_path / "copies", tmp_path / "runs"
    key = repo_copy.key_for(origin)
    first = repo_copy.prepare(origin=origin, copy_root=root, run_id="run-first")
    copies = {}
    for n, run_id in ((2, "run-failed"), (3, "run-paused"), (4, "run-live"), (5, "run-unmerged"), (6, "run-ready")):
        copies[n] = repo_copy.prepare(origin=origin, copy_root=root, run_id=run_id, place=root / f"{key}-{n}")
    _branch(copies[5], "harness/run-unmerged-r1/aaaaaaaaaa", unique=True)
    for n in (2, 3, 5, 6):
        repo_copy.release(copies[n].path)
    repo_copy.release(first.path)
    _run(runs, "run-failed", copies[2], origin, "run_failed")
    _run(runs, "run-paused", copies[3], origin, "paused_budget")
    _run(runs, "run-live", copies[4], origin, None)
    _run(runs, "run-unmerged", copies[5], origin, "run_failed")
    _run(runs, "run-ready", copies[6], origin, "awaiting_approval")

    plan = retention.sibling_plan(origin=origin, copy_root=root, runs_root=runs)
    assert [c.run_id for c in plan.candidates] == [f"{key}-2"], (plan.candidates, plan.protected)
    why = dict(plan.protected)
    assert "run-paused" in why[f"{key}-3"] and "run-ready" in why[f"{key}-6"], why
    assert "held by run run-live" in why[f"{key}-4"] and "origin does not have" in why[f"{key}-5"], why

    cfg = SimpleNamespace(repo_path=str(origin), resolved_copy_root=root, runs_root=runs)
    place = cli._copy_place(SimpleNamespace(func=cli.cmd_run), cfg, "run-new", [])
    assert place == first.path, place
    left = sorted(p.name for p in root.iterdir())
    assert left == [key] + [f"{key}-{n}" for n in (3, 4, 5, 6)], left
    subprocess.run(["git", "-C", str(copies[3].path), "status"], capture_output=True, check=True)
    repo_copy.release(copies[4].path)
