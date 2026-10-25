# tests/review_gate/test_review_tree_binding.py
# Purpose: Checks that every review of a verdict examines exactly the reviewed build's
#   commit: the judged build rather than a later one of the same id, a taken-up
#   candidate's commit rather than HEAD, refusal (tree_mismatch, a Haskap defect) when
#   no commit is recorded or the snapshot is not the commit's tree, and no take-up of
#   an origin review made on another tree.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _repo, _build,
#   _review, _rows and _ticket are imported by
#   tests/review_gate/test_candidate_identity.py, and _repo, _build and _review by
#   test_review_takeup_after_turn.py and test_unsettled_takeup.py.
#
# Runs on the real make_stages; only the model call is a stand-in, and it reads the
# snapshot it was given.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import harness.agents.sdk_stages as stages_mod
from harness.agents.schemas import VerdictOut
from harness.models import Approach, BuildResult, Diff, SuiteResults, Ticket
from harness.record.audit import AuditLog
from harness.record.observability import TraceLog, Tracer
from harness.review import snapshot as snapshot_mod
from harness.review import tree_binding
from tests.support import loop_world as lw


# Creates a working copy with a base commit and two later commits of one candidate
# id, c1 (the judged build) and c2 (a later build), and leaves HEAD detached at the
# base. Returns: (repo, base, c1, c2).
def _repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    repo = lw.make_repo(tmp_path / "w", {"README.md": "base readme\n",
                                         "app.py": "def tags():\n    return []\n",
                                         "tests/test_api.py": "def test_api():\n    assert True\n"})
    base = lw.git(repo, "rev-parse", "HEAD")
    (repo / "README.md").write_text("# Tags\nThe judged build's README.\n")
    (repo / "app.py").write_text("def tags():\n    return ['work']\n")
    (repo / "tests" / "test_tags.py").write_text("def test_tags():\n    assert True\n")
    lw.git(repo, "add", "-A")
    lw.git(repo, "commit", "-q", "-m", "c1")
    c1 = lw.git(repo, "rev-parse", "HEAD")
    (repo / "README.md").write_text("# Tags\nA later build's README.\n")
    lw.git(repo, "commit", "-q", "-am", "c2")
    c2 = lw.git(repo, "rev-parse", "HEAD")
    lw.git(repo, "checkout", "-q", "--detach", base)
    return repo, base, c1, c2


# Returns the tags ticket the reviews are made for.
def _ticket() -> Ticket:
    return Ticket(id="T-1", problem="Add tags to the app.", expected_files=("app.py",),
                  definition_of_done="Tags are stored and filtered; a test covers them.")


# Returns a BuildResult for candidate `cid` at `commit` with the diff from `base`.
def _build(repo: Path, cid: str, commit: str, base: str) -> BuildResult:
    patch = lw.git(repo, "diff", base, commit) + "\n"
    files = tuple(lw.git(repo, "diff", "--name-only", base, commit).split())
    return BuildResult(builder_id="builder-a", approach_id="A1", branch=cid,
                       model="anthropic/claude-sonnet-5-5", family="anthropic",
                       diff=Diff(patch=patch, files=files, lines_changed=4),
                       test_results=SuiteResults(passed=True, command="pytest -q", summary="ok"),
                       worktree_path=str(repo), candidate_id=cid, commit_sha=commit)


# Builds real stages for run-r with the reviewer model call replaced by a stand-in
# that reads the snapshot. Inputs: seen collects what each reviewer read;
# candidate_sha and resumed_from are passed to make_stages.
# Returns: (config, stages, audit). Side effects: monkeypatches sdk_stages.
def _stages(config, tmp_path, monkeypatch, repo, seen, *, candidate_sha=None, resumed_from=""):
    # Stand-in reviewer call: records the snapshot's README, test files and
    # replay origin, adds one tool call, and answers pass.
    async def reviewer(*, stage, role, message, workspace=None, tool_sink=None,
                       response_schema=None, **kw):
        assert stage == "review", stage
        ws = Path(workspace)
        seen.append({"role": role.value, "readme": (ws / "README.md").read_text(),
                     "tests": sorted(p.name for p in (ws / "tests").glob("*.py")),
                     "replay_from": kw.get("replay_from", "unset")})
        if tool_sink is not None:
            tool_sink.append({"tool_name": "terminal", "outcome": "ok", "attributes": {},
                              "tool_input": json.dumps({"command": "cat README.md app.py"}),
                              "tool_output": "ok"})
        return VerdictOut(verdict="pass", checked=["README.md", "app.py"],
                          reasoning="Read README.md and app.py in the snapshot: the tags function "
                                    "returns the stored tags and the README documents them."), None

    monkeypatch.setattr(stages_mod, "run_traced_role", reviewer)
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs",
                                    "worktree_root": tmp_path / "wt",
                                    "snapshot_root": Path(f"rfix-{tmp_path.name}")})
    (tmp_path / "runs").mkdir(exist_ok=True)
    audit = AuditLog(tmp_path / "runs", "run-r")
    stages = stages_mod.make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="run-r", audit=audit,
        approaches=[Approach(id="A1", summary="s", tradeoffs="t")], ticket_id="T-1",
        tracer=Tracer(TraceLog(tmp_path / "traces", "run-r")), candidate_sha=candidate_sha,
        resumed_from=resumed_from)
    return cfg, stages, audit


# Runs pipeline._review_all on one build in round 7.
# Returns: that build's review result (or the exception it ended with).
def _review(cfg, stages, audit, build):
    from harness import pipeline

    return asyncio.run(pipeline._review_all([build], _ticket(), cfg, stages, 7, audit, {}))[0]


# Returns the audit log's rows, or [] when it does not exist yet.
def _rows(audit) -> list[dict]:
    path = audit.dir / "audit.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# Checks that both reviewers read c1's README even though the run recorded c2 for the
# candidate id, and that the scrub check names c1 and its tree.
def test_a_final_verdict_reviews_the_judged_build_not_the_latest_of_its_id(
        config, tmp_path, monkeypatch):
    repo, base, c1, c2 = _repo(tmp_path)
    seen: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen,
                                 candidate_sha={"candidate-a": c2})
    got = _review(cfg, stages, audit, _build(repo, "candidate-a", c1, base))
    assert not isinstance(got, BaseException), got
    assert [s["readme"] for s in seen] == ["# Tags\nThe judged build's README.\n"] * 2
    scrubs = [r for r in _rows(audit) if r["event"] == "scrub_verified"]
    assert {(r["commit"], r["tree"]) for r in scrubs} == {
        (c1, lw.git(repo, "rev-parse", f"{c1}^{{tree}}"))}


# Checks that a candidate taken up with no build in this run is reviewed at its own
# commit (README and tests of c1), not at HEAD, the base.
def test_a_resumed_final_verdict_reviews_the_taken_up_commit_never_head(
        config, tmp_path, monkeypatch):
    repo, base, c1, _c2 = _repo(tmp_path)
    assert lw.git(repo, "rev-parse", "HEAD") == base
    seen: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen)
    got = _review(cfg, stages, audit, _build(repo, "candidate-a-b7", c1, base))
    assert not isinstance(got, BaseException), got
    for s in seen:
        assert s["readme"] == "# Tags\nThe judged build's README.\n", s
        assert s["tests"] == ["test_api.py", "test_tags.py"], s
    assert {r["commit"] for r in _rows(audit) if r["event"] == "scrub_verified"} == {c1}


# Checks that a build with no commit is refused as a Haskap defect (TreeMismatch)
# before any reviewer runs, and no reviewer is substituted.
def test_a_review_with_no_recorded_commit_is_refused_as_haskaps_defect(
        config, tmp_path, monkeypatch):
    repo, base, c1, _c2 = _repo(tmp_path)
    seen: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen)
    build = _build(repo, "candidate-a-b7", c1, base).model_copy(update={"commit_sha": ""})
    got = _review(cfg, stages, audit, build)
    assert seen == []                                   # no reviewer was given anything
    from harness.loop.judge import tree_refused

    refused = tree_refused(got)
    assert isinstance(refused, tree_binding.TreeMismatch), got
    assert "no commit is recorded for it" in str(refused) and str(refused).startswith(
        "Haskap defect")
    # Not a model failing: no reviewer is swapped for the next in its chain.
    assert not [r for r in _rows(audit) if r["event"] == "reviewer_substituted"]


# Checks that the loop judge records a refused tree as a Haskap-side problem with no
# blocking finding and writes a tree_mismatch event.
def test_the_loop_judge_files_a_refused_tree_as_haskaps_never_a_repair(
        config, tmp_path, monkeypatch):
    from harness.loop import judge as judge_mod
    from harness.loop.calls import BuildOutcome

    repo, base, c1, _c2 = _repo(tmp_path)
    seen: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen)

    # Stand-in bound_commit: finds no commit.
    def no_commit(_cid, _given, _known):
        return ""

    monkeypatch.setattr(tree_binding, "bound_commit", no_commit)
    out = BuildOutcome(candidate_id="candidate-a-b7", commit=c1, worktree=str(repo),
                       patch=lw.git(repo, "diff", base, c1) + "\n", files=("README.md", "app.py"),
                       tests_passed=True, agent="producer", round=7,
                       model="anthropic/claude-sonnet-5-5", family="anthropic")
    v = asyncio.run(judge_mod.judge(ticket=_ticket(), outcome=out, audit=audit, round_no=7,
                                    stages=stages, config=cfg, final=True))
    assert seen == []
    assert v.tree_refused and v.blocking == [], v
    assert v.haskap_side and v.haskap_side[0].startswith("Haskap defect"), v.haskap_side
    [tm] = [r for r in _rows(audit) if r["event"] == "tree_mismatch"]
    assert tm["examined_by"] == "review" and tm["candidate_id"] == "candidate-a-b7"


# Checks that snapshot.create refuses an export whose tree differs from the expected
# commit (naming the differing and missing files, leaving no snapshot), and refuses
# exporting a commit other than the expected one.
def test_the_snapshot_guard_refuses_a_tree_that_is_not_the_commit(tmp_path, monkeypatch):
    repo, base, c1, _c2 = _repo(tmp_path)
    real_export = snapshot_mod._export
    snap = snapshot_mod.create(repo=repo, sha=c1, candidate_id="c", reviewer_slot="s",
                               root=tmp_path / "snaps", forbidden_tokens=[], expect_commit=c1)
    assert (snap.commit, snap.tree) == (c1, lw.git(repo, "rev-parse", f"{c1}^{{tree}}"))
    # The export given the base's files (what the live reviewers read).
    monkeypatch.setattr(snapshot_mod, "_export", lambda r, _sha, dest: real_export(r, base, dest))
    with pytest.raises(tree_binding.TreeMismatch) as got:
        snapshot_mod.create(repo=repo, sha=c1, candidate_id="c", reviewer_slot="s",
                            root=tmp_path / "snaps", forbidden_tokens=[], expect_commit=c1)
    assert "differ (README.md, app.py)" in str(got.value)
    assert "tests/test_tags.py" in str(got.value)        # missing from the base's tree
    assert not (tmp_path / "snaps" / "c-s").exists()     # nothing left to review
    # And asked to export another commit than the one expected.
    monkeypatch.setattr(snapshot_mod, "_export", real_export)
    with pytest.raises(tree_binding.TreeMismatch, match="to be exported from"):
        snapshot_mod.create(repo=repo, sha=base, candidate_id="c", reviewer_slot="s",
                            root=tmp_path / "snaps", forbidden_tokens=[], expect_commit=c1)


# Checks that a reviewer whose origin verdict is marked invalid for the tree is asked
# afresh (no replay origin), while the other reviewer may be taken up.
def test_a_review_the_resumed_run_made_on_another_tree_is_never_taken_up(
        config, tmp_path, monkeypatch):
    repo, base, c1, _c2 = _repo(tmp_path)
    origin = tmp_path / "runs" / "run-o"
    (origin / "conversations").mkdir(parents=True)
    (origin / "audit.jsonl").write_text("")
    monkeypatch.setattr(tree_binding, "invalid_verdicts", lambda _d, _a=None: {
        (7, "candidate-a-b7", "security_reviewer")})
    seen: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen, resumed_from="run-o")
    _review(cfg, stages, audit, _build(repo, "candidate-a-b7", c1, base))
    by = {s["role"]: s["replay_from"] for s in seen}
    assert by["security_reviewer"] is None                       # asked afresh
    assert by["architecture_reviewer"] is not None               # may be taken up
