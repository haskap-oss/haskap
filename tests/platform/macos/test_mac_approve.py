# tests/platform/macos/test_mac_approve.py
# Purpose: Checks that an approved change can be put on a branch in the Mac app, where git runs
#   under a Seatbelt policy that denies reads by default: the fetch from the frozen candidate
#   (Haskap's own bare repository, outside the person's) is given that repository to read
#   (harness.host.apply._apply_branch), and the real confined fetch succeeds only so; and that
#   an approval that could not be applied is said as such on the finish card, not as a
#   rejection (harness.ui.run_finish.finish_of).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.host import apply
from harness.ui import run_finish


def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# A person's repository and, in another folder, a bare frozen candidate holding one commit on
# refs/frozen/candidate. Returns: (repo, frozen, commit, tree).
def _repos(tmp_path: Path):
    repo = tmp_path / "person" / "arcade"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
         "-m", "base")
    frozen = tmp_path / "Haskap data" / "candidates" / "c1" / "repo.frozen"
    frozen.parent.mkdir(parents=True)
    _git(tmp_path, "clone", "-q", "--bare", str(repo), str(frozen))
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", str(frozen), str(work))
    (work / "breakout.html").write_text("<!doctype html>\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "game")
    commit, tree = _git(work, "rev-parse", "HEAD"), _git(work, "rev-parse", "HEAD^{tree}")
    _git(work, "push", "-q", str(frozen), "HEAD:refs/frozen/candidate")
    return repo, frozen, commit, tree


# The fetch that makes the branch names the frozen candidate as readable.
def test_the_branch_fetch_may_read_the_frozen_candidate(tmp_path, monkeypatch):
    from harness.host import checks, run_files
    from harness.runtime import git_ops, host_git

    calls = []
    cand = {"folder": str(tmp_path), "frozen": str(tmp_path / "repo.frozen"),
            "commit": "c" * 40, "tree": "t" * 40, "base": "b" * 40, "author": "Ada <ada@example.org>"}
    monkeypatch.setattr(run_files, "read_json", lambda p: cand)
    monkeypatch.setattr(apply, "not_appliable", lambda run, c: "")
    monkeypatch.setattr(git_ops, "copy_git_dir", lambda repo: Path(repo) / ".git")

    def confined(repo, *args, **kw):
        calls.append((args, kw))
        return SimpleNamespace(returncode=1 if args[0] == "fetch" else 0, stdout="", stderr="no")

    monkeypatch.setattr(host_git, "run_confined", confined)
    # (On Windows the fetch reads a bundle of the candidate made in its folder first,
    # apply._fetch_source: made here as git would, with nothing to bundle in this stand-in.)
    monkeypatch.setattr(host_git, "out", lambda *a, **k: "")
    run = SimpleNamespace(host_dir=str(tmp_path), repo=str(tmp_path / "repo"), run_id="r1")
    out = apply._apply_branch(run, "approve", by="you")
    assert not out["ok"] and checks.LATEST
    fetch = next(kw for args, kw in calls if args[0] == "fetch")
    source = str(tmp_path / "candidate.bundle") if sys.platform == "win32" else cand["frozen"]
    assert str(source) in [str(p) for p in fetch.get("readable") or ()]


# On the Mac, the confined fetch from a frozen candidate in another folder works when that
# folder is readable, and is refused by the read-deny policy when it is not.
@pytest.mark.skipif(sys.platform != "darwin", reason="the Mac app's Seatbelt policy")
def test_the_confined_fetch_needs_the_frozen_candidate_readable_on_the_mac(tmp_path):
    from harness.runtime import host_git

    repo, frozen, commit, _tree = _repos(tmp_path)
    ref = "refs/heads/haskap/test"
    args = ("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--end-of-options",
            str(frozen), f"refs/frozen/candidate:{ref}")
    denied = host_git.run_confined(repo, *args, writable=(repo / ".git",))
    assert denied.returncode != 0
    allowed = host_git.run_confined(repo, *args, writable=(repo / ".git",),
                                    readable=(str(frozen),))
    assert allowed.returncode == 0, allowed.stderr
    assert _git(repo, "rev-parse", ref) == commit


# An approval whose change could not be applied ends the run as a reject; the finish card says
# it was approved and why it was not applied, and a plain reject is still "rejected".
def test_an_approval_that_could_not_be_applied_is_not_called_a_rejection(tmp_path, monkeypatch):
    monkeypatch.setattr(run_finish, "settings", lambda: {"open_pr": False})
    monkeypatch.setattr(run_finish, "_intent", lambda state, rid: {})

    def finish(detail: str) -> dict:
        row = {"event": "host_step", "node": "approve", "node_type": "person",
               "outcome": "reject", "detail": detail}
        (tmp_path / "audit.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        return run_finish.finish_of(None, "r1", tmp_path, {"state": "ended", "title": "t"})

    got = finish("the person chose approve, but the change was not applied: git could not "
                 "make the branch: denied")
    assert got["stage"] == "not_applied"
    assert got["why"] == "git could not make the branch: denied"
    assert finish("the person chose reject")["stage"] == "rejected"


# On the Mac (no /proc), a running run's process is still recognised as the one driving it, so
# the run reads as running and offers Stop and Pause instead of reading as "starting" forever.
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS has no /proc")
def test_the_process_driving_a_run_is_recognised_on_the_mac(tmp_path):
    from harness.ui import host_runs

    rid = "host-20261129-000000-abcdef"
    wf = tmp_path / ".ui" / rid / "workflow.json"
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "host", "run",
                             str(wf)])
    try:
        assert host_runs._drives(proc.pid, rid)
        assert not host_runs._drives(proc.pid, "host-20261129-000000-other0")
    finally:
        proc.kill()
        proc.wait()
