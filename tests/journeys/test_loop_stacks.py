# tests/journeys/test_loop_stacks.py
# Purpose: Checks loop stacks through execution: a loop stacked with Browser validation
#   and Independent review, how its run page shows skipped roles and the reproduction,
#   and the refusal of two loops in one plan.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run is real and sandboxed on the stand-ins (tests/support/loop_stack_journeys.py):
# Diagnose and repair on a small web application whose Add one link adds two.
# For every candidate the loop judges, Haskap launches the application from the
# project's own declaration and the browser worker's assertions run once in
# Chrome against it: the first repair (its unit checks pass, the page still adds
# two) fails in the browser and goes back to repair; the second passes. Its
# reviews, browser check and gate are that candidate's on the record, the Graph,
# Activity and the Review tab, which agree; the plan's phases are the phases that
# ran; the integrity check passes. The roles the run did not run (Documentation,
# whose rule held for no build; the coordinator, which a loop does not have; the
# dependency check, as no manifest changed) are drawn as skipped with the
# recorded reason, also for a run from before Documentation's skip was recorded.
# The reproduction build's tests fail on the original version, which Activity
# and Review say failed there as expected. HASKAP_TEST_SHOTS names a directory
# for the screenshots (-standin).

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import loop_journeys as lj
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: The rows of run_dir/audit.jsonl.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Module-scoped fixture: the loop_stack_journeys.diagnose_browser run; its world is
# closed after the module.
# Errors: Skips when the browser roles cannot run here (through _need_browser).
@pytest.fixture(scope="module")
def browser_run(tmp_path_factory):
    from tests.planning.test_specialists import _need_browser
    from tests.support import loop_stack_journeys as lsj

    _need_browser()
    out = lsj.diagnose_browser(tmp_path_factory.mktemp("loop-browser") / "w")
    try:
        yield out
    finally:
        out["world"].close()


# Each of the two judged repairs gets one application launch, one Chrome browser check
# (failed, then passed) and its own reviews and gate; the failed check sends the first
# repair back, and only the plan's phases and transitions ran.
def test_a_loop_with_browser_validation_checks_each_judged_candidate_in_chrome(browser_run):
    run_dir = browser_run["run_dir"]
    audit = _audit(run_dir)
    [ticket] = [e for e in audit if e["event"] == "ticket_outcome"]
    [end] = [e for e in audit if e["event"] == "loop_outcome"]
    assert (end["kind"], ticket["status"]) == ("completed", "awaiting_approval"), end
    [post] = [e for e in audit if e["event"] == "postrun_result"]
    assert post["state"] == "passed", [e for e in audit if e["event"] == "postrun_failed"]
    builds = {e["round"]: e for e in audit if e["event"] == "build"}
    judged = [e for e in audit if e["event"] == "gate"]
    # Two candidates judged (the two repairs; the reproduction is never one).
    assert [g["round"] for g in judged] == [2, 3], judged
    assert judged[-1]["failures"] == ["human_approval"], judged[-1]
    # Haskap launched the application from its Procfile, once per judged candidate.
    launches = [e for e in audit if e["event"] == "app_launch"]
    assert [(e["round"], e["status"], e["resolved_from"]) for e in launches] == [
        (2, "resolved", "project"), (3, "resolved", "project")], launches
    assert [e["ready"] for e in audit if e["event"] == "app_readiness"] == [True, True]
    # The browser worker's assertions, executed in Chrome against it, once per
    # candidate: the first repair's page still adds two, the second's adds one.
    checked = [e for e in audit if e["event"] == "specialist_checked" and e["role"] == "browser_acceptance"]
    assert [(e["round"], e["outcome"]) for e in checked] == [(2, "failed"), (3, "passed")], checked
    assert [[(a["id"], a["passed"], a["actual"]) for a in e["assertions"]] for e in checked] == [
        [("A1", True, "0"), ("A2", False, "2")], [("A1", True, "0"), ("A2", True, "1")]]
    for e in checked:
        shots = [run_dir / s["path"] for s in e["screenshots"]]
        assert shots and all(p.is_file() and p.stat().st_size > 1000 for p in shots), shots
        steps = json.loads((run_dir / e["artifacts"] / "steps.json").read_text())
        assert [s["op"] for s in steps] == ["goto", "assert_text", "click", "assert_text", "screenshot"]
    assert browser_run["browser"].sessions == 2
    # The failed browser check is what sent the first repair back.
    decisions = [(d["from_state"], d["to_state"]) for d in audit if d["event"] == "loop_decision"]
    assert decisions.count(("final", "repair")) == 1 and decisions[-1] == ("final", "done"), decisions
    # Reviews once per judged candidate, recorded as that build's (its round and branch).
    verdicts = [e for e in audit if e["event"] == "verdict"]
    assert sorted((v["round"], v["role"]) for v in verdicts) == [
        (2, "architecture_reviewer"), (2, "security_reviewer"),
        (3, "architecture_reviewer"), (3, "security_reviewer")], verdicts
    for v in [*verdicts, *judged]:
        assert v["branch"] == builds[v["round"]]["branch"], (v, builds[v["round"]])
    # The plan's phases are the phases that ran.
    plan = json.loads((run_dir / "workflow.json").read_text())["stack"]["plan"]
    assert [(p["blueprint"], p["kind"]) for p in plan["phases"]] == [
        ("diagnose-repair", "loop"), ("browser-validation", "service"),
        ("independent-review", "service")]
    assert [e["blueprint"] for e in audit if e["event"] == "loop_started"] == ["diagnose-repair"]
    [phase] = [p for p in plan["phases"] if p.get("loop")]
    declared = {(a, t.get("to") or t.get("else")) for a, st in phase["loop"]["states"].items()
                for t in st.get("next") or []}
    assert set(decisions) <= declared


# The Graph's loop strip and state cards, Activity's execution model and timeline, and
# the Review tab give each candidate the same state and reviews.
def test_graph_activity_and_review_agree_on_each_candidate(browser_run):
    from harness.ui import context_view, reader, run_graph

    run_dir = browser_run["run_dir"]
    audit = _audit(run_dir)
    g = run_graph.build(run_dir)
    context_view.annotate(g, run_dir)
    to = [d["to_state"] for d in audit if d["event"] == "loop_decision"]
    visits = {s["id"]: s["visits"] for s in g["loop"]["states"]}
    assert visits == {s: to.count(s) + (s == "inspect") for s in visits}, visits
    agents = {n["id"]: n["state"] for n in g["nodes"] if n["id"].startswith("agent:")}
    assert {k: agents[k] for k in ("agent:browser-acceptance", "agent:security-reviewer",
                                   "agent:design-reviewer")} == {
        "agent:browser-acceptance": "completed", "agent:security-reviewer": "completed",
        "agent:design-reviewer": "completed"}, agents
    # The builder at each state it served (the process graph); each state's
    # entries are the strip's and the audit's.
    builder = [n for n in g["nodes"] if n.get("agent") == "builder-a" and n["kind"] == "agent"
               and n["state"] != "not_reached"]
    assert builder and {n["state"] for n in builder} == {"completed"}, builder
    cards = {n["id"].split(":")[2]: n.get("visits", 0) for n in g["nodes"]
             if n["id"].startswith("state:diagnose-repair:") and n["id"].count(":") == 2}
    # (The workflow view draws the steps: the strip also counts the verdict and the ending.)
    assert {k: v for k, v in cards.items() if v} == {k: v for k, v in visits.items() if v and k in cards}, (cards, visits)
    assert set(cards) <= set(visits) and not {"final", "done"} & set(cards), cards
    lv = reader.live_view(run_dir)
    activity = {c["key"]: c for r in lv["execution"]["rounds"] for c in r["candidates"]}
    review = {c["key"]: c for c in lv["candidates"]}
    want = {"r1:candidate-a": "loop_not_selected",      # the reproduction (tests only)
            "r2:candidate-a": "loop_not_verified",      # failed in the browser
            "r3:candidate-a": "selected"}               # the change offered for approval
    assert {k: c["state"] for k, c in activity.items()} == want, activity
    assert {k: c["state"] for k, c in review.items()} == want, review
    assert {k: sorted(v["role"] for v in c["verdicts"]) for k, c in activity.items()} == {
        k: sorted(v["role"] for v in c["reviews"]) for k, c in review.items()} == {
        "r1:candidate-a": [], "r2:candidate-a": ["architecture_reviewer", "security_reviewer"],
        "r3:candidate-a": ["architecture_reviewer", "security_reviewer"]}
    agents_in = [(t["role"], t["round"], t["state"]) for t in lv["timeline"]
                 if t["kind"] == "agent" and t["role"] != "builder"]
    assert agents_in == [("browser_acceptance", 2, "failed"), ("security_reviewer", 2, "done"),
                         ("architecture_reviewer", 2, "done"), ("browser_acceptance", 3, "done"),
                         ("security_reviewer", 3, "done"), ("architecture_reviewer", 3, "done")], agents_in


# Two loops that no hand-off contract connects are shown with why beside the second loop
# and refused by the workflow check, and no run is created. Composed loops that hand
# their work on are tested in tests/journeys/test_composed_plan_journey.py.
def test_two_loops_in_one_plan_cannot_be_set_up_or_started(tmp_path):
    w = lj.JourneyWorld(tmp_path / "w", script=lj.Scripted(), kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        sid = lj.task(w, lj.SCIENCE_TICKET.format(what="nearly sorted lists"), "Quicksort pivots")
        ids = ["computational-research", "measured-optimization", "independent-review"]
        setup = w.state.setup(sid, 1, stack=ids)
        rows = setup["stack_view"]["components"]
        assert not setup["stack_view"]["ok"]
        assert [r["id"] for r in rows if r["problem"]] == ["measured-optimization"], rows
        assert "cannot follow Computational scientific research" in rows[1]["problem"], rows
        # A team set up for one of them, then given both (a saved plan, an edit).
        params = w.state.setup(sid, 1, stack=ids[1:])["parameters"]
        checked = w.state.workflow_check(parameters={**params, "stack": ids,
                                                     "allowance_approved": True}, version=4)
        assert not checked["ok"], checked
        assert any("cannot follow" in p["message"] for p in checked.get("problems", [])), checked
        assert not list(Path(w.state.runs_root).glob("run-*"))
    finally:
        w.close()


# ------------------------------------------------------------- skipped roles and the reproduction, as shown

DISPLAY_SHOTS = shots_folder("loop-stacks")
DISPLAY_SIZES = {"desktop": (1440, 960), "phone": (390, 844)}
UNUSED = {"agent:documentation": "documentation", "agent:coordinator": "synthesizer",
          "agent:dependency-check": "dependency_check"}

# Returns: The Documentation role's Graph cards (one beside each build state of the
#   loop) with id, state and detail.
def _doc_cards(g: dict) -> list[dict]:
    return [{"id": n["id"], "state": n["state"], "detail": n.get("detail") or ""}
            for n in g["nodes"] if n["id"].endswith(":documentation")]


# Returns: The recorded skip conditions of role.
def _skips(audit: list[dict], role: str) -> list[str]:
    return [e["condition"] for e in audit if e["event"] == "stage_skipped" and e["role"] == role]


# Documentation, the coordinator and the dependency check never started and each has
# recorded skips; the Graph draws them skipped with the reason (no coordinator card),
# plans nothing, and Activity says each skip.
def test_a_finished_loop_draws_each_role_it_did_not_run_as_skipped_with_why(browser_run):
    from harness.ui import reader, run_graph

    run_dir = browser_run["run_dir"]
    audit = _audit(run_dir)
    started = {e["role"] for e in audit if e["event"] == "role_started"}
    g = run_graph.build(run_dir)
    nodes = {n["id"]: n for n in g["nodes"]}
    for role in UNUSED.values():
        said = _skips(audit, role)
        assert said and role not in started, (role, said)
    # The Graph is the run's process (harness/ui/process_graph.py).
    # The dependency check is a card of the verdict, skipped with the run's reason.
    n = nodes["agent:dependency-check"]
    assert n["state"] == "skipped", (n["state"], n["detail"])
    assert _skips(audit, "dependency_check")[-1][:60].lower() in n["detail"].lower(), n["detail"]
    # A loop has no coordinator: not drawn (its skip is in Activity, below).
    assert "agent:coordinator" not in nodes
    # Documentation: beside each build state; its rule held for none of the builds,
    # each recorded, so where a build ran it is skipped with the rule's words.
    rules = [e for e in audit if e["event"] == "documentation_rule"]
    assert rules and not any(e["applies"] for e in rules)
    assert len(_skips(audit, "documentation")) == len(rules)
    docs = _doc_cards(g)
    assert docs and {d["state"] for d in docs} <= {"skipped", "not_reached"}, docs
    ran = [d for d in docs if d["state"] == "skipped"]
    assert ran and all("documentation rule does not hold" in d["detail"] for d in ran), ran
    # A finished run plans nothing: every agent is what its records say.
    assert not [n["id"] for n in g["nodes"] if n["kind"] == "agent" and n["state"] == "planned"], g["nodes"]
    # Activity says each skip, as the Graph does.
    lv = reader.live_view(run_dir)
    said = [t for t in lv["timeline"] if t.get("event") == "skipped"]
    for role in UNUSED.values():
        assert [t["condition"] for t in said if t["role"] == role] == _skips(audit, role), role


# A copy of the run without Documentation's skip events and with its reproduction row
# left pending, as an older run recorded it, reads the same skips and the same
# reproduction.
def test_an_older_run_reads_the_same_skips_and_reproduction(browser_run, tmp_path):
    from harness.loop import state
    from harness.ui import reader, run_graph

    old = tmp_path / browser_run["run_id"]
    shutil.copytree(browser_run["run_dir"], old)
    lines = (old / "audit.jsonl").read_text().splitlines(keepends=True)
    (old / "audit.jsonl").write_text("".join(
        x for x in lines if not (x.strip() and json.loads(x)["event"] == "stage_skipped"
                                 and json.loads(x)["stage"] == "document")))
    last = state.versions(old)[-1]
    doc = state.read(old, last["version"])
    assert doc["facts"]["reproduction"]["candidate_id"] == "candidate-a-b1"
    for c in doc["candidates"]:
        if c["outcome"] == "reproduction":
            c.update(outcome="pending", why="")
    state.write(old, {**doc, "version": last["version"] + 1, "previous_sha256": last["sha256"]},
                "as an older run recorded it")
    lv = reader.live_view(old)
    assert [(c["key"], c["state"]) for c in lv["candidates"] if c["reproduction"]] == [
        ("r1:candidate-a", "loop_not_selected")], lv["candidates"]
    assert all(t["state"] == "done" for t in lv["timeline"] if t["kind"] == "check" and t["round"] == 1)
    rules = [e for e in _audit(old) if e["event"] == "documentation_rule"]
    ran = [d for d in _doc_cards(run_graph.build(old)) if d["state"] == "skipped"]
    assert ran and all("documentation rule does not hold" in d["detail"] for d in ran), ran
    assert any(rules[-1]["detail"][:50] in d["detail"] for d in ran), (ran, rules[-1]["detail"])
    said = [t for t in reader.live_view(old)["timeline"] if t.get("role") == "documentation"]
    assert [(t["state"], t["round"]) for t in said] == [("skipped", e["round"]) for e in rules], said


# The reproduction round's failed tests and unverified efficacy read done as expected,
# the repairs' checks do not, and its failure on the original version is not a warning.
def test_the_reproduction_failing_on_the_original_reads_as_expected(browser_run):
    from harness.ui import reader

    run_dir = browser_run["run_dir"]
    lv = reader.live_view(run_dir)
    repro = {(c["round"], c["candidate_id"]) for r in lv["execution"]["rounds"]
             for c in r["candidates"] if c["reproduction"]}
    assert repro == {(1, "candidate-a")}, repro
    checks = [t for t in lv["timeline"] if t["kind"] == "check" and t["round"] == 1]
    assert {(t["check"], t["outcome"]) for t in checks} == {("tests", "failed"),
                                                            ("efficacy", "unverified")}, checks
    assert all(t["state"] == "done" and t["expected"] == "reproduction" for t in checks), checks
    # The repairs' checks are their own, not expected.
    assert not [t for t in lv["timeline"] if t["kind"] == "check" and t["round"] > 1
                and t.get("expected")]
    # Its run on the original version fails there, as the defect makes it: not a warning.
    on_original = [t for t in lv["timeline"] if t.get("loop_event") == "measurement"
                   and "on the original version" in t["words"] and "failed there" in t["words"]]
    assert on_original and all(t["state"] == "done" for t in on_original), on_original
    review = {c["key"]: c["reproduction"] for c in lv["candidates"]}
    assert review == {"r1:candidate-a": True, "r2:candidate-a": False,
                      "r3:candidate-a": False}, review


# In Chrome at each size the Graph shows the skips and no coordinator, Activity shows
# the reproduction's expected results and three Documentation skips without a problem
# tag, and Review shows the reproduction's tests as passed.
@pytest.mark.parametrize("size", list(DISPLAY_SIZES))
def test_the_run_page_shows_the_skips_and_the_reproduction_as_recorded(browser_run, tmp_path, size,
                                                                       monkeypatch):
    from tests.support.browser import Page
    from tests.support.signin import open_signed_in

    w, rid = browser_run["world"], browser_run["run_id"]
    w.apply_env(monkeypatch)            # the owner is enrolled in the world's own directories
    page = Page(tmp_path / "chrome", width=DISPLAY_SIZES[size][0], height=DISPLAY_SIZES[size][1])
    try:
        open_signed_in(page, w.base, f"/#run/{rid}/graph", session=w.ui["session"])
        states = page.js("""await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);
            await new Promise(r => setTimeout(r, 600));
            // The verdict's checks fold when they all passed: every step shown.
            const all = document.querySelector('#panel-graph [id$=graph-groups]');
            if (all && !all.hidden && all.getAttribute('aria-pressed') !== 'true') all.click();
            await new Promise(r => setTimeout(r, 600));
            return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
              .map(e => [e.dataset.node, e.dataset.state]))""", timeout=60)
        # The process graph: the dependency check skipped, a Documentation card
        # skipped beside a build, no coordinator (a loop has none).
        assert states.get("agent:dependency-check") == "skipped", states
        assert "agent:coordinator" not in states, states
        assert "skipped" in {v for k, v in states.items() if k.endswith(":documentation")}, states
        rows = page.js("return [...document.querySelectorAll('#panel-graph .g-rowlabel, #panel-graph text')]"
                       ".map(t => t.textContent)")
        assert not any("ACCEPTANCE AND INSPECTION" in r.upper() for r in rows), rows
        if DISPLAY_SHOTS.name:
            DISPLAY_SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(DISPLAY_SHOTS / f"loop-skips-graph-{size}-standin.png")
        page.js(f"location.hash = '#run/{rid}/activity'; return 1")
        lines = page.js("""await until(() => document.querySelectorAll('#panel-activity li.tl').length > 10, 30000);
            return [...document.querySelectorAll('#panel-activity li.tl')].map(l => ({text: l.innerText,
              problem: l.dataset.problem, tag: !!l.querySelector('.tl-tag.err, .tl-tag.warn')}))""", timeout=60)
        repro = [x for x in lines if "reproduction" in x["text"] and ("as expected" in x["text"]
                                                                     or "not applicable" in x["text"])]
        assert len(repro) == 2 and not any(x["problem"] == "true" or x["tag"] for x in repro), repro
        assert not [x for x in lines if "Tests failed on" in x["text"]], lines
        assert sum("Documentation skipped" in x["text"] for x in lines) == 3, lines
        if DISPLAY_SHOTS.name:
            page.js("[...document.querySelectorAll('#panel-activity li.tl')].find(l => l.innerText.includes("
                    "'as expected')).scrollIntoView({block: 'center'}); return 1")
            page.shot(DISPLAY_SHOTS / f"loop-reproduction-activity-{size}-standin.png")
        # Review: the reproduction is an earlier round's candidate, opened in place.
        page.js(f"location.hash = '#run/{rid}/review'; return 1")
        got = page.js("""const r = await until(() => document.getElementById('cand-r1-candidate-a'), 30000);
            document.querySelector('[data-part=earlier-rounds]').open = true; r.open = true;
            await until(() => r.querySelector('[data-part=reproduction-tests]'), 30000);
            const p = r.querySelector('[data-part=review-checklist]');
            return {tests: p.querySelector('[data-part=reproduction-tests]').dataset.state,
              attention: [...p.querySelectorAll('[data-state=failed]')].map(x => x.innerText),
              text: p.innerText}""", timeout=60)
        assert got["tests"] == "passed" and not got["attention"], got
        assert "failed on the original version, as expected" in got["text"], got["text"][:600]
        assert "Tests fail" not in got["text"] and "reviews missing" not in got["text"], got["text"][:900]
        if DISPLAY_SHOTS.name:
            page.js("document.querySelector('[data-part=reproduction-tests]').scrollIntoView({block: 'center'}); return 1")
            page.shot(DISPLAY_SHOTS / f"loop-reproduction-review-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.quit()
