# tests/review_gate/test_baseline_pipeline.py
# Purpose: Checks a failed browser check's comparison with the original code through
#   the real specialists engine (check_candidate) and the loop judge's final checks:
#   the candidate's own verdict is unchanged by the comparison and the gate still
#   refuses it, for each comparison result, per revision, switched off, and cancelled
#   and then made again on resume.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each scenario is a real git repository whose base and candidate commits hold a
# static site, checked in real sandboxed Chrome with only the acceptance agent
# replaced by its steps. The browser tests need HASKAP_BROWSER_TESTS=required and
# HASKAP_SANDBOX_TESTS=required.

from __future__ import annotations

import asyncio
import copy
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import BrowserCheckOut
from harness.models import BuildResult, Diff, SuiteResults
from harness.record.audit import AuditLog
from harness.specialists import baseline, runners
from harness.specialists.engine import Hooks
from tests.review_gate import test_browser_selector_fix as sf
from tests.support import audit_fixture as af
from tests.support import loop_world as lw
from tests.support import procs

LAUNCH = {"services": [{"name": "site", "runtime": "static", "working_directory": "site",
                        "readiness_path": "/index.html"}], "open_path": "/"}
STEPS = [{"op": "goto", "path": "/"},
         {"op": "assert_text", "selector": "h1", "text": "Notes"},          # A1, AC1
         {"op": "assert_text", "selector": "#n", "text": "2 notes"}]        # A2, AC2
CHECKS = [BrowserCheckOut(criterion="AC1", assertions=["A1"], outcome="checked"),
          BrowserCheckOut(criterion="AC2", assertions=["A2"], outcome="checked")]
TICKET = sf._ticket("The heading says Notes.", "The count is shown.")
VERDICT = ("outcome", "blocking", "classification", "summary", "evidence", "uncertainty",
           "reproduced", "assertions", "revision")


# Returns a static page with heading `h1` and note count `n`.
def _page(h1: str, n: str = "2 notes") -> str:
    return f"<!doctype html><html><body><h1>{h1}</h1><p id='n'>{n}</p></body></html>"


# A repository with its base commit on main, its candidates (one worktree and commit
# each) and the run's real engine Hooks, as the pipeline makes them; `origin` makes the
# run a resume of that run.
class World:
    # Creates (or reuses `repo`) the repository with `base_files`, records the run start
    # and builds Hooks whose acceptance agent runs STEPS through the real browser
    # executor.
    def __init__(self, tmp: Path, base_files: dict[str, str], *, run_id: str = "run-b24",
                 origin: Path | None = None, repo: Path | None = None):
        self.tmp = tmp
        self.repo = repo or lw.make_repo(tmp, base_files)
        self.base = lw.git(self.repo, "rev-parse", "HEAD")
        self.runs = tmp / "runs"
        audit = AuditLog(self.runs, run_id)
        audit.record(af.run_start(**({"resumed_from": origin.name} if origin else {})))
        ba = SimpleNamespace(role="browser_acceptance", stage="acceptance", model=None,
                             timeout_seconds=120, profile=sf.Spec.profile)
        team = SimpleNamespace(specialists=[ba], app=None, viewports=None, journey=None,
                               get=lambda role: ba if role == "browser_acceptance" else None)
        cfg = SimpleNamespace(runs_root=self.runs, gate=SimpleNamespace(denylist_paths=()))
        self.hooks = Hooks(team=team, traced=sf._agent(CHECKS, steps=STEPS), config=cfg,
                           config_path=tmp / "c.yaml", run_id=run_id, audit=audit,
                           repo=self.repo, worktree_root=tmp / "wt", create_worktree=None,
                           commit_all=None, origin_dir=origin)
        self.run_dir = self.runs / run_id

    # Commits `files` on candidate branch `name` (a worktree from the base).
    # Returns: the BuildResult for that commit, with the static launch record.
    def candidate(self, name: str, files: dict[str, str]) -> BuildResult:
        wt = self.tmp / "cands" / name
        if not wt.exists():
            lw.git(self.repo, "worktree", "add", "-q", "-b", name, str(wt), self.base)
        for rel, text in files.items():
            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
            (wt / rel).write_text(text)
        lw.git(wt, "add", "-A")
        lw.git(wt, "commit", "-q", "-m", name)
        sha = lw.git(wt, "rev-parse", "HEAD")
        patch = lw.git(self.repo, "diff", self.base, sha)
        return BuildResult(builder_id="builder-a", approach_id="a", branch=name, model="m",
                           family="f", diff=Diff(patch=patch, files=tuple(files),
                                                 lines_changed=1),
                           test_results=SuiteResults(passed=True, command="t", summary="ok"),
                           worktree_path=str(wt), candidate_id="candidate-a", commit_sha=sha,
                           launch=LAUNCH, efficacy_outcome="verified")

    # Runs Hooks.check_candidate on `build` for round `round_no`. Returns: its results.
    def check(self, build: BuildResult, round_no: int = 1):
        return asyncio.run(self.hooks.check_candidate(SimpleNamespace(id="T-1", **{
            k: getattr(TICKET, k) for k in ("problem", "definition_of_done",
                                            "acceptance_criteria")}), build, round_no))

    # Returns the run's audit rows.
    def rows(self) -> list[dict]:
        return [json.loads(x) for x in (self.run_dir / "audit.jsonl").read_text().splitlines()]

    # Runs the loop judge's final checks on `build` with these Hooks.
    # Returns: the judge's verdict.
    def judge(self, build: BuildResult, round_no: int = 1):
        from harness.config import GateConfig
        from harness.loop import judge as judge_mod

        ticket = SimpleNamespace(id="T-1", requirement_changes=(), protected_files=(),
                                 expected_files=("site/index.html",), new_files=(),
                                 acceptance_criteria=(), definition_of_done="", problem="")
        return asyncio.run(judge_mod.judge(
            ticket=ticket, outcome=SimpleNamespace(build=build), audit=self.hooks.audit,
            round_no=round_no, specialists=self.hooks, final=True, efficacy=(True, "shown"),
            config=SimpleNamespace(gate=GateConfig())))


# Provides a list that receives, for each comparison, the candidate's verdict fields
# just before and just after it ran. Side effects: wraps runners.compare_with_base.
@pytest.fixture
def watched(monkeypatch):
    seen: list[tuple[dict, dict]] = []
    real = runners.compare_with_base

    # Wrapper around the real comparison that records the verdict before and after.
    async def compare(out, kw, **base):
        before = {k: copy.deepcopy(getattr(out, k)) for k in VERDICT}
        try:
            return await real(out, kw, **base)
        finally:
            seen.append((before, {k: copy.deepcopy(getattr(out, k)) for k in VERDICT}))
    monkeypatch.setattr(runners, "compare_with_base", compare)
    return seen


# Asserts that the comparison left the candidate's verdict and its record unchanged,
# the comparison is on the record and on disk, and the gate and loop judge refuse the
# candidate as the builder's to fix. Returns: the recorded specialist_checked row.
def _unaffected_and_refused(w: World, build: BuildResult, r, watched, round_no: int = 1):
    before, after = watched[-1]
    assert before == after
    assert (r.outcome, r.blocking, r.classification) == ("failed", True, "application")
    [row] = [x for x in w.rows() if x["event"] == "specialist_checked"
             and x["round"] == round_no and x["revision"] == build.commit_sha]
    assert {k: row[k] for k in VERDICT if k != "assertions"} == \
        {k: v for k, v in before.items() if k != "assertions"}
    assert row["baseline"] == r.baseline == baseline.on_disk(w.run_dir / r.artifacts)
    ok, why = w.hooks.required_results("candidate-a", build.commit_sha)["browser_acceptance"]
    assert ok is False, why
    v = w.judge(build, round_no)
    assert not v.gate_passed and "required_check:browser_acceptance" in v.gate_failures
    assert any("required_check:browser_acceptance" in x for x in v.blocking), v
    return row


# Asserts that the comparison record is bound to the base commit and tree and to this
# candidate revision, made by Haskap with no model request, and that each base copy
# was removed.
def _bound(rec: dict, w: World, build: BuildResult) -> None:
    assert rec["base_revision"] == w.base
    assert rec["base_tree"] == lw.git(w.repo, "rev-parse", f"{w.base}^{{tree}}")
    assert rec["candidate_revision"] == build.commit_sha
    assert (rec["by"], rec["model_requests"]) == (baseline.BY, 0)
    # Each base replay ran on its own fresh copy, removed afterwards.
    for it in rec["items"]:
        assert all(b.get("tree_removed") is True for b in it.get("base") or ()), it
    assert not list((w.tmp / "wt").glob("baseline-*"))


BASE_OK = {"site/index.html": _page("Notes")}


# Provides the browser test environment: requires a browser, uses the execution
# tests' own temporary root, and shortens HASKAP_BROWSER_ASSERT_SECONDS to 0.3.
@pytest.fixture
def site_env(monkeypatch):
    import contextlib

    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    gen = _own_tmp(monkeypatch)
    next(gen)
    monkeypatch.setenv("HASKAP_BROWSER_ASSERT_SECONDS", "0.3")
    try:
        yield
    finally:
        with contextlib.suppress(StopIteration):
            next(gen)


# Checks that A1 failing only on the candidate is introduced and A2 failing on both is
# at baseline, said in one line, and the candidate is still refused.
@pytest.mark.browser
def test_a_failure_only_on_the_candidate_beside_one_the_base_shares(site_env, tmp_path,
                                                                    watched):
    w = World(tmp_path, {"site/index.html": _page("Notes", "0 notes")})
    build = w.candidate("cand-1", {"site/index.html": _page("Notez", "0 notes")})
    [r] = w.check(build)
    by = {i["id"]: i for i in r.baseline["items"]}
    assert (by["A1"]["classification"], by["A2"]["classification"]) == (
        baseline.INTRODUCED, baseline.AT_BASELINE), r.baseline
    assert [b["passed"] for b in by["A1"]["base"]] == [True, True]
    assert baseline.line(r.baseline) == "On the original code: A2 also fails; A1 only on this change"
    _bound(r.baseline, w, build)
    _unaffected_and_refused(w, build, r, watched)


# Checks that a failure the base shares is at baseline and still refuses the
# candidate.
@pytest.mark.browser
def test_a_failure_on_both_is_still_the_candidate_s(site_env, tmp_path, watched):
    w = World(tmp_path, {"site/index.html": _page("Notez")})
    build = w.candidate("cand-1", {"site/index.html": _page("Notez") + "\n<!-- changed -->\n"})
    [r] = w.check(build)
    [it] = r.baseline["items"]
    assert it["classification"] == baseline.AT_BASELINE and baseline.group(it) == baseline.ALSO_FAILS
    assert [b["actual"] for b in it["base"]] == ["Notez", "Notez"]
    assert baseline.line(r.baseline) == "On the original code: A1 also fails"
    _bound(r.baseline, w, build)
    _unaffected_and_refused(w, build, r, watched)


# Checks that a base passing everything the candidate fails does not make the
# candidate pass.
@pytest.mark.browser
def test_the_base_passing_never_stands_in_for_the_candidate(site_env, tmp_path, watched):
    w = World(tmp_path, BASE_OK)
    build = w.candidate("cand-1", {"site/index.html": _page("Notez", "0 notes")})
    [r] = w.check(build)
    assert {i["id"]: [b["passed"] for b in i["base"]] for i in r.baseline["items"]} == {
        "A1": [True, True], "A2": [True, True]}
    assert baseline.line(r.baseline) == "On the original code: A1, A2 only on this change"
    _bound(r.baseline, w, build)
    _unaffected_and_refused(w, build, r, watched)


# Checks that a base whose two replays disagree is classified nondeterministic
# (inconclusive), and the candidate is still refused.
@pytest.mark.browser
def test_a_base_whose_launches_disagree_is_inconclusive(site_env, tmp_path, watched, monkeypatch):
    real = runners.replay

    # Wrapper around the real replay: the second base copy shows another heading.
    def replay(app_dir, artifacts, app, steps, seconds=300, stop=None):
        if Path(artifacts).name == "base-2":
            # Stand-in for a page that differs between launches: this copy shows another heading.
            (Path(app_dir) / "site" / "index.html").write_text(_page("Notez"))
        return real(app_dir, artifacts, app, steps, seconds, stop=stop)
    monkeypatch.setattr(runners, "replay", replay)
    w = World(tmp_path, BASE_OK)
    build = w.candidate("cand-1", {"site/index.html": _page("Notez")})
    [r] = w.check(build)
    [it] = r.baseline["items"]
    assert [b["passed"] for b in it["base"]] == [True, False], it
    assert (it["classification"], baseline.group(it)) == (baseline.NONDETERMINISTIC,
                                                          baseline.INCONCLUSIVE)
    assert baseline.line(r.baseline) == "On the original code: A1 inconclusive"
    _unaffected_and_refused(w, build, r, watched)


# Checks that a base with no site cannot be started, is unavailable with the start
# failure, and the candidate is still refused.
@pytest.mark.browser
def test_a_base_that_cannot_start_is_unavailable(site_env, tmp_path, watched):
    w = World(tmp_path, {"README.md": "No site yet.\n"})
    build = w.candidate("cand-1", {"site/index.html": _page("Notez")})
    [r] = w.check(build)
    [it] = r.baseline["items"]
    assert it["classification"] == baseline.UNAVAILABLE, it
    assert all(b["passed"] is None and b.get("start_failure") for b in it["base"])
    assert baseline.line(r.baseline) == ("On the original code: A1 not compared (the original "
                                         "code could not be started)")
    _bound(r.baseline, w, build)
    _unaffected_and_refused(w, build, r, watched)


# Checks that two candidate revisions in two rounds each get their own comparison
# bound to their commit, and the pages' structured claims about them hold.
@pytest.mark.browser
def test_each_revision_gets_its_own_comparison(site_env, tmp_path, watched):
    w = World(tmp_path, BASE_OK)
    first = w.candidate("cand-1", {"site/index.html": _page("Notez")})
    [r1] = w.check(first, 1)
    second = w.candidate("cand-1", {"site/index.html": _page("Notes", "3 notes")})
    [r2] = w.check(second, 2)
    assert first.commit_sha != second.commit_sha
    assert [(i["id"], i["classification"]) for i in r1.baseline["items"]] == [
        ("A1", baseline.INTRODUCED)]
    assert [(i["id"], i["classification"]) for i in r2.baseline["items"]] == [
        ("A2", baseline.INTRODUCED)]
    for build, r, rnd in ((first, r1, 1), (second, r2, 2)):
        _bound(r.baseline, w, build)
        assert r.artifacts.endswith(f"candidate-a-r{rnd}")
        assert baseline.on_disk(w.run_dir / r.artifacts)["candidate_revision"] == build.commit_sha
    _unaffected_and_refused(w, first, r1, watched[:1], 1)
    _unaffected_and_refused(w, second, r2, watched, 2)
    # The structured claims of its pages hold, round by round (harness.record.claims).
    from harness.record import claims
    from harness.ui import reader, run_graph

    rows = w.rows()
    got = claims.structured(w.run_dir, rows, reader.live_view(w.run_dir),
                            run_graph.build(w.run_dir))
    assert not [x for x in got if "original code" in x], got


# Checks that HASKAP_BASELINE_REPLAY=0 records the comparison as not performed
# (switched off) with its targets, runs no replay, and still refuses the candidate.
@pytest.mark.browser
def test_switched_off_it_is_said_not_performed(site_env, tmp_path, watched, monkeypatch):
    monkeypatch.setenv("HASKAP_BASELINE_REPLAY", "0")
    w = World(tmp_path, BASE_OK)
    build = w.candidate("cand-1", {"site/index.html": _page("Notez")})
    [r] = w.check(build)
    assert (r.baseline["status"], r.baseline["reason"], r.baseline["targets"]) == (
        baseline.NOT_PERFORMED, baseline.DISABLED, ["A1"])
    assert baseline.line(r.baseline) == "On the original code: not compared (switched off)"
    assert not (w.run_dir / r.artifacts / "baseline" / "candidate-2").exists()
    _unaffected_and_refused(w, build, r, watched)


# Returns the processes this test started that still run (sessions, apps, browsers).
def _held(tmp: Path) -> dict:
    return procs.started_here(holding=tmp)


# Checks that a comparison cancelled mid-replay stops at its next step, leaves no
# process or base copy, is recorded as not performed (cancelled) without changing the
# candidate's failure; a resume takes the result up and makes the comparison again
# without changing the origin, and a further resume carries the complete comparison.
@pytest.mark.browser
def test_a_cancelled_comparison_leaves_nothing_running_and_resume_makes_it(
        site_env, tmp_path, watched, monkeypatch):
    real = runners.replay
    took: list[float] = []
    w = World(tmp_path, BASE_OK)
    build = w.candidate("cand-1", {"site/index.html": _page("Notez")})
    state: dict = {}

    # Wrapper around the real replay: on the first base replay it paces the steps
    # and cancels the running check one second in.
    def replay(app_dir, artifacts, app, steps, seconds=300, stop=None):
        if Path(artifacts).name != "base-1" or "task" not in state:
            return real(app_dir, artifacts, app, steps, seconds, stop=stop)
        # The run is stopped while the base's replay waits its recorded pace.
        paced = [dict(s, gap_ms=0 if i == 0 else 4000) for i, s in enumerate(steps)]
        loop, task = state.pop("loop"), state.pop("task")
        threading.Timer(1.0, lambda: loop.call_soon_threadsafe(task.cancel)).start()
        t0 = time.monotonic()
        try:
            return real(app_dir, artifacts, app, paced, seconds, stop=stop)
        finally:
            took.append(time.monotonic() - t0)
    monkeypatch.setattr(runners, "replay", replay)

    # Runs check_candidate with its loop and task recorded for the cancelling wrapper.
    async def main():
        state["loop"] = asyncio.get_running_loop()
        state["task"] = asyncio.current_task()
        await w.hooks.check_candidate(SimpleNamespace(id="T-1", **{
            k: getattr(TICKET, k) for k in ("problem", "definition_of_done",
                                            "acceptance_criteria")}), build, 1)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main())
    # Cut at its next step (the paced replay alone would take 8 s), its session closed.
    assert took and took[0] < 6, took
    assert not _held(tmp_path), _held(tmp_path)
    assert not list((tmp_path / "wt").glob("baseline-*"))
    [row] = [x for x in w.rows() if x["event"] == "specialist_checked"]
    rec = row["baseline"]
    assert (rec["status"], rec["reason"]) == (baseline.NOT_PERFORMED, baseline.CANCELLED)
    assert [(i["id"], i["classification"]) for i in rec["items"]] == [("A1", baseline.NOT_PERFORMED)]
    assert baseline.line(rec) == "On the original code: not compared (cancelled)"
    # The candidate's own result is recorded as it was; still no pass.
    before, after = watched[-1]
    assert before == after and row["outcome"] == "failed" and row["blocking"] is True
    # The stopped run's gate never reads it as a pass.
    assert w.hooks.required_results("candidate-a", build.commit_sha)["browser_acceptance"][0] \
        is not True

    # Resumed: the result is taken up and its comparison is made again, said so.
    origin = w.run_dir
    snap = {p: p.read_bytes() for p in origin.rglob("*") if p.is_file()}
    w2 = World(tmp_path, {}, run_id="run-b24-2", origin=origin, repo=w.repo)

    # Stand-in traced runner: any browser call fails the test.
    async def no_call(**_kw):
        raise AssertionError("no browser call is made: the session is taken up")
    w2.hooks.traced = no_call
    [r2] = w2.check(build)
    assert r2.outcome == "failed" and r2.blocking
    assert r2.baseline["status"] == "performed"
    assert [(i["id"], i["classification"]) for i in r2.baseline["items"]] == [
        ("A1", baseline.INTRODUCED)]
    assert r2.baseline["again"] == {"from_run": origin.name, "why": "it was cancelled"}
    assert baseline.on_disk(w2.run_dir / r2.artifacts) == r2.baseline
    [row2] = [x for x in w2.rows() if x["event"] == "specialist_checked"]
    assert row2["baseline"] == r2.baseline and row2["outcome"] == "failed"
    [took_up] = [x for x in w2.rows() if x["event"] == "resume_take_up"
                 and x.get("check") == "browser_acceptance"]
    assert "its comparison with the original code was made again in this run (it was " \
           "cancelled)" in took_up["detail"]
    assert {p: p.read_bytes() for p in origin.rglob("*") if p.is_file()} == snap
    assert w2.hooks.required_results("candidate-a", build.commit_sha)["browser_acceptance"][0] \
        is False

    # Resumed again: a complete comparison rides with the result, made by no replay.
    calls: list = []
    monkeypatch.setattr(runners, "replay", lambda *a, **k: calls.append(a) or {})
    w3 = World(tmp_path, {}, run_id="run-b24-3", origin=w2.run_dir, repo=w.repo)
    w3.hooks.traced = no_call
    [r3] = w3.check(build)
    assert calls == []
    assert r3.baseline == r2.baseline == baseline.on_disk(w3.run_dir / r3.artifacts)
    for d in ("candidate-2", "base-1", "base-2"):
        assert (w3.run_dir / r3.artifacts / "baseline" / d / "assertions.json").is_file(), d
    [took3] = [x for x in w3.rows() if x["event"] == "resume_take_up"
               and x.get("check") == "browser_acceptance"]
    assert "made again" not in took3["detail"]


# Checks that a result recorded as passed whose comparison replayed the candidate
# failing is not a pass for the gate, and is once the comparison is removed.
def test_a_pass_beside_its_own_comparison_s_candidate_failure_is_no_pass(tmp_path):
    h = Hooks.__new__(Hooks)
    ba = SimpleNamespace(role="browser_acceptance", profile=sf.Spec.profile)
    h.team = SimpleNamespace(specialists=[ba], get=lambda role: ba)
    rec = {"by": baseline.BY, "items": [{"id": "A1", "classification": baseline.INTRODUCED,
                                         "candidate": [{"passed": False}, {"passed": False}],
                                         "base": [{"passed": True}, {"passed": True}]}]}
    r = runners.SpecialistResult(stage="acceptance", role="browser_acceptance", profile="p",
                                 candidate_id="candidate-a", revision="c" * 40, outcome="passed",
                                 authority="blocking", summary="All held.",
                                 assertions=[{"id": "A1", "passed": True}], baseline=rec)
    h.results = {"candidate-a": [r]}
    h.by_revision = {("candidate-a", "c" * 40): [r]}
    h.required_roles = lambda: ["browser_acceptance"]
    ok, why = h.required_results("candidate-a", "c" * 40)["browser_acceptance"]
    assert ok is False and "comparison with the original code" in why
    r.baseline = {}
    assert h.required_results("candidate-a", "c" * 40)["browser_acceptance"][0] is True


# Checks that baseline.line groups each assertion once by what the original code
# showed (with why one was not compared) in under 200 characters, reads an earlier
# record without status as performed, and that a cancelled comparison tells the
# builder nothing.
def test_the_line_says_the_five_in_few_words():
    # Returns a comparison item for `aid` with classification `cls`.
    def it(aid, cls, **kw):
        return {"id": aid, "classification": cls, **kw}
    rec = {"status": "performed", "limit": 3, "not_compared": ["A9"], "items": [
        it("A3", baseline.AT_BASELINE), it("A4", baseline.AT_BASELINE),
        it("A5", baseline.INTRODUCED), it("A6", baseline.NOT_REPRODUCIBLE),
        it("A7", baseline.UNDETERMINED, base=[{"start_failure": "start"}])]}
    line = baseline.line(rec)
    # Each assertion once, grouped by what the original code showed, with why
    # one was not compared; in a line, not a report.
    assert line.startswith("On the original code: ") and len(line) < 200, line
    for said in ("A3, A4 also fail", "A5 only on this change", "A6 inconclusive",
                 "A7 not compared (the original code could not be started)",
                 "A9 not compared (at most 3 per check)"):
        assert said in line, (said, line)
    assert all(line.count(a) == 1 for a in ("A3", "A4", "A5", "A6", "A7", "A9")), line
    assert baseline.line({}) == ""
    # An earlier build's record (no status) reads as performed.
    assert baseline.line({"items": [it("A1", baseline.INTRODUCED)]}) == \
        "On the original code: A1 only on this change"
    # A cancelled comparison tells the builder nothing.
    cut = {"status": baseline.NOT_PERFORMED, "reason": baseline.CANCELLED,
           "items": [it("A1", baseline.NOT_PERFORMED, reason=baseline.CANCELLED, words="w")]}
    r = runners.SpecialistResult(stage="acceptance", role="browser_acceptance", profile="p",
                                 candidate_id="c", revision="c" * 40, outcome="failed",
                                 authority="blocking", summary="s", baseline=cut)
    assert "original code" not in r.brief()
    assert baseline.line(cut) == "On the original code: not compared (cancelled)"


# Checks that no comparison is made when the candidate revision is the base revision.
def test_nothing_is_compared_for_a_check_of_the_original_code_itself(tmp_path):
    art = tmp_path / "run" / "a"
    (art / "replay").mkdir(parents=True)
    got = baseline.compare(
        assertions=[{"id": "A1", "passed": False}],
        answer={"checks": [{"criterion": "AC1", "assertions": ["A1"], "outcome": "checked"}]},
        steps=[{"op": "goto"}], art=art, app_dir=tmp_path, app=None,
        control=lambda: pytest.fail("no base copy"), candidate_revision="b" * 40,
        base_revision="b" * 40, run_dir=tmp_path / "run",
        replay=lambda *a, **k: pytest.fail("no replay"))
    assert got == {} and not (art / "baseline").exists()
