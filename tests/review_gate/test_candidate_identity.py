# tests/review_gate/test_candidate_identity.py
# Purpose: Checks that every candidate-specific check is bound to the exact candidate
#   it is of, asserting on the files each check was given, not on the ids it was told:
#   two candidates in one copy, a missing commit (refused as Haskap's defect), a later
#   revision built during a check, superseded results, an interrupted and resumed
#   evaluation, and a composition hand-off.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs on the real stages (make_stages, the specialists' Hooks, the loop engine and
# its SdkAgents); only the model call is a stand-in, which reads the tree it was
# handed. Synthetic repositories only.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import harness.agents.sdk_stages as stages_mod
from harness.agents.schemas import VerdictOut
from harness.loop import calls
from harness.loop.judge import tree_refused
from harness.models import Diff
from harness.record.audit import AuditLog
from harness.review import snapshot as snapshot_mod
from harness.review import tree_binding
from harness.runtime import git_ops
from harness.specialists import runners
from harness.specialists.engine import Hooks
from tests.review_gate.test_review_tree_binding import _build, _repo, _review, _rows
from tests.support import loop_world as lw

JUDGED = "# Tags\nThe judged build's README.\n"


# Builds the real stages for run-r with a stand-in reviewer that records, by
# candidate, the README and Python files of the snapshot it was given.
# Inputs: during(n) is called after the n-th review.
# Returns: (config, stages, audit). Side effects: monkeypatches sdk_stages.
def _stages(config, tmp_path, monkeypatch, repo, seen, *, candidate_sha=None, during=None):
    # Stand-in reviewer call: records what its snapshot holds, adds a tool call,
    # and answers pass.
    async def reviewer(*, stage, role, message, workspace=None, tool_sink=None,
                       response_schema=None, **kw):
        ws = Path(workspace)
        seen.append({"role": role.value, "candidate": ws.name.rsplit("-", 1)[0].rsplit("-", 1)[0]
                     if ws.name.count("-") > 2 else ws.name,
                     "dir": ws.name, "readme": (ws / "README.md").read_text(),
                     "files": sorted(str(p.relative_to(ws)) for p in ws.rglob("*.py"))})
        if during is not None:
            during(len(seen))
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
                                    "snapshot_root": Path(f"ident-{tmp_path.name}")})
    (tmp_path / "runs").mkdir(exist_ok=True)
    audit = AuditLog(tmp_path / "runs", "run-r")
    from harness.models import Approach
    from harness.record.observability import TraceLog, Tracer

    stages = stages_mod.make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="run-r", audit=audit,
        approaches=[Approach(id="A1", summary="s", tradeoffs="t")], ticket_id="T-1",
        tracer=Tracer(TraceLog(tmp_path / "traces", "run-r")), candidate_sha=candidate_sha)
    return cfg, stages, audit


# Commits another candidate (its own README and other.py) on a branch off the base in
# the same copy, then detaches HEAD at the base. Returns: its commit sha.
def _second_candidate(repo: Path, base: str) -> str:
    lw.git(repo, "checkout", "-q", "-b", "other", base)
    (repo / "README.md").write_text("# Other\nThe other candidate's README.\n")
    (repo / "other.py").write_text("OTHER = True\n")
    lw.git(repo, "add", "-A")
    lw.git(repo, "commit", "-q", "-m", "other")
    sha = lw.git(repo, "rev-parse", "HEAD")
    lw.git(repo, "checkout", "-q", "--detach", base)
    return sha


# ------------------------------------------------------------------ reviews


# Checks that with two candidates in one copy and the run's latest-build record naming
# them crossed, each candidate's reviewers read exactly its own commit's files.
def test_two_candidates_in_one_copy_each_review_reads_its_own_files(config, tmp_path, monkeypatch):
    repo, base, c1, _c2 = _repo(tmp_path)
    cb = _second_candidate(repo, base)
    seen: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen,
                                 candidate_sha={"candidate-a": cb, "candidate-b": c1})
    from harness import pipeline
    from tests.review_gate.test_review_tree_binding import _ticket

    a, b = _build(repo, "candidate-a", c1, base), _build(repo, "candidate-b", cb, base)
    got = asyncio.run(pipeline._review_all([a, b], _ticket(), cfg, stages, 1, audit, {}))
    assert not any(isinstance(g, BaseException) for g in got), got
    by = {}
    for s in seen:
        by.setdefault(s["dir"].split("-")[1], set()).add((s["readme"], tuple(s["files"])))
    assert by["a"] == {(JUDGED, ("app.py", "tests/test_api.py", "tests/test_tags.py"))}
    assert by["b"] == {("# Other\nThe other candidate's README.\n",
                        ("app.py", "other.py", "tests/test_api.py"))}
    scrubs = {(r["candidate_id"], r["commit"]) for r in _rows(audit) if r["event"] == "scrub_verified"}
    assert scrubs == {("candidate-a", c1), ("candidate-b", cb)}


# Checks that after a review of c1, a build of the same id with no commit is refused
# as a tree mismatch and not reviewed on c1, c2 or the base.
def test_a_reviewed_build_with_no_commit_is_refused_never_an_earlier_binding(
        config, tmp_path, monkeypatch):
    repo, base, c1, c2 = _repo(tmp_path)
    seen: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen,
                                 candidate_sha={"candidate-a": c2})
    _review(cfg, stages, audit, _build(repo, "candidate-a", c1, base))
    assert {s["readme"] for s in seen} == {JUDGED}
    seen.clear()
    got = _review(cfg, stages, audit,
                  _build(repo, "candidate-a", c1, base).model_copy(update={"commit_sha": ""}))
    assert seen == []
    refused = tree_refused(got)
    assert isinstance(refused, tree_binding.TreeMismatch), got
    assert "no commit is recorded for it" in str(refused)


# Checks that a later revision recorded while the first review runs moves neither the
# second review nor a block's evidence re-run off the judged commit.
def test_a_later_revision_built_during_the_reviews_does_not_move_them(config, tmp_path, monkeypatch):
    repo, base, c1, c2 = _repo(tmp_path)
    seen: list = []
    known = {"candidate-a": c1}

    # Records the later revision for the candidate after the first review.
    def build_again(n):
        if n == 1:
            known["candidate-a"] = c2          # the build stage records the later build

    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen, candidate_sha=known,
                                 during=build_again)
    got = _review(cfg, stages, audit, _build(repo, "candidate-a", c1, base))
    assert not isinstance(got, BaseException), got
    assert [s["readme"] for s in seen] == [JUDGED, JUDGED]
    assert known["candidate-a"] == c2
    # The evidence re-run of a block on it: a snapshot of c1, compared with c1.
    made = []
    real = snapshot_mod.create

    # Wrapper around snapshot.create that records the sha, the expected commit and
    # the README it exported.
    def spy(**kw):
        snap = real(**kw)
        made.append((kw["sha"], kw["expect_commit"], (snap.path / "README.md").read_text()))
        return snap

    from harness.models import EvidenceRecord, Role

    monkeypatch.setattr(snapshot_mod, "create", spy)
    verdict = SimpleNamespace(candidate_id="candidate-a", role=Role.SECURITY_REVIEWER,
                              evidence=EvidenceRecord(claim="c", test_path="tests/test_tags.py",
                                                      command="python -m pytest -q tests/test_tags.py",
                                                      observed="1 passed"),
                              reasoning="r")
    stages.verify_evidence(verdict, 7)
    assert made and made[0] == (c1, c1, JUDGED)


# ------------------------------------------------------------------ specialist checks


# Builds engine Hooks without __init__ with acceptance tests that pass only on
# candidate a's tree, and optionally a blocking browser acceptance specialist.
def _hooks(tmp_path, repo, *, browser: bool):
    ba = SimpleNamespace(role="browser_acceptance",
                         profile=SimpleNamespace(ref="browser-acceptance",
                                                 authority=SimpleNamespace(kind="blocking")))
    h = Hooks.__new__(Hooks)
    h.team = SimpleNamespace(get=lambda r: ba if browser and r == "browser_acceptance" else None,
                             app=None, specialists=[ba] if browser else [])
    h.config = SimpleNamespace(gate=SimpleNamespace(denylist_paths=()))
    h.audit = AuditLog(tmp_path / "runs", "r")
    h.run_dir = tmp_path / "runs" / "r"
    h.repo = repo
    h.origin_dir = None
    h.by_diff, h.results, h.test_runs = {}, {}, {}
    h.tests = runners.AcceptanceTests(
        files={"tests/test_value.py": "from app import VALUE\n\ndef test_value():\n"
                                      "    assert VALUE == 'mine'\n"},
        tests=[], untestable=[], base_results={}, commit="c")
    return h


# Creates one repository holding two candidates' worktrees and commits (a with
# VALUE 'mine', b with VALUE 'theirs'). Returns: (repo, {name: (worktree, sha)}).
def _two_in_one_copy(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    lw.git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n")
    lw.git(repo, "add", "-A")
    lw.git(repo, "commit", "-qm", "base")
    made = {}
    for name, value in (("a", "mine"), ("b", "theirs")):
        wt = git_ops.create_worktree(repo=repo, root=tmp_path / "wt", branch=f"harness/r-r1/{name}")
        (wt.path / "app.py").write_text(f"VALUE = {value!r}\n")
        sha = git_ops.commit_all(worktree=wt, message=name)
        git_ops.export_tree(repo, sha, git_ops.check_export(wt.path))
        made[name] = (wt.path, sha)
    return repo, made


# Returns a candidate build namespace with id `cid`, worktree `wt` and commit `sha`.
def _cand(cid, wt, sha):
    return SimpleNamespace(candidate_id=cid, worktree_path=str(wt), commit_sha=sha, builder_id="b",
                           diff=Diff(patch=f"+{cid}\n", files=("app.py",), lines_changed=1))


# Checks that candidate-b's build naming candidate-a's worktree runs no tests there,
# and its browser check is incomplete as a Haskap defect with a tree_mismatch record.
def test_a_check_handed_another_candidates_worktree_is_refused_not_run_there(tmp_path):
    repo, made = _two_in_one_copy(tmp_path)
    (wt_a, sha_a), (_wt_b, sha_b) = made["a"], made["b"]
    h = _hooks(tmp_path, repo, browser=False)
    asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), _cand("candidate-a", wt_a, sha_a), 1))
    assert h.test_runs["candidate-a"] == {"tests/test_value.py::test_value": "passed"}

    h = _hooks(tmp_path, repo, browser=True)
    out = asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"),
                                        _cand("candidate-b", wt_a, sha_b), 1))
    assert "candidate-b" not in h.test_runs                      # nothing ran on a's tree
    [r] = out
    assert (r.role, r.outcome, r.revision) == ("browser_acceptance", "incomplete", sha_b)
    assert r.summary.startswith("Not checked: Haskap defect") and "differ (app.py)" in r.summary
    rows = [json.loads(x) for x in (h.audit.dir / "audit.jsonl").read_text().splitlines()]
    [tm] = [x for x in rows if x["event"] == "tree_mismatch"]
    assert (tm["candidate_id"], tm["commit"], tm["examined_by"]) == ("candidate-b", sha_b, "check")
    assert h.required_results("candidate-b", revision=sha_b) == {
        "browser_acceptance": (None, f"incomplete: {r.summary}")}


# Checks that a candidate with no commit gets an incomplete check and no tests run.
def test_a_check_with_no_commit_is_refused(tmp_path):
    repo, made = _two_in_one_copy(tmp_path)
    wt_a, _sha = made["a"]
    h = _hooks(tmp_path, repo, browser=True)
    [r] = asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), _cand("candidate-a", wt_a, ""), 1))
    assert r.outcome == "incomplete" and "no commit is recorded for it" in r.summary
    assert "candidate-a" not in h.test_runs


# Returns a browser acceptance result for `cid` at revision `sha` with `outcome`.
def _result(cid, sha, outcome):
    return runners.SpecialistResult(stage="acceptance", role="browser_acceptance", profile="p",
                                    candidate_id=cid, revision=sha, outcome=outcome,
                                    authority="blocking", blocking=outcome == "failed",
                                    summary=f"{outcome} on {sha[:7]}", label="Browser acceptance")


# Checks that when a loop judges build 1 (failed) of a candidate id whose build 2
# passed, the gate and reviewers get build 1's result, and an unchecked revision gets
# "did not run".
def test_a_later_builds_pass_never_stands_for_the_judged_build(tmp_path):
    from harness.loop import judge as judge_mod

    h = _hooks(tmp_path, tmp_path, browser=True)
    h.__dict__["revision_of_diff"] = {"d1": "c1" * 20, "d2": "c2" * 20}
    h.by_diff = {"d1": "candidate-a", "d2": "candidate-a"}
    for sha, outcome in (("c1" * 20, "failed"), ("c2" * 20, "passed")):
        out = [_result("candidate-a", sha, outcome)]
        h.results["candidate-a"] = out
        h.__dict__.setdefault("by_revision", {})[("candidate-a", sha)] = out
    judged = SimpleNamespace(candidate_id="candidate-a", commit_sha="c1" * 20)
    got = judge_mod.of_revision(h.required_results, judged)
    assert got["browser_acceptance"][0] is False, got
    assert judge_mod.of_revision(h.incomplete_for, judged) == []
    # A revision never checked: not run on it (never the other build's pass).
    other = SimpleNamespace(candidate_id="candidate-a", commit_sha="c3" * 20)
    assert judge_mod.of_revision(h.required_results, other) == {
        "browser_acceptance": (None, "did not run on this revision")}
    # The reviewers of build 1 are given build 1's result.
    h._shares = lambda role, target: True
    brief = h.review_brief("d1", "security_reviewer")
    assert "failed on c1c1c1c" in brief and "passed on c2c2c2c" not in brief, brief


# ------------------------------------------------------------------ the loop's own checks


# Checks that the loop evaluator works on a snapshot of the commit it judges, and a
# snapshot holding the base's files instead is refused with no call and recorded as a
# Haskap defect.
def test_an_evaluation_reads_its_commits_snapshot_compared_file_by_file(monkeypatch, tmp_path):
    from harness.agents import sdk_stages

    repo = lw.make_repo(tmp_path, {"index.html": "<h1>base</h1>\n"})
    base = lw.git(repo, "rev-parse", "HEAD")
    (repo / "index.html").write_text("<h1>candidate</h1>\n")
    lw.git(repo, "commit", "-qam", "c")
    cand = lw.git(repo, "rev-parse", "HEAD")
    lw.git(repo, "checkout", "-q", "--detach", base)
    read: list = []

    # Stand-in run_traced_role: records the workspace's index.html.
    async def fake(**kw):
        read.append((Path(kw["workspace"]) / "index.html").read_text())
        return None, None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    monkeypatch.setattr(sdk_stages, "_persistence", lambda *a: {})
    monkeypatch.setattr(sdk_stages, "hook_log_for", lambda *a: None)
    cfg = SimpleNamespace(repo_path=str(repo), resolved_snapshot_root=tmp_path / "snaps")
    audit = AuditLog(tmp_path / "runs", "r")

    # Stand-in team whose every role uses a Kimi model.
    class Team:
        # Returns a role entry with the fixed model.
        def get(self, role):
            return SimpleNamespace(model=SimpleNamespace(model="kimi/kimi-k3", provider="kimi"))

    agents = calls.SdkAgents(ticket=lw.ticket(), config=cfg, config_path=tmp_path / "c.yaml",
                             run_id="r", resumed_from="", audit=audit, ledger=None, tracer=None,
                             stages=None, team=Team(), roles={})
    req = calls.CallRequest(agent="evaluator", role="evaluator", schema="EvaluationOut",
                            message="m", identity="i", state="score", iteration=2,
                            commit=cand, candidate_id="c1-produce")
    asyncio.run(agents.call(req))
    assert read == ["<h1>candidate</h1>\n"]

    real = snapshot_mod._export
    monkeypatch.setattr(snapshot_mod, "_export", lambda r, _sha, dest: real(r, base, dest))
    res = asyncio.run(agents.call(req))
    assert read == ["<h1>candidate</h1>\n"]                 # not asked on the base's files
    assert res.output is None and res.harness_fault.startswith("Haskap defect")
    [tm] = [json.loads(x) for x in (audit.dir / "audit.jsonl").read_text().splitlines()
            if '"tree_mismatch"' in x]
    assert (tm["commit"], tm["candidate_id"], tm["round"]) == (cand, "c1-produce", 2)


LOOP = """
start: produce
states:
  produce: {action: build, agent: producer, next: [{else: score}]}
  score: {action: evaluate, agent: evaluator, schema: EvaluationOut, iteration: true, next: [{if: thresholds_met, to: done}, {if: bounds_left, to: score}, {else: unmet}]}
  done: {action: end, outcome: completed}
  unmet: {action: end, outcome: target_unmet}
success: [thresholds_met]
"""
ROLES = [{"key": "producer", "profile": "builder", "role": "builder", "slots": ["builder-a"]},
         {"key": "evaluator", "profile": "evaluator", "role": "evaluator", "slots": ["evaluator"]}]
RUBRIC = """artifact: document
criteria:
  - {id: look, description: "The heading names the notes.", check: judged, threshold: 7, weight: 1}
"""


# Stands in for the process dying; a BaseException no step handles.
class _Killed(BaseException):
    pass


# Runs the rubric loop on the real engine with an evaluator scoring from `scores`
# (an exception in the list is raised instead); `seen` collects each evaluation's
# commit and candidate. Returns: (outcome, audit log, stand-in agents).
def _loop(tmp_path, repo, seen, *, run_id="run-loop1", resumed_from="", builds=None,
          scores=None):
    # Returns a stand-in evaluator answer for `score`.
    def evaluator(score):
        # Records the request's commit and candidate, returns the score.
        def answer(req):
            seen.append((req.commit, req.candidate_id))
            return {"criteria": [{"id": "look", "score": score}], "generic_flags": []}
        return answer

    script = [x if isinstance(x, BaseException) else evaluator(x) for x in (scores or [8])]
    agents = lw.Standin(repo, calls={"score": script},
                        builds=builds or {"produce": [lw.write({"index.html": "<h1>Notes</h1>\n"})]})
    t = lw.ticket(criteria=("index.html meets every criterion of rubric.yaml",),
                  protected=("rubric.yaml",), rubric="rubric.yaml")
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(LOOP, roles=ROLES), ticket_=t, run_id=run_id,
                                       resumed_from=resumed_from))
    return out, log, agents


# Checks that an evaluation with no current commit recorded is not asked and is
# recorded as a tool defect.
def test_an_evaluation_with_no_version_to_evaluate_is_refused_not_given_the_base(tmp_path):
    from harness.loop import engine as le

    ph = lw.phase(LOOP, roles=ROLES)
    e = le.Engine.__new__(le.Engine)
    e.phase, e.spec = ph, ph.spec
    e.doc = {"artifacts": {}, "workflow": {"iteration": 1}}
    blockers: list = []
    e._blocker = lambda cause, detail, **k: blockers.append((cause, detail))
    e._assignment = lambda name, st: "score the current version"

    # Stand-in call: any call fails the test.
    async def never(*a, **kw):
        raise AssertionError("the evaluation was asked with no version to evaluate")

    e._call = never
    asyncio.run(e._a_call("score", ph.spec.states["score"]))
    assert blockers == [("tool_defect", ("Haskap defect: the 'score' evaluation has no version "
                                         "to evaluate (no current commit is recorded); nothing "
                                         "was evaluated"))]


# Checks that after the process dies in the second evaluation, the resume builds
# nothing, keeps the first and asks the second again on the same commit.
def test_an_interrupted_evaluation_is_asked_again_on_its_own_commit(tmp_path):
    repo = lw.make_repo(tmp_path, {"rubric.yaml": RUBRIC, "index.html": "<h1>draft</h1>\n"})
    seen: list = []
    with pytest.raises(_Killed):
        _loop(tmp_path, repo, seen, scores=[5, _Killed()])
    [(c1, cid)] = seen
    assert lw.git(repo, "show", f"{c1}:index.html") == "<h1>Notes</h1>"
    seen2: list = []
    _o2, _l2, agents2 = _loop(tmp_path, repo, seen2, run_id="run-loop2", resumed_from="run-loop1")
    assert [m for m in agents2.made if m[0] == "build"] == []
    assert seen2 == [(c1, cid)]                      # the second only, on c1


# Checks that Engine._call takes up a recorded answer only when it was about the same
# commit (no request counted), and asks again for another commit or none.
def test_a_recorded_answer_about_another_commit_is_asked_again_not_taken_up():
    from harness.loop import engine as le

    # Raised when the engine reserves a new call (the answer was asked again).
    class Asked(Exception):
        pass

    # Stand-in journal returning a recorded result and noting what it takes up.
    class Journal:
        # Stores the result to return and an empty take-up list.
        def __init__(self, result):
            self.result, self.taken_up = result, []

        # Records the operation id and returns the recorded result.
        def take_up(self, oid):
            self.taken_up.append(oid)
            return self.result

    # Returns an Engine without __init__ whose journal holds an answer recorded about
    # `recorded_commit` (none when None).
    def engine(recorded_commit):
        e = le.Engine.__new__(le.Engine)
        e.phase = SimpleNamespace(roles={}, blueprint="b")
        e._op = lambda *a, **k: "OID"
        result = {"output": {"criteria": [{"id": "look", "score": 9}], "generic_flags": []},
                  "commit": recorded_commit, "model": "m", "conversation_id": "c"}
        if recorded_commit is None:
            result.pop("commit")             # an earlier build's record: no commit named
        e.journal = Journal(result)

        # Raises Asked.
        def reserve(agent, oid=""):
            raise Asked()

        e._reserve = reserve
        return e

    st = SimpleNamespace()
    e = engine("c1" * 20)
    got = asyncio.run(e._call("score", st, agent="evaluator", schema="EvaluationOut",
                              assignment="a", commit="c1" * 20))
    from harness.subscription import request_limit

    # Taken up: nothing asked, nothing counted in the run's request ledger.
    assert got.output is not None and e.journal.taken_up == ["OID"] and request_limit.usage() == {}
    for other in ("f" * 40, None):
        e = engine(other)
        with pytest.raises(Asked):
            asyncio.run(e._call("score", st, agent="evaluator", schema="EvaluationOut",
                                assignment="a", commit="c1" * 20))
        assert e.journal.taken_up == [], other


# Checks that _tree_bound refuses a candidate with no commit, or a commit with no
# tree, as a tool defect and records it.
def test_a_verdict_with_no_commit_runs_no_check(tmp_path):
    from harness.loop import engine as le
    from harness.loop.calls import BuildOutcome

    e = le.Engine.__new__(le.Engine)
    rec, blockers = [], []
    e.repo, e.ticket, e.doc = tmp_path, SimpleNamespace(id="T-1"), {"workflow": {"iteration": 3}}
    e._record = rec.append
    e._blocker = lambda cause, detail, **k: blockers.append((cause, detail))
    out = BuildOutcome(candidate_id="c2-revise", commit="", worktree=str(tmp_path), round=3)
    assert e._tree_bound(out, True) is False
    assert blockers and blockers[0][0] == "tool_defect" and "no commit is recorded" in blockers[0][1]
    assert rec and rec[0].examined_by == "check"
    # A commit and no tree: never the process's own folder in its place.
    blockers.clear()
    out = BuildOutcome(candidate_id="c2-revise", commit="c" * 40, worktree="", round=3)
    assert e._tree_bound(out, True) is False
    assert "no tree is recorded for it" in blockers[0][1]


# Checks that a handed candidate whose commit does not exist raises LoopDefect instead
# of being judged on an empty change.
def test_a_handed_candidate_whose_change_cannot_be_read_stops_the_hand_off(tmp_path):
    from harness.loop import engine as le

    repo = lw.make_repo(tmp_path, {"a.txt": "a\n"})
    e = le.Engine.__new__(le.Engine)
    e.repo = repo
    e.doc = {"artifacts": {"base": {"run_base": lw.git(repo, "rev-parse", "HEAD")}}}
    with pytest.raises(le.LoopDefect, match="could not be read"):
        e._outcome_of({"candidate_id": "candidate-a-b4", "commit": "e" * 40,
                       "branch": "harness/run-x-r4/0123456789"})


# Checks, on a composition killed at the hand-off and resumed, that every check runs on
# its candidate's commit, the adopted candidate is evaluated first on the handed
# commit, and the final verdict's change is the final commit's change from the run's
# base.
def test_a_composition_hand_off_carries_the_exact_candidate_into_every_check(tmp_path, monkeypatch):
    from harness.loop import engine as le
    from harness.loop.judge import as_build
    from tests.loops.test_loop_handoff import _doc_of, _judge, _Killed, _run
    from tests.support import handoff_world as hw

    repo = lw.make_repo(tmp_path, hw.repo_files())
    run_base = lw.git(repo, "rev-parse", "HEAD")
    asked: list = []

    # Returns a stand-in evaluator answer with `clarity` that records the commit.
    def scored(clarity):
        # Records the commit and returns the evaluation.
        def answer(req):
            asked.append(req.commit)
            return hw.evaluation(clarity)
        return answer

    agents = lw.Standin(repo, calls={"plan": [hw.milestones()],
                                     "score": [scored(4), scored(8)],
                                     "confirm": [hw.evaluation(8.5)]},
                        builds={"increment": [hw.by_milestone], "revise": [hw.readme(hw.README_V2)]})
    checked: list = []
    real_judge = _judge([])

    # Wrapper around the judge that records each verdict's commit, README and changed
    # files.
    async def judging(**kw):
        out = kw["outcome"]
        tree = git_ops.candidate_tree(out.worktree)
        diff = as_build(out).gate_diff
        checked.append({"commit": out.commit, "final": kw["final"],
                        "readme": (Path(tree) / "README.md").read_text(),
                        "files": set(diff.files), "patch_files": {
                            ln.split(" b/", 1)[1] for ln in diff.patch.splitlines()
                            if ln.startswith("diff --git ")}})
        return await real_judge(**kw)

    real = le._handoff_for
    monkeypatch.setattr(le, "_handoff_for", lambda *a, **k: (_ for _ in ()).throw(_Killed()))
    with pytest.raises(_Killed):
        _run(tmp_path, repo, agents, run_id="run-h1")
    monkeypatch.setattr(le, "_handoff_for", real)
    from tests.loops import test_loop_handoff as h21

    monkeypatch.setattr(h21, "_judge", lambda seen: judging)
    out, log = _run(tmp_path, repo, agents, run_id="run-h2", resumed_from="run-h1")
    assert out.status == "awaiting_approval", out
    [h] = lw.lines(log, "loop_handoff")
    down = _doc_of(log.dir, "quality-refinement")
    first, final = down["candidates"]
    assert first["commit"] == h["commit"]
    assert asked[0] == h["commit"]                      # the adopted version, evaluated first
    assert checked
    for c in checked:
        assert c["readme"].rstrip("\n") == lw.git(repo, "show", f"{c['commit']}:README.md"), c
    [fin] = [c for c in checked if c["final"]]
    assert fin["commit"] == final["commit"]
    want = set(lw.git(repo, "diff", "--name-only", run_base, final["commit"]).split())
    assert fin["files"] == want and fin["patch_files"] == want
