# tests/ui/test_candidate_standing.py
# Purpose: Checks that where a run's candidate stands is the same on every page and
#   backed by its records.
# Used by: pytest (scripts/run_tests.py collects it).
#
# harness.ui.standing reads the records once, as three separate things: the status
# recorded at the time (unmodified), the current assessment (passes / re-assessed: not
# passing / validity can't be established) and the approval (eligible / blocked, and why
# / historical: read-only). Every page draws its mark from it, so a candidate that does
# not pass under the current rules never gets a success mark.
# Synthetic records only, on the GitHub stand-in's world (tests.support.github_world),
# in these approval cases: recorded pass, re-assessed failed (Haskap's paced replay
# failed it); recorded pass whose evidence files are gone (cannot be established); a
# current, eligible candidate; approval blocked by a recorded gate that did not pass
# (gate_failed); a historical record (its working copy gone), passing and re-assessed.
# For each: the model, the Graph's copy of it and its approval card, truthful/claims (no
# success mark while it does not pass, a record drawn as a record), the publisher, and
# in Chrome the run header, the run list row, Activity's ending, the Review and Approve tabs
# and the Graph's approval card. HASKAP_TEST_SHOTS names a directory for screenshots (labelled
# -standin).

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from harness.github import publish as pub
from harness.record import claims, reassess, truthful
from harness.ui import reader, reassessed_view, run_graph, standing
from tests.review_gate.test_approval_adversarial import (
    _a,
    _approvable,
    _model_vs_replay,
    _result,
    _two_replays,
)
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.github_world import FULL
from tests.support.shots import shots_folder

SHOTS = shots_folder("candidate-standing")
RECORDED = "Recorded at the time: passed, waiting for your approval"


# Writes an approvable run whose browser acceptance passed and whose replay agrees.
# Returns: the run folder.
def _passing(w: dict) -> Path:
    return _approvable(w, _result(w["tip"], [_a("A1", True), _a("A2", True)]),
                       {"replay": ({"A1": True, "A2": True}, True)})


# Writes a passing run, then rewrites its gate record as failed on tests and drops its
# post-run result.
# Returns: the run folder, revalidated.
def _gate_failed(w: dict) -> Path:
    run = _passing(w)
    lines = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    gate = next(e for e in lines if e["event"] == "gate")
    gate["failures"] = ["tests", "human_approval"]
    next(f for f in gate["findings"] if f["check"] == "tests").update(
        passed=False, detail="tests: failed — 1 test failed")
    kept = [e for e in lines if e["event"] != "postrun_result"]
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in kept))
    af.validated(run)
    return run


# Moves the world's working copy away so the run reads as a historical record.
# Returns: run unchanged.
def _gone(w: dict, run: Path) -> Path:
    # Its working copy moved off this computer: a historical record.
    shutil.move(str(w["copy"]), str(w["copy"]) + ".gone")
    return run


# Writes an approvable run whose two replays make it re-assess as not passing.
# Returns: the run folder.
def _not_passing(w):
    result, replays, *_ = _two_replays(w["tip"])
    return _approvable(w, result, replays)


# Writes an approvable run whose pass has no session folder (steps, assertions,
# replays), so it cannot be established.
# Returns: the run folder.
def _unverifiable(w):
    # A pass whose session folder (steps, assertions, replays) is gone.
    return _approvable(w, _result(w["tip"], [_a("A1", True), _a("A2", True)]))


# Writes a run whose replay contradicts the model's result, then makes it historical.
# Returns: the run folder.
def _historical_reassessed(w):
    result, replays, *_ = _model_vs_replay(w["tip"])
    return _gone(w, _approvable(w, result, replays))


# case: (build, assessment, approval, icon, tone, badge, eligibility)
CASES = {
    "not_passing": (_not_passing, "not_passing", "blocked", "failed", "err",
                    "Re-assessed: not passing", "reassessed"),
    "unverifiable": (_unverifiable, "unverifiable", "blocked", "warning", "warn",
                     "Validity can't be established", "reassessed"),
    "eligible": (_passing, "passed", "eligible", "completed", "ok", None, "eligible"),
    "gate_failed": (_gate_failed, "not_passing", "blocked", "failed", "err",
                    "Final checks did not pass", "gate_failed"),
    "historical": (lambda w: _gone(w, _passing(w)), "passed", "historical", "record", "",
                   "Passes under current rules", None),
    "historical_reassessed": (_historical_reassessed, "not_passing", "historical", "record", "",
                              "Re-assessed: not passing", None),
}


# Returns the run's live view and graph, both for the FULL destination.
def _pages(run: Path) -> tuple[dict, dict]:
    return (reader.live_view(run, destination=FULL), run_graph.build(run, destination=FULL))


# For each case, the standing model keeps the recorded status, gives the expected
# assessment, approval, icon, tone and badge, the Graph and its approval card say the
# same, the checker finds every claim backed, and an unverifiable pass is refused by the
# publisher.
@pytest.mark.parametrize("case", list(CASES))
def test_one_model_from_the_records_and_the_checker_agrees(world, case):
    build, now, appr, icon, tone, badge, elig = CASES[case]
    run = build(world)
    view, graph = _pages(run)
    sd = view["standing"]
    # What was recorded, unmodified; the assessment and the approval apart.
    assert sd["recorded"] == {"status": "awaiting_approval", "label": RECORDED}, sd
    assert (sd["assessment"]["state"], sd["approval"]["state"]) == (now, appr), sd
    assert (sd["icon"], sd["tone"]) == (icon, tone), sd
    assert (sd["badge"] or {}).get("label") == badge, sd
    assert (view["eligibility"] or {}).get("state") == elig, view["eligibility"]
    if now != "passed":
        assert sd["assessment"]["detail"], sd
    if appr == "historical":
        assert view["phase"]["phase"] == "record"
        assert sd["approval"]["reason"] == "its working copy is no longer on this computer"
    elif appr == "blocked":
        assert sd["approval"]["reason"] == (
            "the recorded final checks did not pass" if case == "gate_failed"
            else "not passing under the current rules")
    # The Graph reads the same model, and its approval card says it in three facts.
    assert {k: graph["standing"][k] for k in ("assessment", "approval", "icon", "tone")} == \
        {k: sd[k] for k in ("assessment", "approval", "icon", "tone")}
    nodes = {n["id"]: n for n in graph["nodes"]}
    approve = nodes["step:approve"]
    assert approve["standing"] == {
        "recorded": RECORDED, "assessment": sd["assessment"]["label"],
        "approval": sd["approval"]["label"] + (f" ({sd['approval']['reason']})"
                                               if sd["approval"]["reason"] else "")}
    assert approve["state"] != "completed"
    if now != "passed" and case != "gate_failed":
        assert nodes["step:gate"]["state"] != "completed"
    # The checker finds every structured claim, the model's included, backed by the records.
    assert claims.structured(run, truthful._rows(run), view, graph) == []
    assert [u for u in truthful.unbacked(run, view=view, graph=graph, destination=FULL)
            if "standing" in u] == []
    if case == "unverifiable":
        # Said as such: the check's row, the gate, the approval and the publisher.
        [c] = reassess.of_run(run)["gate"]["changed"]
        assert c["outcome"] == "unverifiable" and "are no longer on this computer" in c["why"]
        [x] = [x for x in view["specialists"] if x["role"] == "browser_acceptance"]
        assert x["outcome"] == "passed" and (x["state"], x["word"]) == (
            "warning", reassessed_view.UNVERIFIABLE_WORD)
        assert x["reassessed"]["unverifiable"] and \
            x["reassessed"]["recorded"]["outcome"] == "passed"
        assert nodes["step:gate"]["result"] == "Re-assessed: cannot be established"
        with pytest.raises(pub.PublishRefused) as e:
            pub.candidate_of(run, world["where"])
        assert e.value.kind == "not_approvable" and "cannot be established" in str(e.value)


# Removing a passing run's specialist files makes the re-assessment read unverifiable
# while the record is unchanged.
def test_the_evidence_check_notices_files_removed_after_a_reading(world):
    run = _passing(world)
    assert reassess.of_run(run)["gate"] is None
    shutil.rmtree(run / "specialists")
    # The record is unchanged; the reading is not.
    assert reassess.of_run(run)["gate"]["changed"][0]["outcome"] == "unverifiable"


# Returns the structured-claim problems the checker finds in the view and graph about
# the standing or the graph.
def _flags(run, view, graph) -> list[str]:
    rows = truthful._rows(run)
    return [u for u in claims.structured(run, rows, view, graph) if u.startswith(("standing", "graph"))]


# Each tampered standing claim (a success mark, a wrong assessment, approval or recorded
# status, a missing badge, a graph that differs) is caught by the checker with its own
# message.
@pytest.mark.parametrize("case,tamper,said", [
    ("not_passing", lambda v, g: v["standing"].update(icon="completed", tone="ok"),
     "standing: drawn as a success (completed, 'ok') while the assessment is 'not_passing'"),
    ("historical_reassessed", lambda v, g: v["standing"].update(icon="completed"),
     "standing: a historical record drawn 'completed', not as a record"),
    ("historical", lambda v, g: v["standing"].update(icon="completed", tone="ok"),
     ("standing: drawn as a success (completed, 'ok') while the assessment is 'passed' and the "
      "approval 'historical'")),
    ("unverifiable", lambda v, g: v["standing"]["assessment"].update(state="passed"),
     "standing: assessment shown 'passed'; the records under the current rules read 'unverifiable'"),
    ("gate_failed", lambda v, g: v["standing"]["approval"].update(state="eligible"),
     "standing: approval shown 'eligible'; the assessment is 'not_passing'"),
    ("not_passing", lambda v, g: v["standing"].update(badge=None),
     "standing: the assessment 'not_passing' has no badge"),
    ("historical", lambda v, g: v["standing"]["approval"].update(state="blocked"),
     "standing: approval shown 'blocked' on a run whose page is a historical record"),
    ("not_passing", lambda v, g: v["standing"]["recorded"].update(status="ready_for_pr"),
     "standing: recorded status shown 'ready_for_pr'; it recorded 'awaiting_approval'"),
    ("not_passing", lambda v, g: g["standing"]["approval"].update(state="eligible"),
     "graph: the candidate's standing differs from the run page's"),
    ("unverifiable", lambda v, g: next(n for n in g["nodes"] if n["id"] == "step:gate").update(
        state="completed"), "graph step:gate: drawn completed; the assessment is 'unverifiable'"),
    ("eligible", lambda v, g: v.update(standing=None),
     "standing: not shown for a candidate recorded as passing"),
])
def test_each_standing_claim_the_records_do_not_back_is_caught(world, case, tamper, said):
    run = CASES[case][0](world)
    view, graph = _pages(run)
    assert _flags(run, view, graph) == []
    view, graph = copy.deepcopy(view), copy.deepcopy(graph)
    tamper(view, graph)
    got = _flags(run, view, graph)
    assert any(u.startswith(said) for u in got), got


# A run that recorded a non-passing outcome has no standing, and a standing shown for it
# is flagged.
def test_only_a_candidate_recorded_as_passing_has_a_standing(world):
    run = world["run_dir"]
    lines = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    next(e for e in lines if e["event"] == "ticket_outcome")["status"] = "escalated_gate"
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in lines))
    view, graph = _pages(run)
    assert view["standing"] is None and graph["standing"] is None
    assert _flags(run, view, graph) == []
    view["standing"] = {"recorded": {"status": "escalated_gate"}}
    assert _flags(run, view, graph) == ["standing: shown for a run that recorded 'escalated_gate'"]


# standing.of blocks approval of a not-passing result whatever the eligibility read
# says.
def test_approval_is_never_shown_available_over_a_result_that_does_not_pass(world):
    # Whatever the eligibility read says, the model blocks it (reader.eligibility agrees).
    run = _not_passing(world)
    for state in ("eligible", "pending", "no_destination"):
        sd = standing.of(run, status="awaiting_approval", phase={}, eligibility={"state": state})
        assert sd["approval"] == {"state": "blocked", "label": "Approval blocked",
                                  "reason": "not passing under the current rules"}, sd
        assert (sd["icon"], sd["tone"]) == ("failed", "err")


# ------------------------------------------------------------------ real Chrome

PAGES = """
await until(() => document.querySelector('[data-part="run-summary"]') && document.querySelector('[data-part="timeline"]')
  && document.querySelector('[data-part="side-row"][href$="run-1"]'), 30000);
const txt = e => e ? e.innerText.replace(/\\s+/g, ' ').trim() : '';
const ic = e => e ? [...e.querySelectorAll(':scope > .st-ic, :scope .st-ic')].map(i => i.dataset.st)[0] || '' : '';
const hl = document.querySelector('[data-part="run-headline"]');
const row = document.querySelector('[data-part="side-row"][href$="run-1"]');
const end = document.querySelector('[data-part="activity-ending"]');
const out = {head: {st: hl.dataset.st, text: txt(hl), badge: txt(hl.querySelector('[data-part="standing-badge"]')),
    whys: [...document.querySelectorAll('[data-part=run-summary] > p.why')].map(txt)},
  row: {dot: row.querySelector('.dot').className, meta: txt(row.querySelector('.m'))},
  ending: end ? {st: end.dataset.st, text: txt(end), badge: txt(end.querySelector('.sd-badge'))} : null};
// The Approve tab's verdict is kept as out.changes (out.approve is the Approve button).
for (const [tab, part, key] of [['review', 'review-verdict', 'review'], ['approve', 'approve-review', 'changes']]) {
  // The Approve tab only for a run with something to approve.
  if (!document.getElementById('tab-' + tab)) { out[key] = null; continue; }
  document.getElementById('tab-' + tab).click();
  const v = await until(() => document.querySelector('[data-part="' + part + '"]'), 30000);
  await new Promise(r => setTimeout(r, 400));
  const sl = v.querySelector('[data-part="standing"]');
  out[key] = {st: ic(v), tone: v.dataset.tone, word: txt(v.querySelector('.vword')),
    badge: txt(v.querySelector('[data-part="standing-badge"]')), recorded: txt(sl && sl.querySelector('.sd-rec')),
    details: sl && sl.querySelector('details') ? sl.querySelector('details').textContent : ''};
}
out.approve = !!document.getElementById('approve');
return out;"""
GRAPH = """
const txt = e => e ? e.innerText.replace(/\\s+/g, ' ').trim() : '';
document.getElementById('tab-graph').click();
const card = await until(() => [...document.querySelectorAll('.g-node')].find(n => /^Your approval/.test(n.getAttribute('aria-label') || '')), 30000);
card.dispatchEvent(new MouseEvent('click', {bubbles: true}));
await until(() => document.querySelector('[data-part="graph-standing-approval"]'), 15000);
const chip = document.querySelector('.g-chip');
return {label: card.getAttribute('aria-label'), chip: chip.dataset.st || '', dot: chip.querySelector('.g-dot').className,
  long: !!document.querySelector('[data-part="graph-reassessed"]'),
  facts: ['recorded', 'assessment', 'approval'].map(k => txt(document.querySelector('[data-part="graph-standing-' + k + '"]')))};"""


# Takes a screenshot named name when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name: str) -> None:
    if str(SHOTS) not in ("", "."):
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / name)


# Takes phone screenshots of the run's header and its Approve tab's verdict (Review's when
# there is no Approve tab) for case.
def _phone_shots(ui, tmp_path, case: str) -> None:
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome-phone", 390, 844)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/activity")
        page.js("await until(() => document.querySelector('[data-part=\"timeline\"]'), 30000); return 1;")
        _shot(page, f"standing-{case}-header-phone-standin.png")
        page.js("""const tab = document.getElementById('tab-approve') || document.getElementById('tab-review');
          tab.click();
          await until(() => document.querySelector('[data-part="approve-review"], #panel-review [data-part="review-verdict"]'), 30000);
          await new Promise(r => setTimeout(r, 1500));
          const v = document.querySelector('[data-part="approve-review"]') || document.querySelector('#panel-review [data-part="review-verdict"]');
          v.scrollIntoView({block: 'start'}); window.scrollBy(0, -70);
          await new Promise(r => setTimeout(r, 400)); return 1;""")
        _shot(page, f"standing-{case}-changes-phone-standin.png")
    finally:
        page.close()


# In Chrome, for each case, the Review and Approve tabs, the run header, the run-list row,
# Activity's ending and the Graph's chip and approval card draw the model's standing;
# only the eligible candidate shows Approve and a success mark.
@pytest.mark.browser
@pytest.mark.parametrize("case", list(CASES))
def test_real_chrome_every_page_draws_the_same_standing(ui, tmp_path, case):
    from harness.github import auth
    from tests.planning.test_specialists import _need_browser
    from tests.support.browser import Page
    from tests.support.github_world import TOKEN

    _need_browser()
    auth.save_token(TOKEN)
    build, _now, appr, icon, tone, badge, _elig = CASES[case]
    build(ui["world"])
    page = Page(tmp_path / "chrome", 1280, 900)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/activity")
        page.js("await until(() => document.querySelector('[data-part=\"timeline\"]'), 30000); return 1;")
        _shot(page, f"standing-{case}-header-desktop-standin.png")
        got = page.js(PAGES)
        _shot(page, f"standing-{case}-changes-desktop-standin.png")
        got["graph"] = page.js(GRAPH)
        _shot(page, f"standing-{case}-graph-desktop-standin.png")
        assert page.errors == []
    finally:
        page.close()
    if str(SHOTS) not in ("", "."):
        _phone_shots(ui, tmp_path, case)
    own = case != "eligible"
    # A historical record has nothing to approve: no Approve tab.
    assert (got["changes"] is None) == (appr == "historical"), got["changes"]
    for where in ("review", "changes"):
        v = got[where]
        if v is None:
            continue
        if own:
            # Never a success mark: the model's own icon and tone, its badge,
            # and what was recorded at the time beside it, unmodified.
            assert (v["st"], v["tone"]) == (icon, tone), (where, v)
            assert v["badge"] == badge and v["recorded"] == RECORDED + ".", (where, v)
            assert "Details" in v["details"], (where, v)
        else:
            # Review says the review's state; Approve whether the change is ready.
            assert (v["st"], v["tone"], v["word"], v["badge"]) == (
                "completed", "ok", "Review complete" if where == "review" else "Ready", ""), v
    if appr == "historical":
        assert got["review"]["word"] == "Historical record", got["review"]
    # The run header and its list row. A re-assessed run's header is its headline and its
    # re-assessment note: no paragraph saying the headline again.
    if appr != "historical" and CASES[case][6] == "reassessed":
        assert [w for w in got["head"]["whys"] if not w.startswith("Re-assessed under current rules")] == [], got["head"]
    if own:
        assert got["head"]["st"] == icon, got["head"]
        # The badge, unless the headline already says it.
        assert got["head"]["badge"] == ("" if case == "gate_failed" else badge), got["head"]
        assert f"st-{icon}" in got["row"]["dot"], got["row"]
        assert got["ending"]["st"] == icon and any(f"{x} (as recorded at the time)" in got["ending"]["text"] for x in (
            "Final checks complete", "The run ended with a change that passed its checks")), got["ending"]
        assert got["ending"]["badge"] == (badge or "Approval blocked"), got["ending"]
    else:
        assert got["head"]["st"] == "waiting" and not got["head"]["badge"], got["head"]
        assert got["ending"] is None and "st-completed" not in got["row"]["dot"], got
    if appr == "historical":
        assert "Historical record · " + badge[:1].lower() + badge[1:] in got["row"]["meta"], got["row"]
    assert got["approve"] == (case == "eligible"), got
    # The Graph's run chip, and its approval card: three short facts, never completed.
    assert got["graph"]["chip"] == (icon if own else ""), got["graph"]
    assert (f"st-{icon}" in got["graph"]["dot"]) == own, got["graph"]
    assert "st-completed" not in got["graph"]["dot"] and "Completed" not in got["graph"]["label"], got["graph"]
    # Said once: its three facts, not the long re-assessment again.
    assert not got["graph"]["long"], got["graph"]
    sd = standing.of_run(ui["world"]["run_dir"], destination=FULL)
    assert got["graph"]["facts"] == [
        RECORDED.removeprefix("Recorded at the time: "), sd["assessment"]["label"],
        sd["approval"]["label"] + (f" ({sd['approval']['reason']})" if sd["approval"]["reason"] else "")]
