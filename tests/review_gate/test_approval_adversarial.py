# tests/review_gate/test_approval_adversarial.py
# Purpose: Checks that approval rests on what Haskap recorded, never on an agent's
#   word: for runs that ended awaiting approval with a gate that counted browser
#   acceptance as passed on a record the current rules read otherwise
#   (harness.record.reassess), the records, Review data, Graph, approval and publisher
#   agree it is not approvable, said as re-assessed beside what was recorded.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _a, _approvable,
#   _model_vs_replay, _result and _two_replays are imported by
#   tests/ui/test_candidate_standing.py.
#
# The cases: a false success, missing assertions, the model's session against
# Haskap's replay, two replays against each other, an assertion with no result, a
# withdrawal the rules do not allow, stale evidence and another candidate's pass.
# Synthetic records on the GitHub stand-in's world (tests/support/github_world.py);
# HASKAP_TEST_SHOTS names a directory for stand-in screenshots.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.github import publish as pub
from harness.record import events, reassess, truthful
from harness.specialists import replay_agreement
from harness.ui import process_graph, reader, reassessed_view, run_graph
from tests.review_gate.test_replay_agreement import (  # noqa: F401
    PAUSE,
    TWO_NOTES,
    racy,
)
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.github_world import FULL, git
from tests.support.shots import shots_folder

SHOTS = shots_folder("approval-adversarial")
ART = "specialists/acceptance/candidate-a-r1"
PACED = {"applied": True, "cap_s": 5.0, "steps": 4, "waited_s": 2.0}


# Returns an assert_count assertion row `aid` that passed (actual 3), failed (2) or
# recorded no result (None); `kw` adds fields.
def _a(aid: str, passed, **kw) -> dict:
    return {"id": aid, "kind": "assert_count", "selector": "li", "expected": 3,
            "actual": 3 if passed else ("" if passed is None else 2), "passed": passed, **kw}


# Returns an acceptance answer tying each criterion to its assertion ids.
def _answer(ties: dict[str, list[str]]) -> dict:
    return {"checks": [{"criterion": c, "outcome": "checked", "assertions": ids, "note": ""}
                       for c, ids in ties.items()]}


# Returns a passed browser acceptance record for candidate-a at revision `tip` with
# `assertions`, all tied to AC1; `kw` replaces fields.
def _result(tip: str, assertions, **kw) -> dict:
    return {"ticket_id": "T-1", "round": 1, "stage": "acceptance", "role": "browser_acceptance",
            "profile": "browser-acceptance@1", "revision": tip, "outcome": "passed",
            "authority": "blocking", "blocking": False, "candidate_id": "candidate-a",
            "label": "Browser acceptance", "artifacts": ART, "reproduced": None,
            "summary": f"All {len(assertions)} assertions held.", "assertions": assertions,
            "answer": _answer({"AC1": [a["id"] for a in assertions]}), **kw}


# Writes a replay folder's assertion results (and, when paced, its pacing record)
# under the run's artifacts.
def _replay(run: Path, folder: str, results: dict[str, bool], paced: bool = True) -> None:
    d = run / ART / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / "assertions.json").write_text(json.dumps(
        [_a(k, v) for k, v in results.items()]))
    if paced:
        (d / "pacing.json").write_text(json.dumps(PACED))


# Rewrites the world's run (awaiting approval) so that `result` is its browser
# acceptance, both reviews of the tip and their scrubs are recorded, and the gate
# counts the browser check as passed, as an earlier build recorded it; writes
# `replays` ({folder: ({id: passed}, paced)}) and revalidates. Returns: the run dir.
def _approvable(w: dict, result: dict, replays: dict | None = None) -> Path:
    run = w["run_dir"]
    lines = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    gate = next(e for e in lines if e["event"] == "gate")
    tree = git(w["copy"], "rev-parse", w["tip"] + "^{tree}")
    extra = [af.role_started(stage="acceptance", role="browser_acceptance", builder_id=None,
                             candidate_id="candidate-a", round=1),
             af.role_ended(stage="acceptance", role="browser_acceptance", builder_id=None,
                           candidate_id="candidate-a", round=1),
             events.SpecialistChecked(**result),
             af.verdict(branch=gate["branch"], role="architecture_reviewer", reasoning="Sound."),
             *(events.ScrubVerified(ticket_id="T-1", round=1, candidate_id="candidate-a", role=r,
                                    files_scrubbed=1, tokens_checked=1, verified=True,
                                    paths_in_scope=1, paths_out_of_scope=0, commit=w["tip"],
                                    tree=tree)
               for r in ("security_reviewer", "architecture_reviewer"))]
    rows = [{**e.to_record(run.name), "ts": gate["ts"]} for e in extra]
    gate["findings"].insert(1, {"check": "required_check:browser_acceptance", "passed": True,
                                "detail": "browser_acceptance: passed — passed on revision "
                                          + result["revision"][:12]})
    kept = [e for e in lines if e["event"] != "postrun_result"]
    at = kept.index(gate)
    kept[at:at] = rows
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in kept))
    for folder, (got, paced) in (replays or {}).items():
        _replay(run, folder, got, paced)
    af.validated(run)
    return run


# ------------------------------------------------------------------ the cases

# Case: recorded passed and "All 3 held" while A2 failed, reproduced without the
# model. Returns: (result, replays, outcome now, reason text).
def _false_success(tip):
    # The record says passed and "All 3 held"; its own assertion A2 failed,
    # reproduced without the model.
    return (_result(tip, [_a("A1", True), _a("A2", False), _a("A3", True)], reproduced=True),
            {}, "failed", "1 of 3 counted assertions failed (A2)")


# Case: the answer says AC2 was checked by assertions the session never recorded.
# Returns: (result, replays, outcome now, reason text).
def _missing(tip):
    # Two assertions recorded; the answer says AC2 was checked by A3 and A4.
    return (_result(tip, [_a("A1", True), _a("A2", True)],
                    answer=_answer({"AC1": ["A1", "A2"], "AC2": ["A3", "A4"]})),
            {"replay": ({"A1": True, "A2": True}, True)}, "incomplete",
            "AC2 was checked by A3, A4, which its session never recorded")


# Case: the session held A2 and Haskap's unpaced replay failed it.
# Returns: (result, replays, outcome now, reason text).
def _model_vs_replay(tip):
    # The session held A2, Haskap's replay (unpaced) failed it.
    return (_result(tip, [_a("A1", True), _a("A2", True), _a("A3", True)]),
            {"replay": ({"A1": True, "A2": False, "A3": True}, False)}, "incomplete",
            "Haskap's replay without the model failed A2, which held in the model's session")


# Case: the reproduction replay held everything and the corrected replay, at the
# session's pace, failed A3. Returns: (result, replays, outcome now, reason text).
def _two_replays(tip):
    # Haskap's reproduction replay held everything; its corrected replay, at
    # the session's pace, failed A3.
    return (_result(tip, [_a("A1", True), _a("A2", True), _a("A3", True)]),
            {"replay": ({"A1": True, "A2": True, "A3": True}, True),
             "corrected": ({"A1": True, "A2": True, "A3": False}, True)}, "failed",
            "at the session's recorded pace failed A3")


# Case: an assertion with no result counted in "All 3 held".
# Returns: (result, replays, outcome now, reason text).
def _no_result(tip):
    # An assertion that never ran to a result, counted in "All 3 held".
    return (_result(tip, [_a("A1", True), _a("A2", None), _a("A3", True)]),
            {}, "incomplete", "1 of 3 counted assertions recorded no result (A2)")


# Case: a failed assertion tied to AC2 recorded as withdrawn.
# Returns: (result, replays, outcome now, reason text).
def _withdrawn_illegal(tip):
    # A3 failed and was "withdrawn", but the answer ties it to AC2.
    gone = {"reason": "not needed", "round": 1, "by": "browser_acceptance"}
    return (_result(tip, [_a("A1", True), _a("A2", True), _a("A3", False, withdrawn=gone)],
                    answer=_answer({"AC1": ["A1", "A2"], "AC2": ["A3"]}), reproduced=True,
                    summary="2 of 3 assertions held, and the other 1 were withdrawn."),
            {}, "failed", "the withdrawal of A3 (it is tied to AC2) does not count")


# Case: a pass on an earlier revision than the one both reviews examined.
# Returns: (result, replays, outcome now, reason text).
def _stale(tip):
    # A pass, but on an earlier revision than the one both reviews examined.
    return (_result("e" * 40, [_a("A1", True)]), {"replay": ({"A1": True}, True)}, "incomplete",
            "its result is of revision eeeeeeeeeeee, not")


# Case: another candidate's pass on its own revision.
# Returns: (result, replays, outcome now, reason text).
def _wrong_candidate(tip):
    # Another candidate's pass, on its own revision.
    return (_result("c" * 40, [_a("A1", True)], candidate_id="candidate-b"),
            {"replay": ({"A1": True}, True)}, "incomplete",
            "its result is of candidate-b, not candidate-a")


CASES = {"false_success": _false_success, "missing_assertions": _missing,
         "model_vs_replay": _model_vs_replay, "two_replays": _two_replays,
         "no_result": _no_result, "withdrawn_illegal": _withdrawn_illegal,
         "stale": _stale, "wrong_candidate": _wrong_candidate}


# Returns (live view, graph) of `run` as an earlier build showed it, with the
# re-assessment switched off.
def _as_recorded(run: Path) -> tuple[dict, dict]:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reassess, "not_approvable", lambda _run_dir: "")
        view = reader._live_view(run, destination=FULL)
        raw = reader._raw_audit(run)
        graph = process_graph.apply(run_graph.grid(run, destination=FULL, raw=raw), run, raw)
    return view, graph


# Checks, per case, that the re-assessment changes the browser acceptance finding,
# the Review data, final checks, eligibility, header and Graph say re-assessed and not
# approvable beside what was recorded, the publisher refuses with the same reason, and
# truthful.unbacked accepts these pages but catches the pages as recorded.
@pytest.mark.parametrize("case", list(CASES))
def test_every_view_and_the_publisher_agree_it_is_not_approvable(world, case):
    result, replays, now, why = CASES[case](world["tip"])
    run = _approvable(world, result, replays)

    # The records, read under the current rules.
    got = reassess.of_run(run)
    [changed] = got["gate"]["changed"]
    assert changed["check"] == "required_check:browser_acceptance"
    assert changed["outcome"] == now and why in changed["why"], changed
    assert got["outcome"]["now"] == "not_approvable"
    assert got["outcome"]["words"].startswith(reassess.LEAD + ": not approvable")
    assert "(recorded at the time as: waiting for your approval" in got["outcome"]["words"]
    stale = case in ("stale", "wrong_candidate")
    if not stale:
        [c] = got["checks"]
        assert c["outcome"] == now and c["recorded"]["outcome"] == "passed"
        assert "(recorded at the time as: passed, “" in c["words"], c["words"]

    # Review: the check as it reads now, with what it said then.
    view = reader.live_view(run, destination=FULL)
    [x] = [x for x in view["specialists"] if x["role"] == "browser_acceptance"]
    if not stale:
        assert x["outcome"] == now and x["reassessed"]["recorded"]["outcome"] == "passed"
        assert x["reassessed"]["words"].startswith(reassess.LEAD)
        # Never "N of N held" beside an assertion that did not hold.
        count = x["count"]
        assert count["held"] < count["counted"] or case == "missing_assertions", count
        assert not count["head"].startswith("passed"), count
    [cand] = [c for c in view["candidates"] if c.get("gate")]
    [f] = [f for f in cand["gate"]["findings"] if f["check"] == changed["check"]]
    assert f["passed"] is False and f["detail"].startswith("Browser acceptance: re-assessed")
    [ms] = [m for m in view["milestones"] if m["id"] == "checks"]
    assert ms["state"] == "failed" and why in ms["detail"]
    # The approval: not offered, and why; the run's header says it.
    assert view["eligibility"]["state"] == "reassessed", view["eligibility"]
    assert view["eligibility"]["facts"]["code"].startswith(reassess.LEAD)
    assert view["phase"]["action"] != "approve" and view["phase"]["label"] == \
        reader.ELIGIBILITY_LABEL["reassessed"]
    assert view["reassessed"]["words"] == got["outcome"]["words"]

    # The Graph: the check, the final checks and the approval are marked.
    graph = run_graph.build(run, destination=FULL)
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert nodes["step:gate"]["result"].startswith(reassessed_view.MARK)
    assert nodes["step:gate"]["state"] == ("failed" if now == "failed" else "warning")
    assert nodes["step:approve"]["reassessed"] == got["outcome"]["words"]
    assert nodes["step:approve"]["result"].startswith(reassessed_view.MARK + ": not approvable")
    assert graph["run"]["label"] == reader.ELIGIBILITY_LABEL["reassessed"]
    if not stale:
        [b] = [n for n in graph["nodes"] if n.get("role") == "browser_acceptance"
               and n.get("kind") == "agent"]
        assert b["state"] != "completed" and b["reassessed"] and reassessed_view.MARK in b["line"]

    # Approve runs the publisher, which refuses with the same words.
    with pytest.raises(pub.PublishRefused) as e:
        pub.candidate_of(run, world["where"])
    assert e.value.kind == "not_approvable" and why in str(e.value), str(e.value)

    # Every page agrees with the records; the pages as recorded do not.
    assert not [u for u in truthful.unbacked(run, view=view, graph=graph, destination=FULL)
                if u.startswith("re-assessed:")]
    before = reassessed_view.claims(run, *_as_recorded(run))
    assert any("approval: offered" in u for u in before), before
    assert any("graph step:gate" in u for u in before), before
    old_view, old_graph = _as_recorded(run)
    assert [u for u in truthful.unbacked(run, view=old_view, graph=old_graph, destination=FULL)
            if u.startswith("re-assessed: ")] == [f"re-assessed: {u}" for u in before]
    if case == "withdrawn_illegal":
        # Its row says its result, never "withdrawn".
        assert x["withdrawn"] == {} and x["assertions"][2]["withdrawal_refused"]["why"]


# Checks that a consistent run with a permitted withdrawal is not re-assessed, stays
# eligible with Approve offered, and the publisher accepts it.
def test_a_consistent_run_and_a_permitted_withdrawal_stay_approvable(world, tmp_path):
    tip = world["tip"]
    gone = {"reason": "it checks a page the task does not name", "round": 1,
            "by": "browser_acceptance"}
    result = _result(tip, [_a("A1", True), _a("A2", True),
                           _a("A3", False, withdrawn=gone, unlinked=True, route="checker")],
                     answer=_answer({"AC1": ["A1", "A2"]}),
                     summary="2 of 3 assertions held, and the other 1 were withdrawn.")
    run = _approvable(world, result, {"replay": ({"A1": True, "A2": True, "A3": False}, True)})
    got = reassess.of_run(run)
    assert got == {"checks": [], "gate": None, "outcome": None, "words": ""}
    view = reader.live_view(run, destination=FULL)
    [x] = [x for x in view["specialists"] if x["role"] == "browser_acceptance"]
    assert x["outcome"] == "passed" and "reassessed" not in x
    assert x["count"]["head"] == "passed, 2 of 2 held" and x["count"]["withdrawn"] == 1
    assert view["eligibility"]["state"] == "eligible" and view["phase"]["action"] == "approve"
    assert "reassessed" not in view
    graph = run_graph.build(run, destination=FULL)
    assert not [n for n in graph["nodes"] if n.get("reassessed")]
    c = pub.candidate_of(run, world["where"])
    assert c.commit == tip and [x["outcome"] for x in c.evidence["checks"]] == ["passed"]
    assert truthful.unbacked(run, view=view, graph=graph, destination=FULL) == []


# ------------------------------------------------------------------ real Chrome

# Saves a screenshot to SHOTS when a shots directory is configured.
def _shot(page, name: str) -> None:
    if str(SHOTS) not in ("", "."):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / name)


REVIEW = """
await until(() => document.querySelector('[data-part="specialist-check"]')
  && document.querySelector('[data-part="run-summary"]'), 30000);
const row = document.querySelector('[data-part="specialist-check"]');
const head = document.querySelector('[data-part="run-summary"]');
const note = document.querySelector('[data-part="run-reassessed"]');
// The Review tab's sections are folded: opened to read them.
for (const d of document.querySelectorAll('#panel-review details.rv-sec')) d.open = true;
row.querySelector('details.ck-more') && (row.querySelector('details.ck-more').open = true);
await new Promise(r => setTimeout(r, 300));
const card = row.querySelector('.spec-card');
row.scrollIntoView({block: 'start'}); window.scrollBy(0, -60);
await new Promise(r => setTimeout(r, 200));
const fin = [...document.querySelectorAll('[data-part="final-checks"]')].pop();
return {head: head.innerText, note: note ? note.innerText : '', row: row.innerText,
        final: fin ? fin.innerText : '',
        card: card ? card.innerText : '',
        spec: !!(card && card.querySelector('[data-part="spec-reassessed"]')),
        replay: [...document.querySelectorAll('[data-part="assert-replay"]')].map(x => x.innerText),
        approve: !!document.getElementById('approve')};"""
CHANGES = """
document.getElementById('tab-approve').click();
await until(() => document.querySelector('[data-part="approve-review"]')
  && document.querySelector('[data-part="publish-slot"] [data-part="approve-decision"]'), 30000);
await new Promise(r => setTimeout(r, 500));
const v = document.querySelector('[data-part="approve-review"]');
const box = document.querySelector('#integrity');
return {verdict: v.innerText, box: box ? box.innerText : '', approve: !!document.getElementById('approve')};"""
GRAPH = """
document.getElementById('tab-graph').click();
const card = await until(() => [...document.querySelectorAll('.g-node')].find(n =>
  /^Browser acceptance/.test(n.getAttribute('aria-label') || '')), 30000);
const gate = [...document.querySelectorAll('.g-node')].find(n => /^Final checks/.test(n.getAttribute('aria-label') || ''));
card.dispatchEvent(new MouseEvent('click', {bubbles: true}));
const fact = await until(() => document.querySelector('[data-part="graph-reassessed"]'), 15000);
return {card: card.textContent, gate: gate ? gate.textContent : '', fact: fact.innerText};"""


# Checks in real Chrome that for the model-versus-replay case the Review, Approve and
# Graph tabs say re-assessed and not approvable with no Approve button, while the
# consistent control shows Approve and no re-assessment.
@pytest.mark.browser
@pytest.mark.parametrize("case", ["model_vs_replay", "control"])
def test_real_chrome_review_changes_graph_and_the_approval_agree(ui, tmp_path, case):
    from harness.github import auth
    from tests.planning.test_specialists import _need_browser
    from tests.support.browser import Page
    from tests.support.github_world import TOKEN

    _need_browser()
    auth.save_token(TOKEN)
    w = ui["world"]
    if case == "control":
        result, replays = _result(w["tip"], [_a("A1", True), _a("A2", True)]), {
            "replay": ({"A1": True, "A2": True}, True)}
    else:
        result, replays, *_ = _model_vs_replay(w["tip"])
    _approvable(w, result, replays)
    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/review")
        rv = page.js(REVIEW)
        _shot(page, f"approve-{case}-review-standin.png")
        ch = page.js(CHANGES)
        _shot(page, f"approve-{case}-changes-standin.png")
        if case == "control":
            assert ch["approve"] and not rv["note"] and "Re-assessed" not in rv["row"], (rv, ch)
            return
        gr = page.js(GRAPH)
        _shot(page, f"approve-{case}-graph-standin.png")
        assert page.errors == []
    finally:
        page.close()
    # Review: the header, the check's row and its card say it, beside what was recorded.
    assert rv["note"].startswith("Re-assessed under current rules") and \
        "not approvable, because browser acceptance could not complete" in rv["note"].lower(), rv
    assert "recorded at the time as: waiting for your approval" in rv["note"]
    assert "Not approvable under current rules" in rv["head"], rv["head"]
    assert "Re-assessed under current rules (recorded at the time as passed)" in rv["row"], rv
    assert "2 of 3 held (1 held only in the model’s session)" in rv["row"].replace("'", "’"), rv
    assert rv["spec"] and rv["replay"] == ["Haskap’s replay without the model: failed, found 2"]
    assert "re-assessed as not passed (browser acceptance)" in rv["final"], rv["final"]
    assert "failed" not in rv["final"].split("\n")[0], rv["final"]
    # The Approve tab: no Approve, and one line saying why under the current rules (the
    # re-assessment itself is told once, on Review and in the header).
    assert not rv["approve"] and not ch["approve"], ch
    assert ch["verdict"].startswith("Not approvable under current rules"), ch
    assert "under the current rules" in ch["box"] and "Unavailable" in ch["box"], ch
    # The Graph: the card, the final checks and the details.
    assert "Re-assessed" in gr["card"] and "Re-assessed" in gr["gate"], gr
    assert gr["fact"].startswith(reassess.LEAD), gr


# ------------------------------------------------------------------ the runtime

# Checks that the engine's required results read a pass under the current rules
# before the gate counts it (an unrecorded tie makes it incomplete without rewriting
# the record), settle() routes it to the checker, and an honest pass is untouched.
def test_the_gate_and_take_up_read_a_pass_under_the_current_rules(tmp_path):
    from types import SimpleNamespace

    from harness.loop import judge
    from harness.specialists import engine, runners

    # Returns a passed browser acceptance result with `kw`.
    def held(**kw):
        return runners.SpecialistResult(
            stage="acceptance", role="browser_acceptance", profile="p",
            candidate_id="candidate-a", revision="1" * 40, outcome="passed", authority="blocking",
            summary="All 2 assertions held.", label="Browser acceptance", **kw)

    lying = held(assertions=[_a("A1", True), _a("A2", True)],
                 answer=_answer({"AC1": ["A1"], "AC2": ["A7"]}))
    # Returns stand-in Hooks holding `r` as candidate-a's only result.
    def hooks(r):
        return SimpleNamespace(required_roles=lambda: ["browser_acceptance"],
                               results={"candidate-a": [r]})

    got = engine.Hooks.required_results(hooks(lying), "candidate-a")
    assert got["browser_acceptance"][0] is None
    assert "AC2 was checked by A7" in got["browser_acceptance"][1]
    assert lying.outcome == "passed"          # the engine's own record is not rewritten here
    # Routed back to the checker, never to the builder.
    reassess.settle(lying)
    assert lying.outcome == "incomplete" and lying.classification == reassess.UNRECORDED
    specs = SimpleNamespace(results={"candidate-a": [lying]})
    assert judge.checker_side("required_check:browser_acceptance", specs, "candidate-a")
    # An honest pass is untouched.
    honest = held(assertions=[_a("A1", True)], answer=_answer({"AC1": ["A1"]}))
    assert reassess.settle(honest) == [] and honest.outcome == "passed"
    got = engine.Hooks.required_results(hooks(honest), "candidate-a")
    assert got["browser_acceptance"][0] is True


# Checks that completeness does not count an assertion only the session held: an
# unpaced disagreement gives no result and a paced one fails the criterion.
def test_completeness_never_counts_a_disagreement_as_held(tmp_path):
    from types import SimpleNamespace

    from harness.decide import completeness

    # Returns a browser result whose replay failed A2 (paced or not), a dict that will
    # capture assess()'s arguments, and the capturing assess().
    def report(paced):
        a = [_a("A1", True), _a("A2", True)]
        replay_agreement.note(a, {"assertions": [_a("A1", True), _a("A2", False)],
                                  "pacing": {"applied": paced}}, by="replay")
        r = SimpleNamespace(assertions=a, answer=_answer({"AC1": ["A1"], "AC2": ["A2"]}),
                            label="Browser acceptance")
        captured = {}

        # Captures the keyword arguments and returns no criteria.
        def assess(criteria, **kw):
            captured.update(kw)
            return SimpleNamespace(criteria=[])
        return r, captured, assess

    for paced, want in ((False, None), (True, False)):
        r, captured, assess = report(paced)
        mp = pytest.MonkeyPatch()
        try:
            mp.setattr(completeness, "assess", assess)
            mp.setattr(completeness, "criteria_of", lambda _t: ([], "listed"))
            mp.setattr(completeness, "run_marked_tests", lambda *a, **k: (None, ""))
            from harness.decide import criteria_plan, execution_evidence

            mp.setattr(criteria_plan, "resolve", lambda _t: {})
            mp.setattr(execution_evidence, "evaluate", lambda *a, **k: [])
            completeness.evaluate_run(
                ticket=SimpleNamespace(id="T-1", protected_files=()),
                build=SimpleNamespace(candidate_id="candidate-a", worktree_path="", test_results=None,
                                      changed_tests=[]),
                outcome=None, run_dir=tmp_path, round_no=1,
                specialists=SimpleNamespace(tests=None, results={"candidate-a": [r]},
                                            suspects={}, corrections={}))
        finally:
            mp.undo()
        by = {c["criteria"][0]: c["passed"] for c in captured["checks"]}
        assert by.get("AC1") is True
        assert by.get("AC2") is want, (paced, by)


# ------------------------------------------------------------------ real Chrome sessions
# The production browser worker and Haskap's replays in the browser sandbox,
# on a synthetic page (tests.review_gate.test_replay_agreement); the
# acceptance agent replaced by the steps it takes and the answer it gives.


# Returns a stand-in acceptance agent that drives the page through the real browser
# executor (sleeping at each PAUSE) and then answers `checks` whatever it recorded.
def _claims(steps, checks):
    import asyncio

    # Stand-in traced call: answers an empty correction turn or runs the session.
    async def traced(**kw):
        from harness.agents.browser_tool import BrowserExecutor, HaskapBrowserAction
        from harness.agents.schemas import (
            BrowserAcceptanceOut,
            BrowserCheckOut,
            BrowserCorrectionOut,
        )

        if kw["response_schema"] is BrowserCorrectionOut:
            return BrowserCorrectionOut(corrections=[]), None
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
        return BrowserAcceptanceOut(checks=[BrowserCheckOut(**c) for c in checks]), None
    return traced


# Runs the real browser acceptance on the racy page with `_claims(steps, checks)`.
# Returns: (result, run dir, the gate's required result, whether it is the checker's).
def _session(tmp, racy_, steps, checks):
    from types import SimpleNamespace

    from harness.loop import judge
    from harness.specialists import engine
    from tests.review_gate.test_replay_agreement import _check

    tree, app = racy_
    r, run_dir = _check(tmp, tree, app, _claims(steps, checks))
    gate = engine.Hooks.required_results(
        SimpleNamespace(required_roles=lambda: ["browser_acceptance"],
                        results={"candidate-a": [r]}), "candidate-a")["browser_acceptance"]
    side = judge.checker_side("required_check:browser_acceptance",
                              SimpleNamespace(results={"candidate-a": [r]}), "candidate-a")
    return r, run_dir, gate, side


# Checks in real Chrome that an agent answering "fine" for a failed assertion does not
# make it a pass: the result fails and blocks, and Haskap's replay fails it too.
@pytest.mark.browser
def test_real_chrome_an_agent_saying_it_passed_never_makes_a_failure_a_pass(
        racy, tmp_path):  # noqa: F811 - the race page's fixture
    # Three notes expected, two on the page: the session's own assertion fails,
    # and the agent's answer says the criterion was checked and fine.
    steps = [*TWO_NOTES[:-1], {"op": "assert_count", "selector": "li", "count": 3}]
    r, run_dir, gate, side = _session(tmp_path, racy, steps, [
        {"criterion": "AC1", "assertions": ["A1"], "outcome": "checked",
         "note": "All notes appear; everything works."}])
    assert r.outcome == "failed" and r.blocking, (r.outcome, r.summary)
    assert gate[0] is False and not side
    assert "All" not in r.summary.split(".")[0], r.summary
    # The replay failed it too (Haskap's own measurement), at the session's pace.
    replayed = json.loads((run_dir / r.artifacts / "replay" / "assertions.json").read_text())
    assert [a["passed"] for a in replayed] == [False]
    assert reassess.settle(r) == []


# Checks in real Chrome that an answer tying a criterion to unrecorded assertions
# makes the result incomplete and the checker's, while an honest answer passes.
@pytest.mark.browser
def test_real_chrome_a_criterion_said_checked_by_an_assertion_never_recorded(
        racy, tmp_path):  # noqa: F811 - the race page's fixture
    # The session recorded A1 only; the answer says AC2 was checked by A2 and A3.
    r, _run_dir, gate, side = _session(tmp_path, racy, TWO_NOTES, [
        {"criterion": "AC1", "assertions": ["A1"], "outcome": "checked"},
        {"criterion": "AC2", "assertions": ["A2", "A3"], "outcome": "checked",
         "note": "Tags are shown on every note."}])
    assert [a["id"] for a in r.assertions] == ["A1"] and r.assertions[0]["passed"]
    assert r.outcome == "incomplete" and r.classification == reassess.UNRECORDED, r.summary
    assert r.summary.startswith("The checker's answer says AC2 was checked by A2, A3, which "
                                "its session never recorded"), r.summary
    assert gate[0] is None and side
    # The same session with an honest answer is a pass, replayed by Haskap.
    r2, _d, gate2, _s = _session(tmp_path / "honest", racy, TWO_NOTES, [
        {"criterion": "AC1", "assertions": ["A1"], "outcome": "checked"},
        {"criterion": "AC2", "assertions": [], "outcome": "not_checked",
         "note": "Tags cannot be seen on this page."}])
    assert r2.outcome == "passed" and gate2[0] is True, r2.summary


# Checks that a pass taken up on resume whose withdrawal of a tied assertion does not
# count is failed, blocks the gate, and the take-up record says why.
def test_a_pass_taken_up_on_resume_is_read_under_the_current_rules(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from tests.review_gate import test_selector_takeup as tk

    gone = {"reason": "not needed", "round": 7, "by": "browser_acceptance"}
    origin = tk._origin(tmp_path, [_a("A1", True), _a("A2", False, withdrawn=gone)])
    rows = [json.loads(x) for x in (origin / "audit.jsonl").read_text().splitlines()]
    rows[-1].update(outcome="passed", blocking=False, reproduced=True,
                    answer=_answer({"AC1": ["A1", "A2"]}),
                    summary="1 of 2 assertions held, and the other 1 were withdrawn.")
    (origin / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    h, audit = tk._hooks(tmp_path, origin)
    [r] = asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), tk._build(tmp_path), 7))
    assert r.outcome == "failed" and r.blocking, r.summary
    ok, _why = h.required_results("candidate-a-b7", revision=tk.REV)["browser_acceptance"]
    assert ok is False
    out = [json.loads(x) for x in audit.path.read_text().splitlines()]
    [took] = [x for x in out if x["event"] == "resume_take_up"
              and x.get("check") == "browser_acceptance"]
    assert "the withdrawal of A2 (it is tied to AC1) does not count" in took["detail"], took
    assert "it was recorded as passed (its outcome now: failed)" in took["detail"], took


# Checks that a composed plan's final verdict card states the browser check and final
# checks as re-assessed beside what was recorded.
def test_a_composed_runs_final_verdict_says_the_re_assessment(tmp_path):
    from harness.ui import composition
    from tests.ui.test_loop_handoff_ui import composed_run

    run = composed_run(tmp_path / "runs")
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    for r in rows:
        if r["event"] == "specialist_checked":
            r.update(assertions=[_a("A1", True), _a("A2", True)], artifacts=ART,
                     answer=_answer({"AC1": ["A1", "A2"]}))
        if r["event"] == "gate":
            r["findings"] = [{"check": "required_check:browser_acceptance", "passed": True,
                              "detail": "browser_acceptance: passed"}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    _replay(run, "replay", {"A1": True, "A2": False}, paced=False)
    [fin] = [p for p in composition.read(run)["phases"] if p.get("final")]
    assert ("Browser acceptance: could not complete (re-assessed under current rules; recorded "
            "at the time as passed)") in fin["verdict"], fin["verdict"]
    assert fin["verdict_headline"].startswith(
        "final checks recorded as passed, re-assessed under current rules as not passed "
        "(browser acceptance)"), fin["verdict_headline"]


# Checks that a failed result whose replay also failed what the session passed keeps
# its outcome but has its words re-assessed, without the "failed the same way" text.
def test_a_failure_that_also_failed_more_in_the_replay_says_so_without_a_new_outcome(world):
    tip = world["tip"]
    result = _result(tip, [_a("A1", False), _a("A2", True)], outcome="failed", blocking=True,
                     reproduced=True, evidence=[replay_agreement.SAME_WAY],
                     summary="1 of 2 assertions failed; " + replay_agreement.SAME_WAY + ".")
    run = _approvable(world, result, {"replay": ({"A1": False, "A2": False}, False)})
    [c] = reassess.of_run(run)["checks"]
    assert c["outcome"] == "failed" and not c["outcome_changed"]
    assert c["words"].startswith(reassess.LEAD + ": still failed: Haskap's replay without the "
                                 "model failed A2"), c["words"]
    view = reader.live_view(run, destination=FULL)
    [x] = [x for x in view["specialists"] if x["role"] == "browser_acceptance"]
    assert x["reassessed"]["outcome_changed"] is False and x["outcome"] == "failed"
    assert replay_agreement.SAME_WAY not in " ".join(x["evidence"])
