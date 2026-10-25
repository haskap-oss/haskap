# tests/review_gate/test_baseline_replay.py
# Purpose: Checks the replay of a failed browser assertion on the original code
#   (harness.specialists.baseline): its classification, which assertions are targeted,
#   that Haskap replays the recorded steps itself (no model request) on fresh base
#   trees, and that the comparison is kept apart and never changes the candidate's
#   outcome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The builder is told whether the original code fails the same assertion (also
# failing there, introduced by the change, not reproducible, or depending on timing or
# the environment). The real-Chrome cases serve a static page in the browser sandbox
# and need HASKAP_BROWSER_TESTS=required and HASKAP_SANDBOX_TESTS=required.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents.schemas import BrowserCheckOut
from harness.specialists import baseline, replay_agreement, runners
from tests.review_gate import test_browser_selector_fix as sf

BASE_SHA, CAND_SHA = "b" * 40, "c" * 40


# Returns an assert_text assertion row `aid` on h1 with `passed`; `kw` adds fields.
def _a(aid, passed, **kw):
    return {"id": aid, "kind": "assert_text", "selector": "h1", "expected": "Notes",
            "passed": passed, "actual": "x", **kw}


# Returns an acceptance answer tying each criterion to its assertion ids.
def _answer(ties):
    return {"checks": [{"criterion": c, "assertions": ids, "outcome": "checked"}
                       for c, ids in ties.items()]}


# ------------------------------------------------------------------ unit

# Checks baseline.classify for each combination of two candidate and two base replays,
# including a replay without a result (undetermined) and a base that did not start
# (unavailable).
def test_each_class_from_two_candidate_and_two_base_replays():
    F, T = {"passed": False}, {"passed": True}
    assert baseline.classify([F, F], [F, F]) == baseline.AT_BASELINE
    assert baseline.classify([F, F], [T, T]) == baseline.INTRODUCED
    assert baseline.classify([T, T], []) == baseline.NOT_REPRODUCIBLE
    assert baseline.classify([F, T], []) == baseline.NONDETERMINISTIC
    assert baseline.classify([F, F], [T, F]) == baseline.NONDETERMINISTIC
    # No result in a replay: not compared. A base that did not start:
    # unavailable.
    assert baseline.classify([F, {"passed": None}], [F, F]) == baseline.UNDETERMINED
    assert baseline.classify([F, F], [{"passed": None, "start_failure": "build"}] * 2) \
        == baseline.UNAVAILABLE
    assert baseline.classify([F, F], []) == baseline.UNDETERMINED


# Checks that only failed, criterion-tied assertions of the candidate's own session
# (and paced replay failures) are targeted, none when ties are unknown, and that
# HASKAP_BASELINE_REPLAY sets the limit.
def test_only_failed_assertions_tied_to_a_criterion_and_the_candidate_s_are_targeted(monkeypatch):
    rows = [_a("A1", False), _a("A2", True), _a("A3", False, route="checker", unlinked=True),
            _a("A4", False, withdrawn={"reason": "x"}), _a("A5", False),
            _a("A6", False, corrected={"from": "x"}), _a("earlier:run-1:A1", False),
            _a("A7", True, replay={"by": "replay", "passed": False, "paced": True}),
            _a("A8", True, replay={"by": "replay", "passed": False, "paced": False})]
    ties = _answer({"AC1": ["A1", "A2", "A3", "A4", "A6", "A7", "A8", "earlier:run-1:A1"]})
    # A5 is tied to nothing; a paced replay failure (A7) is a failure, an unpaced one is not.
    assert [a["id"] for a in baseline.targets(rows, ties)] == ["A1", "A7"]
    # Unknown ties: nothing is targeted.
    assert baseline.targets(rows, None) == []
    monkeypatch.setenv("HASKAP_BASELINE_REPLAY", "0")
    assert baseline.limit() == 0
    monkeypatch.setenv("HASKAP_BASELINE_REPLAY", "1")
    assert baseline.limit() == 1
    monkeypatch.delenv("HASKAP_BASELINE_REPLAY")
    assert baseline.limit() == baseline.LIMIT


# Returns a replay stand-in that answers `cand2` for the candidate's second replay and
# the next of `base_results` for each base replay, writing assertions.json.
# Side effects: appends (artifacts folder name, tree) of each call to `made`.
def _stub(tmp, base_results, cand2, made):
    seq = iter(base_results)

    # Stand-in replay: records the call, writes and returns the planned result.
    def replay(app_dir, artifacts, app, steps, seconds=300):
        made.append((Path(artifacts).name, Path(app_dir)))
        Path(artifacts).mkdir(parents=True, exist_ok=True)
        got = cand2 if Path(artifacts).name == "candidate-2" else next(seq)
        (Path(artifacts) / "assertions.json").write_text(json.dumps(got.get("assertions", [])))
        return got
    return replay


# Writes a run whose candidate-a round 1 artifacts hold the first replay's results
# (`first`) and the recorded steps. Returns: (run dir, artifacts dir).
def _world(tmp: Path, first: dict[str, bool]):
    run = tmp / "run"
    art = run / "specialists" / "acceptance" / "candidate-a-r1"
    (art / "replay").mkdir(parents=True)
    (art / "replay" / "assertions.json").write_text(json.dumps(
        [{"id": k, "passed": v, "actual": "x"} for k, v in first.items()]))
    (art / "steps.json").write_text(json.dumps([{"op": "goto", "path": "/"}]))
    return run, art


# Checks that compare classifies the targets, lists those beyond the limit as not
# compared, records no model request and both revisions, replays each base on a fresh
# tree it removes afterwards, keeps its files under baseline/, and words each result.
def test_the_comparison_is_recorded_apart_and_costs_no_model_request(tmp_path):
    run, art = _world(tmp_path, {"A1": False, "A2": False, "A3": True})
    trees: list[Path] = []

    # Makes and records a fresh base tree directory.
    def control():
        t = tmp_path / f"base-tree-{len(trees)}"
        t.mkdir()
        trees.append(t)
        return t
    made: list = []
    # Returns a base replay result where A1 passes when `ok` and A2 fails.
    def res(ok):
        return {"assertions": [{"id": "A1", "passed": ok, "actual": "Notez"},
                               {"id": "A2", "passed": False, "actual": "-"}]}
    rec = baseline.compare(
        assertions=[_a("A1", False), _a("A2", False), _a("A3", False)],
        answer=_answer({"AC1": ["A1", "A2", "A3"]}), steps=[{"op": "goto", "path": "/"}],
        art=art, app_dir=tmp_path / "cand", app=None, control=control,
        candidate_revision=CAND_SHA, base_revision=BASE_SHA, run_dir=run,
        replay=_stub(tmp_path, [res(True), res(True)],
                     {"assertions": [{"id": "A1", "passed": False}, {"id": "A2", "passed": False},
                                     {"id": "A3", "passed": False}]}, made), most=2)
    by = {i["id"]: i for i in rec["items"]}
    assert by["A1"]["classification"] == baseline.INTRODUCED
    assert by["A2"]["classification"] == baseline.AT_BASELINE
    # Beyond the limit: said, not compared.
    assert rec["not_compared"] == ["A3"] and rec["limit"] == 2
    assert (rec["by"], rec["model_requests"]) == (baseline.BY, 0)
    assert (rec["candidate_revision"], rec["base_revision"]) == (CAND_SHA, BASE_SHA)
    assert rec["artifacts"] == "specialists/acceptance/candidate-a-r1/baseline"
    # Each base replay ran on a fresh tree of the base, removed afterwards.
    assert [m[0] for m in made] == ["candidate-2", "base-1", "base-2"]
    assert [m[1] for m in made[1:]] == trees and not any(t.exists() for t in trees)
    # Its files: under baseline/, never a replay the candidate's result reads.
    assert baseline.on_disk(art) == rec
    assert set(replay_agreement.on_disk(art)) == {"replay"}
    assert "A1 passes on the original revision bbbbbbbbbbbb and fails on the change: " \
        "introduced by the change" in baseline.words(rec)
    assert "A2 also fails on the original revision bbbbbbbbbbbb (found '-' there): the change " \
        "did not introduce it, and the candidate still fails it" in baseline.words(rec)


# Checks that no base replay runs when the candidate's own replays settle the
# classification, and that without a base tree the item is unavailable, with words.
def test_the_base_is_not_asked_when_the_candidate_s_replays_settle_it(tmp_path):
    run, art = _world(tmp_path, {"A1": True, "A2": False})
    made: list = []
    rec = baseline.compare(
        assertions=[_a("A1", False), _a("A2", False)], answer=_answer({"AC1": ["A1", "A2"]}),
        steps=[{"op": "goto"}], art=art, app_dir=tmp_path, app=None,
        control=lambda: pytest.fail("the base was asked"), candidate_revision=CAND_SHA,
        base_revision=BASE_SHA, run_dir=run,
        replay=_stub(tmp_path, [], {"assertions": [{"id": "A1", "passed": True},
                                                   {"id": "A2", "passed": True}]}, made))
    assert [(i["id"], i["classification"]) for i in rec["items"]] == [
        ("A1", baseline.NOT_REPRODUCIBLE), ("A2", baseline.NONDETERMINISTIC)]
    assert [m[0] for m in made] == ["candidate-2"]
    # No base tree: not compared, and said so.
    run2, art2 = _world(tmp_path / "x", {"A1": False})
    rec = baseline.compare(
        assertions=[_a("A1", False)], answer=_answer({"AC1": ["A1"]}), steps=[{"op": "goto"}],
        art=art2, app_dir=tmp_path, app=None, control=lambda: None,
        candidate_revision=CAND_SHA, base_revision=BASE_SHA, run_dir=run2,
        replay=_stub(tmp_path, [], {"assertions": [{"id": "A1", "passed": False}]}, []))
    [it] = rec["items"]
    assert it["classification"] == baseline.UNAVAILABLE
    assert it["words"] == "A1 was not compared: the original revision could not be started here"


# Checks that a comparison leaves the candidate's outcome, blocking, classification,
# summary and evidence unchanged, is told to the builder as information, and is not
# made for a pass or a result with nothing tied.
def test_a_baseline_failure_never_changes_the_candidate_s_outcome(tmp_path, monkeypatch):
    run, _art = _world(tmp_path, {"A1": False})
    r = runners.SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="p", candidate_id="candidate-a",
        revision=CAND_SHA, outcome="failed", authority="blocking", summary="1 of 1 failed.",
        blocking=True, reproduced=True, assertions=[_a("A1", False)],
        answer=_answer({"AC1": ["A1"]}), artifacts="specialists/acceptance/candidate-a-r1",
        classification="application", evidence=["e"])
    calls = []

    # Stand-in replay: records the call; A1 fails with 'Notez'.
    def stub(app_dir, artifacts, app, steps, seconds=300):
        calls.append(Path(artifacts).name)
        return {"assertions": [{"id": "A1", "passed": False, "actual": "Notez"}]}
    monkeypatch.setattr(runners, "replay", stub)
    runners._compare_with_base(r, {"run_dir": run, "app_dir": tmp_path, "app": None,
                                   "control": lambda: tmp_path / "t"}, BASE_SHA)
    assert r.baseline["items"][0]["classification"] == baseline.AT_BASELINE
    assert (r.outcome, r.blocking, r.classification, r.summary, r.evidence) == (
        "failed", True, "application", "1 of 1 failed.", ["e"])
    # The builder is told, as information.
    assert "- compared with the original code: A1 also fails on the original revision " \
        "bbbbbbbbbbbb (found 'Notez' there): the change did not introduce it, and the " \
        "candidate still fails it" in r.brief()
    # A pass, or a result with nothing tied, is never compared.
    for outcome, answer in (("passed", _answer({"AC1": ["A1"]})), ("failed", None)):
        r2 = runners.SpecialistResult(**{**r.record(), "baseline": {}, "outcome": outcome,
                                         "answer": answer})
        runners._compare_with_base(r2, {"run_dir": run, "app_dir": tmp_path, "app": None,
                                        "control": None}, BASE_SHA)
        assert r2.baseline == {}, outcome
    assert calls == ["candidate-2", "base-1", "base-2"]


# Checks that the engine records the comparison on specialist_checked and the live
# view shows it beside the unchanged failed outcome.
def test_the_engine_records_it_and_the_review_shows_it(tmp_path):
    from harness.record.audit import AuditLog
    from harness.specialists.engine import Hooks
    from harness.ui import reader

    run = tmp_path / "runs" / "run-1"
    run.mkdir(parents=True)
    from tests.support import audit_fixture as af

    h = Hooks.__new__(Hooks)
    h.audit = AuditLog(run.parent, run.name)
    h.audit.record(af.run_start())
    rec = {"by": baseline.BY, "model_requests": 0, "candidate_revision": CAND_SHA,
           "base_revision": BASE_SHA, "items": [{"id": "A1", "classification": baseline.INTRODUCED,
                                                 "words": "w"}]}
    r = runners.SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="p", candidate_id="candidate-a",
        revision=CAND_SHA, outcome="failed", authority="blocking", summary="s",
        assertions=[_a("A1", False)], baseline=rec)
    h._record("T-1", 1, r)
    [row] = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()
             if '"specialist_checked"' in x]
    assert row["baseline"] == rec and row["outcome"] == "failed"
    view = reader._live_view(run)
    [sp] = view["specialists"]
    assert sp["baseline"] == rec and sp["outcome"] == "failed"


# ------------------------------------------------------------------ real Chrome

# Returns a static HTML page with heading `h1` and a "2 notes" paragraph.
def _page(h1: str) -> str:
    return f"<!doctype html><html><body><h1>{h1}</h1><p id='n'>2 notes</p></body></html>"


# Writes the page into `where`/site. Returns: where.
def _tree(where: Path, h1: str) -> Path:
    (where / "site").mkdir(parents=True)
    (where / "site" / "index.html").write_text(_page(h1))
    return where


STEPS = [{"op": "goto", "path": "/"},
         {"op": "assert_text", "selector": "h1", "text": "Notes"},          # A1, AC1
         {"op": "assert_text", "selector": "#n", "text": "2 notes"}]        # A2, AC2


# Runs the real browser acceptance on a candidate tree with heading `cand_h1`, the
# acceptance agent replaced by fixed steps; control() makes base trees with the
# headings in `base_h1s` in turn. Returns: (result, run dir, base trees made).
def _run(tmp: Path, cand_h1: str, base_h1s: list[str], monkeypatch):
    from harness.specialists import launch

    tree = _tree(tmp / "candidate", cand_h1)
    app = launch.resolve(tree, {"services": [{"name": "site", "runtime": "static",
                                              "working_directory": "site",
                                              "readiness_path": "/index.html"}],
                                "open_path": "/"})
    made = []

    # Makes the next base tree and records it.
    def control():
        t = _tree(tmp / f"base-{len(made)}", base_h1s[len(made) % len(base_h1s)])
        made.append(t)
        return t
    checks = [BrowserCheckOut(criterion="AC1", assertions=["A1"], outcome="checked"),
              BrowserCheckOut(criterion="AC2", assertions=["A2"], outcome="checked")]
    run_dir = tmp / "run"
    r = asyncio.run(runners.browser_acceptance(
        traced=sf._agent(checks, steps=STEPS), ticket=sf._ticket("The heading says Notes.",
                                                                  "The count is shown."),
        candidate_id="candidate-a", revision=CAND_SHA, app_dir=tree, run_dir=run_dir,
        specialist=sf.Spec, app=app, config=None, config_path=None, round_no=1,
        control=control, base_revision=BASE_SHA))
    return r, run_dir, made


# Checks in real Chrome that a heading the change broke is classified introduced, the
# candidate still fails, the replays are kept under baseline/ and the base trees are
# removed.
@pytest.mark.browser
def test_real_chrome_a_failure_the_change_introduced(site_env, tmp_path, monkeypatch):
    r, run_dir, made = _run(tmp_path, "Notez", ["Notes"], monkeypatch)
    # The candidate's own result: failed, reproduced, the builder's.
    assert (r.outcome, r.blocking, r.classification) == ("failed", True, "application")
    [it] = r.baseline["items"]
    assert (it["id"], it["classification"]) == ("A1", baseline.INTRODUCED), it
    assert [c["passed"] for c in it["candidate"]] == [False, False]
    assert [b["passed"] for b in it["base"]] == [True, True]
    art = run_dir / r.artifacts
    for d in ("candidate-2", "base-1", "base-2"):
        assert (art / "baseline" / d / "assertions.json").is_file(), d
    assert len(made) == 2 and not any(t.exists() for t in made)
    # Kept apart: the candidate's replays are only its own.
    assert "baseline" not in replay_agreement.on_disk(art)
    assert "A1 passes on the original revision" in r.brief()


# Checks in real Chrome that an assertion failing on the base too is at_baseline and
# still fails the candidate.
@pytest.mark.browser
def test_real_chrome_an_always_failing_assertion_still_fails_the_candidate(
        site_env, tmp_path, monkeypatch):
    r, _run_dir, _made = _run(tmp_path, "Notez", ["Notez"], monkeypatch)
    [it] = r.baseline["items"]
    assert it["classification"] == baseline.AT_BASELINE and \
        [b["actual"] for b in it["base"]] == ["Notez", "Notez"], it
    # A failure the original code shares is still the candidate's failure.
    assert (r.outcome, r.blocking) == ("failed", True)
    assert "also fails on the original revision bbbbbbbbbbbb (found 'Notez' there)" in it["words"]


# Checks in real Chrome that a base whose two launches differ is classified
# nondeterministic and the candidate still fails.
@pytest.mark.browser
def test_real_chrome_a_base_whose_launches_differ_is_said_to_depend_on_them(
        site_env, tmp_path, monkeypatch):
    r, _run_dir, made = _run(tmp_path, "Notez", ["Notes", "Notez"], monkeypatch)
    [it] = r.baseline["items"]
    assert it["classification"] == baseline.NONDETERMINISTIC, it
    assert [b["passed"] for b in it["base"]] == [True, False] and len(made) == 2
    assert "depends on timing or the environment" in it["words"]
    assert (r.outcome, r.blocking) == ("failed", True)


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
