# tests/review_gate/test_replay_agreement.py
# Purpose: Checks that Haskap's replay of a browser session is compared with the
#   session on every assertion, not only on the session's failures
#   (harness.specialists.replay_agreement): a replay failing what the session passed
#   is a disagreement, never a pass; a failure at the session's recorded pace is the
#   builder's; an unpaced disagreement is the checker's; and the run's words and
#   records agree.
# Used by: pytest (scripts/run_tests.py collects it); PAUSE, TWO_NOTES, the racy
#   fixture and _check are imported by tests/review_gate/test_approval_adversarial.py.
#
# The real-Chrome cases serve a synthetic page with a save race in the browser
# sandbox; the acceptance agent is replaced by its steps (with pauses) and its
# correction turn by a scripted answer. They need HASKAP_BROWSER_TESTS=required and
# HASKAP_SANDBOX_TESTS=required.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.specialists import replay_agreement, runners
from tests.review_gate import test_selector_takeup as tk


# Returns an assert_count assertion row `aid` on li that passed or found 2 instead
# of 3; `kw` adds fields.
def _a(aid, passed, **kw):
    return {"id": aid, "kind": "assert_count", "selector": "li", "passed": passed,
            "expected": 3, "actual": 3 if passed else 2, **kw}


# Returns a browser acceptance SpecialistResult for candidate-a in round 7 with
# `assertions`, `outcome` and `summary`.
def _result(assertions, outcome="passed", summary="All 3 assertions held."):
    return runners.SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="p", candidate_id="candidate-a",
        revision="1" * 40, outcome=outcome, authority="blocking", summary=summary,
        assertions=assertions, artifacts="specialists/acceptance/candidate-a-r7",
        label="Browser acceptance")


# ------------------------------------------------------------------ the words

# Checks that note() marks assertions the replay failed or did not report, and that
# apply() makes an unpaced disagreement incomplete and the checker's, with the summary
# and evidence saying so.
def test_a_replay_failing_what_the_session_passed_is_a_disagreement_never_a_pass():
    rows = [_a("A1", True), _a("A2", True), _a("A3", True)]
    marked = replay_agreement.note(rows, {"assertions": [_a("A1", True), _a("A2", False)]},
                                   by="corrected")
    # A2 failed in the replay, A3 has no result there: both said, neither held.
    assert marked == ["A2", "A3"]
    assert rows[1]["replay"] == {"by": "corrected", "passed": False, "paced": False, "actual": "2"}
    assert rows[2]["replay"] == {"by": "corrected", "passed": None, "paced": False}
    # A replay of a session whose steps record no pace: incomplete, the checker's.
    r = replay_agreement.apply(_result(rows))
    assert (r.outcome, r.blocking, r.classification) == ("incomplete", False,
                                                         replay_agreement.UNPACED_CLASSIFICATION)
    assert "All 3 assertions held" not in r.summary
    assert r.summary.startswith("1 of 3 assertions held in the model's session and in Haskap's "
                                "replay; 2 held in the model's session only (A2, A3): Haskap's "
                                "replay of the same steps without the model failed A2 and "
                                "recorded no result for A3; the steps were replayed without the "
                                "session's pacing (the session recorded none). The two disagree, "
                                "so this is not a pass."), r.summary
    assert any(e.startswith("assertion A2 (assert_count li) held in the model's session; in the "
                            "replay with the corrected selectors by Haskap") and "found '2'" in e
               for e in r.evidence), r.evidence


# Checks that "failed the same way" is said only when the replay failed exactly the
# session's failures; otherwise the extra failure is said once, and a replay that did
# not start, or a corrected assertion, compares nothing.
def test_failed_the_same_way_only_when_it_did():
    same = [_a("A1", True), _a("A2", False)]
    replay_agreement.note(same, {"assertions": [_a("A1", True), _a("A2", False)]}, by="replay")
    assert replay_agreement.same_way_words(same) == replay_agreement.SAME_WAY
    more = [_a("A1", True), _a("A2", False)]
    replay_agreement.note(more, {"assertions": [_a("A1", False), _a("A2", False)]}, by="replay")
    said = replay_agreement.same_way_words(more)
    assert "failed the same way" not in said
    assert said == ("replaying the recorded steps without the model reproduced its failures, and "
                    "it also failed A1, which held in the model's session; the steps were "
                    "replayed without the session's pacing (the session recorded none)")
    # A failed result keeps its standing and says the disagreement too.
    r = replay_agreement.apply(_result(more, "failed", "1 of 2 assertions failed; " + said + "."))
    assert r.outcome == "failed" and r.summary.count("which held in the model's session") == 1
    r = replay_agreement.apply(_result([_a("A1", True, replay={"by": "replay", "passed": False}),
                                        _a("A2", False)], "failed", "1 of 2 assertions failed."))
    assert r.summary.endswith("Haskap's replay without the model failed A1, which held in the "
                              "model's session; the steps were replayed without the session's "
                              "pacing (the session recorded none): a disagreement, not counted "
                              "as held."), r.summary
    # A replay that did not start compares nothing, and a corrected assertion is
    # its corrected replay's, not the first replay's.
    rows = [_a("A1", True), _a("A2", True, corrected={"from": "x"})]
    assert replay_agreement.note(rows, {"start_failure": {"phase": "start"}}, by="replay") == []
    assert replay_agreement.note(rows, {"assertions": [_a("A1", True), _a("A2", False)]},
                                 by="replay") == []


PACED = {"applied": True, "cap_s": 5.0, "steps": 3, "waited_s": 2.0}


# Checks the recorded pace (capped waits, only when every step has one) and that a
# replay failure at that pace makes the result failed and blocking, said so.
def test_a_failure_at_the_recorded_pace_is_a_failure_for_the_builder():
    # The pause before each step, capped, only when the session recorded them all.
    waits, p = replay_agreement.pace([{"gap_ms": 0}, {"gap_ms": 1200}, {"gap_ms": 60000}])
    assert waits == [0.0, 1.2, replay_agreement.PACE_CAP_S] and p["applied"] and p["cap_s"] == 5.0
    waits, p = replay_agreement.pace([{"gap_ms": 10}, {"op": "goto"}])
    assert waits == [0.0, 0.0] and p == {"applied": False, "why": replay_agreement.UNPACED}
    rows = [_a("A1", True), _a("A2", True)]
    replay_agreement.note(rows, {"assertions": [_a("A1", True), _a("A2", False)], "pacing": PACED},
                          by="replay")
    r = replay_agreement.apply(_result(rows, summary="All 2 assertions held."))
    assert (r.outcome, r.blocking, r.classification) == ("failed", True,
                                                         replay_agreement.CLASSIFICATION)
    assert ("Haskap's replay of the same steps without the model at the session's recorded pace "
            "failed A2. A failure at the session's recorded pace is a failure.") in r.summary
    assert "pacing (recorded before" not in r.summary
    assert replay_agreement.pacing_words({"assertions": [{}], "pacing": PACED}) == (
        "Haskap's replay, without the model, waited the session's recorded pause before each "
        "step (each capped at 5 s; 2 s in all)")


# Checks that the loop judge routes an unpaced disagreement to the checker and a paced
# one to the builder.
def test_only_an_unpaced_disagreement_goes_back_to_the_checker():
    from harness.loop import judge

    # Returns whether the judge puts the browser acceptance check on the checker's side.
    def routed(r):
        return judge.checker_side("required_check:browser_acceptance",
                                  SimpleNamespace(results={"candidate-a": [r]}), "candidate-a")
    for pacing, checker in ((None, True), (PACED, False)):
        rows = [_a("A1", True)]
        replay_agreement.note(rows, {"assertions": [_a("A1", False)],
                                     **({"pacing": pacing} if pacing else {})}, by="replay")
        assert routed(replay_agreement.apply(_result(rows))) is checker, pacing


# ------------------------------------------------- the records (synthetic run)

# Writes a synthetic run whose round-7 browser result records `session` and whose
# artifacts hold `replays`, ending with `status`. Returns: the run directory.
def _run(tmp: Path, *, session, replays, outcome="passed", summary="All 3 assertions held.",
         evidence=(), status="awaiting_approval"):
    run = tmp / "run-x"
    art = run / "specialists" / "acceptance" / "candidate-a-r7"
    art.mkdir(parents=True)
    for d, rows in replays.items():
        (art / d).mkdir()
        (art / d / "assertions.json").write_text(json.dumps(rows))
    rows = [{"event": "specialist_checked", "ticket_id": "T-1", "round": 7, "stage": "acceptance",
             "role": "browser_acceptance", "profile": "p", "revision": "1" * 40,
             "outcome": outcome, "authority": "blocking", "blocking": False, "summary": summary,
             "candidate_id": "candidate-a", "assertions": session, "evidence": list(evidence),
             "artifacts": "specialists/acceptance/candidate-a-r7"},
            {"event": "gate", "round": 7, "failures": ["human_approval"]},
            {"event": "ticket_outcome", "status": status}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# Checks that truthful.replay_claims reports a recorded pass and a "failed the same way"
# that the run's replays do not back, and the outcome resting on them; and reports
# nothing when the replay agreed or the words are this version's.
def test_the_truthfulness_check_reads_the_replays_the_run_made(tmp_path):
    from harness.record import truthful

    # As run-ad9032b3f75c recorded it: A2 corrected and held, A3 failed in
    # every replay and is recorded as held.
    session = [_a("A1", True), _a("A2", True, corrected={"from": "x"}), _a("A3", True)]
    replays = {"replay": [_a("A1", True), _a("A2", False), _a("A3", False)],
               "corrected": [_a("A1", True), _a("A2", True), _a("A3", False)]}
    run = _run(tmp_path / "a", session=session, replays=replays,
               evidence=[replay_agreement.SAME_WAY])
    said = truthful.replay_claims(run)
    assert said == [
        ("browser acceptance (row 0, round 7, candidate-a): recorded passed; Haskap's replay "
         "without the model did not pass A3, which held in the model's session"),
        ("browser acceptance (row 0, round 7, candidate-a): says the replay \"failed the same "
         "way\"; it also failed A3, which held in the model's session"),
        ("outcome: 'awaiting approval' rests on a browser acceptance pass that Haskap's own "
         "replay did not confirm")], said
    # In the whole check too.
    assert all(x in truthful.unbacked(run, view={"running": False}, graph={}) for x in said)
    # As earlier live runs recorded it: the replay failed exactly what the session did.
    session = [_a("A1", True), _a("A2", False), _a("A3", True)]
    run = _run(tmp_path / "b", session=session, outcome="failed", status="escalated_gate",
               summary="1 of 3 assertions failed; " + replay_agreement.SAME_WAY + ".",
               replays={"replay": [_a("A1", True), _a("A2", False), _a("A3", True)]})
    assert truthful.replay_claims(run) == []
    # Said as this version says it: nothing unbacked.
    rows = [_a("A1", True), _a("A2", True, corrected={"from": "x"}), _a("A3", True)]
    for src, got in replays.items():
        replay_agreement.note(rows, {"assertions": got}, by=src)
    r = replay_agreement.apply(_result(rows))
    run = _run(tmp_path / "c", session=r.assertions, replays=replays, outcome=r.outcome,
               summary=r.summary, evidence=r.evidence, status="escalated_gate")
    assert truthful.replay_claims(run) == []


# Checks that a pass taken up from the origin whose corrected replay failed A2 becomes
# incomplete for the gate and is recorded as such in the take-up and the result.
def test_a_pass_taken_up_from_the_run_being_resumed_is_compared_with_its_replays(tmp_path):
    origin = tk._origin(tmp_path, [_a("A1", True), _a("A2", True)])
    rows = [json.loads(x) for x in (origin / "audit.jsonl").read_text().splitlines()]
    rows[-1].update(outcome="passed", blocking=False, summary="All 2 assertions held.")
    (origin / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    art = origin / "specialists" / "acceptance" / "candidate-a-r7" / "corrected"
    art.mkdir()
    (art / "assertions.json").write_text(json.dumps([_a("A1", True), _a("A2", False)]))
    h, audit = tk._hooks(tmp_path, origin)
    [r] = asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), tk._build(tmp_path), 7))
    assert (r.outcome, r.classification) == ("incomplete",
                                             replay_agreement.UNPACED_CLASSIFICATION)
    # The gate's input: not a pass (None: could not complete).
    ok, why = h.required_results("candidate-a-b7", revision=tk.REV)["browser_acceptance"]
    assert ok is None and "held in the model's session only (A2)" in why, why
    out = [json.loads(x) for x in audit.path.read_text().splitlines()]
    [took] = [x for x in out if x["event"] == "resume_take_up" and x.get("check") == "browser_acceptance"]
    assert took["outcome"] == "incomplete"
    assert ("Haskap's replay without the model failed A2, which held in the model's session; the "
            "steps were replayed without the session's pacing (the session recorded none); it "
            "was recorded as passed (its outcome now: incomplete)") in took["detail"], took["detail"]
    [rec] = [x for x in out if x["event"] == "specialist_checked"]
    assert rec["outcome"] == "incomplete" and rec["assertions"][1]["replay"]["passed"] is False


# ------------------------------------------------------- real Chrome stand-in

# Saving takes a moment; the save clears the box and enables Add again. A note
# typed during a save is cleared by it, which an unpaced replay runs into.
PAGE = """<!doctype html><html><body>
<form id="f"><input id="note" placeholder="Write a note" required>
<button id="add">Add</button></form>
<ul id="list"></ul>
<script>
document.getElementById('f').addEventListener('submit', (e) => {
  e.preventDefault();
  const input = document.getElementById('note'), add = document.getElementById('add');
  const text = input.value;
  add.disabled = true;
  setTimeout(() => {
    const li = document.createElement('li'); li.textContent = text;
    document.getElementById('list').appendChild(li);
    input.value = ''; add.disabled = false;
  }, 400);
});
</script>
</body></html>"""

PAUSE = {"pause": 1.0}           # the model's own pace: not a recorded step
TWO_NOTES = [{"op": "goto", "path": "/"},
             {"op": "fill", "selector": "#note", "text": "Alpha"},
             {"op": "click", "selector": "#add"}, PAUSE,
             {"op": "fill", "selector": "#note", "text": "Beta"},
             {"op": "click", "selector": "#add"}, PAUSE,
             {"op": "assert_count", "selector": "li", "count": 2}]                 # A1


# Provides (candidate tree, resolved launch record) for the racy PAGE served as a
# static site; requires a browser, uses the execution tests' own temporary root, and
# shortens HASKAP_BROWSER_ASSERT_SECONDS to 0.3.
@pytest.fixture
def racy(tmp_path, monkeypatch):
    import contextlib

    from harness.specialists import launch
    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    gen = _own_tmp(monkeypatch)
    next(gen)
    monkeypatch.setenv("HASKAP_BROWSER_ASSERT_SECONDS", "0.3")
    tree = tmp_path / "candidate"
    (tree / "site").mkdir(parents=True)
    (tree / "site" / "index.html").write_text(PAGE)
    rec = launch.resolve(tree, {"services": [{"name": "site", "runtime": "static",
                                              "working_directory": "site",
                                              "readiness_path": "/index.html"}], "open_path": "/"})
    try:
        yield tree, rec
    finally:
        with contextlib.suppress(StopIteration):
            next(gen)


# Returns a stand-in acceptance agent that runs `steps` through the real browser
# executor, sleeping at each PAUSE, and answers `corrections` in its correction turn.
# Inputs: legacy strips gap_ms from the recorded steps (no recorded pace).
def _agent(steps, corrections=(), legacy=False):
    # Stand-in traced call: answers the correction turn or runs the session.
    async def traced(**kw):
        from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction
        from harness.agents.schemas import (
            BrowserAcceptanceOut,
            BrowserCorrectionItemOut,
            BrowserCorrectionOut,
        )

        if kw["response_schema"] is BrowserCorrectionOut:
            return BrowserCorrectionOut(
                corrections=[BrowserCorrectionItemOut(**c) for c in corrections]), None
        b = kw["browser"]
        ex = BrowserExecutor(b["app_dir"], b["artifacts"], b["app"], b["seconds"], b["viewport"])
        try:
            for step in steps:
                if step is PAUSE:
                    await asyncio.sleep(PAUSE["pause"])
                else:
                    ex(HaskapBrowserAction(**step))
        finally:
            ex.close()
        if legacy:
            f = Path(b["artifacts"]) / "steps.json"
            f.write_text(json.dumps([{k: v for k, v in st.items() if k != "gap_ms"}
                                     for st in json.loads(f.read_text())]))
        return BrowserAcceptanceOut(checks=[]), None
    return traced


# Runs the real browser acceptance through test_browser_selector_fix._check.
# Returns: (result, run dir).
def _check(tmp, tree, app, traced):
    from tests.review_gate import test_browser_selector_fix as sf

    return sf._check(tmp, tree, app, traced)


WRONG = "button[aria-label='Save note']"
FIX = [{"assertion": "A2", "selector": "#add", "reason": "the button is named Add"}]


# Returns the assertions of replay folder `d` of result `r`, by id.
def _replayed(run_dir, r, d):
    return {a["id"]: a for a in json.loads((run_dir / r.artifacts / d / "assertions.json")
                                           .read_text())}


# Checks in real Chrome that the session records its pauses, every replay waits them
# and holds A1 so the check passes, while the same steps back to back fail A1.
@pytest.mark.browser
def test_real_chrome_the_replay_at_the_session_s_pace_holds_where_back_to_back_failed(
        racy, tmp_path):
    tree, app = racy
    steps = [*TWO_NOTES, {"op": "assert_visible", "selector": WRONG}]                # A2
    r, run_dir = _check(tmp_path, tree, app, _agent(steps, FIX))
    # The session kept the pause before each step (about a second after each Add).
    rec = json.loads((run_dir / r.artifacts / "steps.json").read_text())
    assert [st["op"] for st in rec if st["gap_ms"] >= 900] == ["fill", "assert_count"], rec
    # Every replay waited them (capped), said so, and held A1 as the session did.
    for d in ("replay", "corrected"):
        assert _replayed(run_dir, r, d)["A1"]["passed"], d
        paced = json.loads((run_dir / r.artifacts / d / "pacing.json").read_text())
        assert paced["applied"] and paced["cap_s"] == replay_agreement.PACE_CAP_S, paced
    assert r.outcome == "passed" and r.summary.startswith("All 2 assertions held."), r.summary
    assert any("waited the session's recorded pause before each step" in e for e in r.evidence)
    # The same steps back to back (as before the pace was kept): the second
    # note is cleared by the first save, and A1 fails.
    flat = [{k: v for k, v in st.items() if k != "gap_ms"} for st in rec]
    got = runners.replay(tree, tmp_path / "flat", app, flat)
    assert got["pacing"]["applied"] is False
    [a1] = [a for a in got["assertions"] if a["id"] == "A1"]
    assert not a1["passed"] and a1["actual"] == 1, a1


# Checks in real Chrome that a session without recorded pace, whose replays fail A1,
# is incomplete and the checker's, never a pass or "failed the same way".
@pytest.mark.browser
def test_real_chrome_a_session_whose_steps_record_no_pace(racy, tmp_path):
    from harness.loop import judge

    tree, app = racy
    steps = [*TWO_NOTES, {"op": "assert_visible", "selector": WRONG}]
    r, run_dir = _check(tmp_path, tree, app, _agent(steps, FIX, legacy=True))
    by = {a["id"]: a for a in r.assertions}
    assert by["A1"]["passed"] and by["A2"]["passed"] and r.corrections[0]["result"] == "passed"
    for d in ("replay", "corrected"):
        assert not _replayed(run_dir, r, d)["A1"]["passed"], d
    assert by["A1"]["replay"] == {"by": "replay", "passed": False, "paced": False, "actual": "1"}
    # Never "held", never a pass, never "failed the same way"; the checker's.
    assert (r.outcome, r.blocking, r.classification) == (
        "incomplete", False, replay_agreement.UNPACED_CLASSIFICATION)
    assert "All 2 assertions held" not in r.summary
    assert "held in the model's session only (A1)" in r.summary, r.summary
    assert "the steps were replayed without the session's pacing (the session recorded " \
        "none)" in r.summary, r.summary
    assert replay_agreement.SAME_WAY not in r.evidence, r.evidence
    assert any("reproduced its failures, and it also failed A1" in e for e in r.evidence)
    assert judge.checker_side("required_check:browser_acceptance",
                              SimpleNamespace(results={"candidate-a": [r]}), "candidate-a")


# Checks in real Chrome that a session whose assertions held is replayed and passes,
# and without recorded pace its failing replay makes it incomplete.
@pytest.mark.browser
def test_real_chrome_a_session_whose_assertions_all_held_is_replayed(racy, tmp_path):
    tree, app = racy
    r, run_dir = _check(tmp_path, tree, app, _agent(TWO_NOTES))
    assert _replayed(run_dir, r, "replay")["A1"]["passed"]
    assert r.outcome == "passed" and r.summary == (
        "The one assertion held. Haskap's replay of the same steps, without the model, held them "
        "too."), r.summary
    # The same, recorded before the pace was kept: its replay fails A1, so it is not a pass.
    r, run_dir = _check(tmp_path / "legacy", tree, app, _agent(TWO_NOTES, legacy=True))
    assert not _replayed(run_dir, r, "replay")["A1"]["passed"]
    assert (r.outcome, r.classification) == ("incomplete",
                                             replay_agreement.UNPACED_CLASSIFICATION), r.summary


# Checks in real Chrome that a behaviour failure the replay reproduces says "failed
# the same way", and without recorded pace says the replay also failed A1.
@pytest.mark.browser
def test_real_chrome_a_behaviour_failure_with_more_failing_in_the_replay(racy, tmp_path):
    tree, app = racy
    steps = [*TWO_NOTES, {"op": "assert_text", "selector": "#list", "text": "Gamma"}]  # A2
    r, _run = _check(tmp_path, tree, app, _agent(steps))
    assert r.outcome == "failed" and r.blocking and r.classification == "application"
    assert r.summary == ("1 of 2 assertions failed; replaying the recorded steps without the "
                         "model failed the same way."), r.summary
    r, _run = _check(tmp_path / "legacy", tree, app, _agent(steps, legacy=True))
    assert r.outcome == "failed" and r.blocking and r.classification == "application"
    assert "failed the same way" not in r.summary, r.summary
    assert ("1 of 2 assertions failed; replaying the recorded steps without the model reproduced "
            "its failures, and it also failed A1, which held in the model's session; the steps "
            "were replayed without the session's pacing (the session recorded none).") \
        in r.summary, r.summary


# ------------------------------------- the correction turn of a recorded session

# Returns a recorded result taken up for its correction turn (A6 and A26 matched
# nothing, A1 held) and its run directory, with the steps and `on_disk` replays.
def _recorded(tmp: Path, on_disk: dict | None = None):
    from tests.review_gate import test_correction_turn_takeup as ct

    run = tmp / "run"
    art = run / "specialists" / "acceptance" / "candidate-a-r7"
    art.mkdir(parents=True)
    (art / "steps.json").write_text(json.dumps(
        [{"n": 1, "op": "goto", "path": "/"},
         {"n": 2, "op": "assert_visible", "assertion": "A1", "selector": "h1"},
         {"n": 3, "op": "assert_visible", "assertion": "A6", "selector": ct.NEVER_OFFERED[1]["selector"]},
         {"n": 4, "op": "assert_visible", "assertion": "A26", "selector": ct.NEVER_OFFERED[2]["selector"]}]))
    for d, rows in (on_disk or {}).items():
        (art / d).mkdir()
        (art / d / "assertions.json").write_text(json.dumps(rows))
    r = _result([{k: v for k, v in a.items() if k not in ("uncorrected", "route")}
                 for a in ct.NEVER_OFFERED], "incomplete", "2 of 3 assertions failed only because")
    r.reproduced = True
    return r, run


# Runs runners.correct_recorded on `r` with a stand-in replay (failing the assertions
# in `fails_in_corrected` or `fails_in`) and a correction of A6 and A26.
# Returns: r. Side effects: monkeypatches runners.replay.
def _turn(r, run, monkeypatch, fails_in_corrected=(), fails_in=()):
    from harness.agents.schemas import BrowserCorrectionItemOut, BrowserCorrectionOut
    from tests.review_gate import test_correction_turn_takeup as ct

    # Stand-in replay: each assertion step passes unless listed as failing for
    # this replay folder.
    def replay(_app_dir, art, _app, steps, seconds=300):
        return {"assertions": [{"id": st["assertion"], "kind": "assert_visible",
                                "passed": st["assertion"] not in (
                                    fails_in_corrected if Path(art).name == "corrected"
                                    else fails_in),
                                "matches": 1, "actual": "visible", "selector": st["selector"]}
                               for st in steps if st.get("assertion")], "blocked": []}

    # Stand-in correction call correcting A6 and A26.
    async def traced(**kw):
        return BrowserCorrectionOut(corrections=[
            BrowserCorrectionItemOut(assertion="A6", selector="#f", reason="its id"),
            BrowserCorrectionItemOut(assertion="A26", selector="#t", reason="its id")]), None
    monkeypatch.setattr(runners, "replay", replay)
    spec = SimpleNamespace(model=None, timeout_seconds=60)
    assert asyncio.run(runners.correct_recorded(
        r, traced=traced, ticket=ct._ticket(), specialist=spec, app_dir=run, run_dir=run,
        app=None, config=None, config_path=None, round_no=7))
    return r


# Checks that a corrected replay failing A1, which the session held, makes the result
# incomplete, and that when every replay agrees it passes.
def test_the_corrected_replay_is_compared_on_every_assertion(tmp_path, monkeypatch):
    # The corrected selectors hold, and the same replay fails A1, which held
    # in the session. Not "All 3 assertions held".
    r = _turn(*_recorded(tmp_path), monkeypatch, fails_in_corrected=("A1",))
    assert [c["result"] for c in r.corrections] == ["passed", "passed"]
    assert r.assertions[0]["replay"] == {"by": "corrected", "passed": False, "paced": False,
                                         "actual": "visible"}
    assert (r.outcome, r.classification) == ("incomplete",
                                             replay_agreement.UNPACED_CLASSIFICATION)
    assert "All 3 assertions held" not in r.summary and "(A1)" in r.summary, r.summary
    # Every replay agrees: a pass, said as before.
    r = _turn(*_recorded(tmp_path / "ok"), monkeypatch)
    assert r.outcome == "passed" and r.summary.startswith("All 3 assertions held."), r.summary


# Checks that a replay already on disk from the earlier run is compared too.
def test_the_replays_its_run_made_before_are_compared_too(tmp_path, monkeypatch):
    from tests.review_gate import test_correction_turn_takeup as ct

    first = [dict(a, passed=a["id"] != "A1" and a["passed"]) for a in ct.NEVER_OFFERED]
    r = _turn(*_recorded(tmp_path, {"replay": first}), monkeypatch)
    assert r.assertions[0]["replay"]["by"] == "replay"
    assert r.outcome == "incomplete" and "(A1)" in r.summary, r.summary


# Checks that the replay made to find the page's names is compared too.
def test_the_replay_made_for_the_page_names_is_compared_too(tmp_path, monkeypatch):
    # A record made before the page's names were kept: Haskap replays its steps
    # for them, and that replay fails A1, which held in the session.
    r, run = _recorded(tmp_path)
    for a in r.assertions:
        a.pop("page_names", None)
    r = _turn(r, run, monkeypatch, fails_in=("A1", "A6", "A26"))
    assert r.assertions[0]["replay"]["by"] == "replay-names"
    assert r.outcome == "incomplete" and "(A1)" in r.summary, r.summary


# Checks that a session whose replay could not start is incomplete (not replayed)
# and on the checker's side.
def test_a_session_whose_replay_cannot_run_is_not_a_pass(tmp_path, monkeypatch):
    from harness.loop import judge

    # Writes the session's recorded steps and assertions into its artifacts.
    def session(**kw):
        art = Path(kw["browser"]["artifacts"])
        (art / "steps.json").write_text(json.dumps([{"n": 1, "op": "goto", "path": "/",
                                                     "gap_ms": 0}]))
        (art / "session.json").write_text(json.dumps({"assertions": [_a("A1", True)]}))

    # Stand-in acceptance agent: records the session and answers no checks.
    async def traced(**kw):
        from harness.agents.schemas import BrowserAcceptanceOut

        session(**kw)
        return BrowserAcceptanceOut(checks=[]), None
    monkeypatch.setattr(runners, "replay", lambda *a, **k: {"assertions": [],
                                                           "start_failure": {"phase": "sandbox"}})
    from tests.review_gate import test_browser_selector_fix as sf

    r, _run = sf._check(tmp_path, tmp_path, None, traced)
    assert (r.outcome, r.classification) == ("incomplete", replay_agreement.NOT_REPLAYED)
    assert r.summary.startswith("1 assertion(s) held in the model's session; Haskap's replay of "
                                "its steps could not confirm them: it did not start (sandbox)."), \
        r.summary
    assert judge.checker_side("required_check:browser_acceptance",
                              SimpleNamespace(results={"candidate-a": [r]}), "candidate-a")
