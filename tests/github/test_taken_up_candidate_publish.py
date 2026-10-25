# tests/github/test_taken_up_candidate_publish.py
# Purpose: Checks that a run that judged a candidate built by an earlier run of its lineage
#   presents that candidate for approval (gate, post-run record, Review tab and `harness
#   diff`), with its branch, commit, diff and the run it was built in, and that a legacy
#   record presents none and is refused publishing. Publishing a taken-up candidate is
#   checked in tests/github/test_approval_matrix.py.
# Used by: pytest (scripts/run_tests.py collects it); tests/github/test_approval_matrix.py,
#   tests/ui/test_run_tabs.py and tests/ui/test_taken_up_candidate_ui.py import
#   lineage_world and its constants.
# The world is the github_world one (a bare repository standing in for GitHub, the REST
#   stand-in answering from its refs) with two runs: run-0 built the candidate on its branch
#   (its loop journal and build record say so); run-1 resumed it, built nothing, and judged
#   it, recording candidate_taken_up. In the legacy variant run-1 is recorded without
#   candidate_taken_up and with the gate named by the loop id: no candidate is put together
#   for it from its lineage, so it presents none and cannot be approved.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.decide import integrity
from harness.github import publish as pub
from harness.github.client import GitHubClient
from harness.github.clones import ensure_clone
from harness.record import events, taken_up_candidate
from harness.runtime.git_ops import commit_all, create_worktree
from harness.runtime.host_git import DIFF_FLAGS
from tests.support import audit_fixture as af
from tests.support.github_world import FULL, TOKEN, FakeGitHub, _ident, git
from tests.support.github_world import _publish as world_publish
from tests.support.probes import capture_diff

CID = "candidate-a-b7"
BRANCH = "harness/run-0-r7/abc1234567"


# Returns: a verified ScrubVerified record for role on candidate CID in round 7, naming
#   commit and tree.
def _scrub(commit: str, tree: str, role: str = "security_reviewer") -> events.ScrubVerified:
    return events.ScrubVerified(ticket_id="T-1", round=7, candidate_id=CID, role=role,
                                files_scrubbed=0, tokens_checked=4, verified=True,
                                paths_in_scope=0, paths_out_of_scope=0, commit=commit, tree=tree)


# Creates the stand-in GitHub repository, its managed clone, a working copy with run-0's
#   committed candidate branch, and the records of run-0 (which built it) and run-1 (which
#   judged it and awaits approval). With legacy, run-1 has no candidate_taken_up record and
#   its gate names the candidate id. extra holds more run-1 records, or callables that take
#   the commit and return one.
# Returns: a dict with the repositories, run-1's directory, the fake GitHub and its client,
#   the base, commit, tree and diff digest, and the publish locations.
def lineage_world(tmp_path: Path, *, legacy: bool = False,
                  extra: tuple = ()) -> dict:
    gh = tmp_path / "gh"
    bare = gh / f"{FULL}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    _ident(seed)
    (seed / "src").mkdir()
    (seed / "src" / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    git(seed, "add", "-A"); git(seed, "commit", "-qm", "seed"); git(seed, "push", "-q", "origin", "main")
    base_git = f"file://{gh}"
    clone = ensure_clone(FULL, "main", token=None, root=tmp_path / "clones", git_base=base_git)
    base_sha = git(clone, "rev-parse", "HEAD")
    copy = tmp_path / "copies" / "widgets"
    subprocess.run(["git", "clone", "-q", str(clone), str(copy)], check=True, capture_output=True)
    _ident(copy)
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees", branch=BRANCH, base_ref=base_sha)
    _ident(wt.path)
    (wt.path / "src" / "app.py").write_text("def total(xs):\n    return sum(xs)\n")
    built = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="candidate")
    commit = git(copy, "rev-parse", BRANCH)
    tree = git(copy, "rev-parse", f"{commit}^{{tree}}")
    # The change as approval reads it (git diff --no-ext-diff from the base).
    patch = subprocess.run(["git", "-C", str(copy), "diff", *DIFF_FLAGS, base_sha, commit, "--"],
                           capture_output=True, text=True, check=True).stdout
    import hashlib

    diff = hashlib.sha256(patch.encode()).hexdigest()
    assert diff == built.sha256

    runs = tmp_path / "runs"
    copy_ev = events.WorkingCopy(path=str(copy), origin=str(clone), base_sha=base_sha, reused=False)
    plan = events.Plan(tickets=[{"id": "T-1", "problem": "total() adds one",
                                 "definition_of_done": "total([1,2]) == 3"}], ticket_path="")
    # run-0: the loop built the candidate (its build record, and its journal's
    # finished build step naming the loop candidate, its commit and branch).
    af.write(runs / "run-0", af.run_start(objective="fix total"), copy_ev, plan,
             af.build(branch=BRANCH, round=7, candidate_id="candidate-a", diff_sha256=diff,
                      files=list(built.files), base_ref=base_sha),
             events.Gate(ticket_id="T-1", round=7, branch=BRANCH, passed=False,
                         failures=["required_check:browser_acceptance", "human_approval"],
                         findings=[]),
             af.outcome("blocked_external"), af.run_end())
    (runs / "run-0" / "loop").mkdir()
    (runs / "run-0" / "loop" / "journal.jsonl").write_text(json.dumps(
        {"event": "finished", "op_id": "b7", "at": "2026-10-14T22:33:30+00:00",
         "result": {"candidate_id": CID, "commit": commit, "branch": BRANCH}}) + "\n")
    # run-1: resumed it, built nothing, judged the candidate taken up from its row.
    name = CID if legacy else BRANCH
    taken = [] if legacy else [events.CandidateTakenUp(
        ticket_id="T-1", round=7, candidate_id=CID, branch=BRANCH, commit=commit, tree=tree,
        diff_sha256=diff, base_sha=base_sha, built_in="run-0", build_candidate_id="candidate-a",
        builder_id="builder-x", model="m", family="f",
        files=list(built.files), lines_changed=2, tests_passed=True)]
    af.write(runs / "run-1", af.run_start(objective="fix total", resumed_from="run-0"), copy_ev,
             plan, *taken,
             _scrub(commit, tree),
             *[x(commit) if callable(x) else x for x in extra],
             af.verdict(branch=name, round=7, candidate_id=CID, diff_sha256=diff,
                        presented_sha256=diff, reasoning="Correct.\nMore."),
             events.Gate(ticket_id="T-1", round=7, branch=name, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "tests", "passed": True, "detail": "suite passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(runs / "run-1")
    fake = FakeGitHub(bare)
    return {"gh": gh, "bare": bare, "git_base": base_git, "clone": clone, "copy": copy,
            "run_dir": runs / "run-1", "fake": fake, "base_sha": base_sha, "commit": commit,
            "tree": tree, "diff": diff, "tmp": tmp_path,
            "client": GitHubClient(TOKEN, api="https://api.test", transport=fake),
            "where": pub.Locations(copy_roots=(tmp_path / "copies",),
                                   agent_writable=(runs, tmp_path / "copies"))}


# Returns: publishing run-1 at the candidate's commit (or kw's tip) through the Git stages
#   (tests.support.github_world._publish) with the world's client and locations.
# Errors: Raises pub.PublishRefused through the stages.
def _publish(w, **kw):
    return world_publish({**w, "tip": w["commit"]}, **kw)


# Returns: the gated_candidate of the last postrun_result record in run_dir's audit log.
def _postrun(run_dir: Path) -> dict:
    rows = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    return [r for r in rows if r["event"] == "postrun_result"][-1]["gated_candidate"]


# Checks that run-1's gate and post-run record name run-0's branch, commit, tree and
#   non-empty diff, that integrity validation passes, and that the presented candidate and
#   its diff match, built in run-0.
def test_the_gated_candidate_is_the_branch_commit_and_diff_its_build_made(tmp_path):
    w = lineage_world(tmp_path)
    # The gate and the post-run record name the real branch and the non-empty diff.
    assert _postrun(w["run_dir"]) == {"identity": "2", "branch": BRANCH, "diff_sha256": w["diff"],
                                      "base_sha": w["base_sha"], "commit": w["commit"],
                                      "tree": w["tree"]}
    assert integrity.state(w["run_dir"])["state"] == "passed"
    c = pub.candidate_of(w["run_dir"], w["where"])
    assert (c.branch, c.commit, c.tree, c.diff_sha256, c.built_in) == (
        BRANCH, w["commit"], w["tree"], w["diff"], "run-0")
    d = pub.candidate_diff(c)
    assert d["matches_run"] is True and d["tip"] == w["commit"] and d["tree"] == w["tree"]
    assert [f["path"] for f in d["files"]] == ["src/app.py"]
    assert d["built_in"] == "run-0" and d["candidate_id"] == CID


# Checks that a legacy run-1 record yields no taken-up candidate, that publishing is
#   refused, and that no pull request or branch is created.
def test_a_record_an_earlier_build_made_presents_no_candidate_and_is_not_approved(tmp_path):
    w = lineage_world(tmp_path, legacy=True)
    raw = [json.loads(x) for x in (w["run_dir"] / "audit.jsonl").read_text().splitlines()]
    assert taken_up_candidate.of_gate(w["run_dir"], raw) is None
    assert taken_up_candidate.every(w["run_dir"], raw) == []
    with pytest.raises(pub.PublishRefused):
        _publish(w)
    assert w["fake"].pulls == []
    assert git(w["bare"], "rev-parse", "--verify", "--quiet", "refs/heads/haskap/run-1",
               check=False) == ""


# Checks that the Review tab's view shows the candidate with its branch, the run it was
#   built in and its commit, and that the candidate can also be read by branch.
def test_the_review_tab_reads_the_candidate_with_its_branch_and_where_it_was_built(tmp_path):
    from harness.ui import reader

    w = lineage_world(tmp_path)
    view = reader.build_view(w["run_dir"], source="live")
    [rnd] = view.rounds
    [c] = rnd.candidates
    assert (c.candidate_id, c.branch, c.built_in, c.commit) == (CID, BRANCH, "run-0", w["commit"])
    assert rnd.gate_branch == BRANCH and len(c.reviewers) == 1
    # Read by branch too (the change of a candidate that is not the subject).
    rc = pub.any_candidate(w["run_dir"], BRANCH, w["where"])
    assert rc.commit == w["commit"] and pub.candidate_diff(rc)["matches_run"] is True


# Checks that harness diff run-1 succeeds and reports the candidate's commit, base, branch,
#   the run it was built in, and passed integrity validation.
def test_harness_diff_reads_it_and_says_where_it_was_built(tmp_path, monkeypatch, capsys):
    from harness import cli

    w = lineage_world(tmp_path)
    config = type("C", (), {"runs_root": w["run_dir"].parent,
                            "resolved_archive_root": tmp_path / "archive"})()
    monkeypatch.setattr(cli, "_config_for", lambda _a: config)
    monkeypatch.setattr(pub.Locations, "of", classmethod(lambda cls, *_a, **_k: w["where"]))
    assert cli.main(["--tickets-root", str(tmp_path / "tickets"), "diff", "run-1"]) == 0
    err = capsys.readouterr().err
    assert f"candidate {w['commit']} on base {w['base_sha']}, branch {BRANCH}, built in run-0\n" in err
    assert "integrity validation: passed" in err
