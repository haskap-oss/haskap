# tests/ui/test_driving_ui.py
# Purpose: Haskap driving a run live, on the real page (harness.haskap_agents.driving, page/
#   conversation_run.js): what it decided after each step as quiet lines in the chat; a change it asks
#   about as its message with a card (each change in a line, that the run is paused, Change it and
#   Keep the plan), the run said to need you; the answer changing the plan and the run going on, or
#   the plan kept; a change to one route's plan asked about while the run goes on; and a plan's step
#   that may change. At 1280 and 390 wide, light and dark
#   (HASKAP_TEST_SHOTS, driving).
# Used by: pytest (scripts/run_tests.py collects it). The run is a folder written as the host leaves
#   it (tests/ui/test_run_changes.py _two_steps); nothing reaches a provider and nothing runs.

from __future__ import annotations

import json
import os

import pytest

from harness.haskap_agents import driving
from harness.host import live_driving
from harness.ui import host_runs, run_changes
from tests.support.shots import shots_folder
from tests.ui.test_conversation_run_haskap_ui import _conversation, pytestmark  # noqa: F401
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_run_changes import _two_steps

SHOTS = shots_folder("driving")
CARD = """const c = await until(() => document.querySelector('[data-part=run-proposal][data-status]'), 20000);
  return {title: c.querySelector('b').innerText, changes: [...c.querySelectorAll('[data-part=plan-changes] li')].map(x => x.innerText),
    text: c.innerText, buttons: [...c.querySelectorAll('button')].map(b => b.innerText), status: c.dataset.status,
    says: c.closest('.np-msg').innerText, side: document.documentElement.scrollWidth > innerWidth + 1}"""
NOTES = "return [...document.querySelectorAll('[data-part=run-note]')].map(n => n.innerText)"


def _shots(page, name):
    for w, h in ((1280, 860), (390, 844)):
        page.size(w, h)
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.js("await new Promise(r => setTimeout(r, 300)); const c = document.querySelector('[data-part=run-proposal]');"
                    " if (c) c.scrollIntoView({block: 'center', behavior: 'instant'}); await new Promise(r => setTimeout(r, 200)); return 1")
            assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1"), (name, w)
            if SHOTS.name:
                page.shot(SHOTS / f"{name}-{w}-{scheme}.png")
    page.call("Emulation.setEmulatedMedia", features=[])
    page.size(1280, 860)


# The side panel says which version of the plan runs: a changed one is a new version, listed with what
#   changed, by whom and why, in Activity too, and the one before it still shows its graph.
def _versions(page, changed: bool) -> None:
    page.js("document.querySelector('[data-part=ws-open]').click();"
            " await until(() => document.querySelectorAll('[data-part=run-step]').length, 20000); return 1", timeout=40)
    if not changed:
        # (A run of a plan never changed says the plan's own version; one of no plan says none.)
        assert page.js("return document.querySelector('[data-part=run-versions]').hidden")
        assert page.js("""const b = document.createElement('div'), v = {versions: [{n: 0, version: '2', change: null}]};
            crVersions(b, {v: {...v, plan: {}}}); return [b.innerText || b.textContent, b.hidden]""") == ["Plan version 2", False]
        return
    said = page.js("""const b = document.querySelector('[data-part=run-versions]'); b.querySelector('details').open = true;
        return [b.querySelector('summary').innerText, [...b.querySelectorAll('li')].map(l => [l.dataset.version, l.innerText])]""")
    assert said[0] == "Plan version 1.1" and [v for v, _ in said[1]] == ["1.1", "1"], said
    assert "Leave out “Run the tests”" in said[1][0][1] and "Changed by you" in said[1][0][1], said
    assert "The first step ran them already." in said[1][0][1] and "As it was started" in said[1][1][1], said
    page.js("document.querySelector('[data-part=run-version-show]').click();"
            " await until(() => document.querySelectorAll('[data-part=run-was] .g-node').length > 3, 20000); return 1", timeout=40)
    was = page.js("""return [document.querySelector('[data-part=run-was]').innerText.split('\\n')[0],
        document.querySelector('[data-part=run-steps]').hidden]""")
    assert was[0].startswith("The plan as it was in version 1.") and was[1], was
    _shots(page, "versions")
    page.js("document.querySelector('[data-part=run-version-now]').click(); return 1")
    assert page.js("return !document.querySelector('[data-part=run-steps]').hidden && document.querySelector('[data-part=run-was]').hidden")
    page.js("[...document.querySelectorAll('[data-part=ws-tab]')].find(t => t.dataset.tab === 'activity').click();"
            " await until(() => document.querySelector('[data-event=plan_version]'), 20000); return 1", timeout=40)
    assert "Plan version 1.1: Leave out “Run the tests”" in page.js("return document.querySelector('[data-event=plan_version]').innerText")


@pytest.mark.parametrize("answer,status,note", [
    ("approve", "approved", "✓ You changed the plan: Leave out “Run the tests”"),
    ("not_now", "not_now", "· You kept the plan")])
def test_haskap_asks_about_a_change_and_the_answer_goes_on(journey, tmp_path, monkeypatch, answer,
                                                           status, note):
    from tests.support import planner_standin

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    run = _two_steps(state.host_runs_root, "host-20261221-110000-dddddd")
    wf = json.loads((run / "host" / "workflow.json").read_text(encoding="utf-8"))
    first, last = [n["id"] for n in wf["nodes"] if n["type"] in ("entry", "agent")][:2]
    (run / "host" / "status.json").write_text(json.dumps(
        {"status": "paused", "reason": "plan", "node": last, "trail": [first]}), encoding="utf-8")
    live_driving.log(run, {"at": first, "kind": "note", "to": last, "note": "The cookie is now sid.",
                           "words": "The cookie was renamed."})
    live_driving.log(run, {"at": first, "kind": "on", "words": "The login works again."})
    rec = run_changes.propose_plan(run, {"at": first, "next": last, "trail": [first]}, [
        {"kind": "drop", "step": last, "name": "Run the tests"},
        {"kind": "redo", "step": first, "name": "Fix the bug", "note": "Keep the old cookie name."}][
            :1 if answer == "approve" else 2], "The first step ran them already.")
    went = []
    monkeypatch.setattr(host_runs, "resume", lambda state, rid, body: went.append(rid) or (202, {"ok": True}))
    planner_standin.install(monkeypatch).queue += [[("text", "Hello.")]]
    page = _page(journey, tmp_path)
    try:
        cid = _conversation(page, run)
        assert driving._say(cid, None, run.name, "The first step ran them already.", rec["id"])
        page.js("if (typeof npRefresh === 'function') npRefresh();"
                " await until(() => document.querySelector('[data-part=run-proposal] [data-decision=approve]'), 30000); return 1", timeout=40)
        card = page.js(CARD)
        assert card["title"] == "Change the plan" and card["buttons"] == ["Change it", "Keep the plan"], card
        assert card["changes"][0] == "Leave out “Run the tests”", card
        assert "The run is paused until you answer." in card["text"], card
        assert "The first step ran them already." in card["says"], card
        # (No second card to resume it past the question.)
        assert not page.js("return !!document.querySelector('[data-scenario=paused]')")
        assert "Needs you" in page.js("return document.querySelector('[data-part=ws-open]').innerText")
        notes = page.js(NOTES)
        assert any("Haskap left a note for" in n and "“The cookie is now sid.”" in n for n in notes), notes
        assert any(n.startswith("✓ Haskap checked") and n.endswith("The login works again.") for n in notes), notes
        _shots(page, f"asks-{answer}")
        page.js(f"document.querySelector('[data-part=run-proposal] [data-decision={answer}]').click();"
                f" await until(() => document.querySelector('[data-part=run-proposal]').dataset.status === '{status}', 20000);"
                " await until(() => [...document.querySelectorAll('[data-part=run-note]')].some(n => /the plan/.test(n.innerText)), 20000); return 1", timeout=50)
        assert note in page.js(NOTES), page.js(NOTES)
        assert went == [run.name]
        _versions(page, answer == "approve")
        assert not page.errors, page.errors
    finally:
        page.close()
    now = json.loads((run / "host" / "workflow.json").read_text(encoding="utf-8"))
    assert (last in [n["id"] for n in now["nodes"]]) is (answer == "not_now")


# A change to a route's own plan is asked about while the run runs: the card names the route that
# waits, the run says it needs you, and the answer reaches the route without a resume.
def test_a_change_to_a_route_is_asked_about_while_the_run_runs(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import planner
    from harness.host import workflow as hw
    from harness.host.runs import describe
    from tests.haskap_agents.test_haskap_agents import TASK
    from tests.support import planner_standin

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    run = _two_steps(state.host_runs_root, "host-20261221-110000-ffffff", "running")
    wf = planner.plan_to_workflow(TASK, [
        {"n": 1, "entry": "gitleaks", "entry_point": "scan", "does": "Scan the page", "route": "Page"},
        {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "Scan the API", "route": "API"}])
    (run / "host" / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    (run / "host" / "status.json").unlink()
    (run / "host" / "live.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    monkeypatch.setattr(host_runs, "_drives", lambda pid, rid: True)
    assert describe(run)["state"] == "running"
    fork = next(n for n in wf["nodes"] if n["type"] == "routes")
    at = fork["routes"][0]["start"]
    (run / "host" / "driving").mkdir()
    live_driving.held(run, 7)
    rec = run_changes.propose_plan(run, {"at": at, "next": hw.JOIN, "trail": [at], "n": 7, "route": "Page",
                                         "path": [fork["id"], fork["routes"][0]["id"]]},
                                   [{"kind": "redo", "step": at, "name": "Scan the page",
                                     "note": "Scan the styles too."}], "The styles were left out.")
    monkeypatch.setattr(host_runs, "resume", lambda *a: pytest.fail("the run was running"))
    planner_standin.install(monkeypatch).queue += [[("text", "Hello.")]]
    page = _page(journey, tmp_path)
    try:
        cid = _conversation(page, run)
        assert driving._say(cid, None, run.name, "The styles were left out.", rec["id"])
        page.js("if (typeof npRefresh === 'function') npRefresh();"
                " await until(() => document.querySelector('[data-part=run-proposal] [data-decision=approve]'), 30000); return 1", timeout=40)
        card = page.js(CARD)
        assert "The route Page waits for your answer." in card["text"] and not card["side"], card
        assert "Needs you" in page.js("return document.querySelector('[data-part=ws-open]').innerText")
        [row] = [r for r in host_runs.listing(state)["runs"] if r["run_id"] == run.name]
        assert (row["state"], row["asking"]) == ("running", 1)
        _shots(page, "asks-route")
        page.js("document.querySelector('[data-part=run-proposal] [data-decision=approve]').click();"
                " await until(() => document.querySelector('[data-part=run-proposal]').dataset.status === 'approved', 20000); return 1", timeout=30)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert json.loads((run / "host" / "driving" / "7.answer.json").read_text(encoding="utf-8")) == {"go": "change"}
    assert live_driving.take_route(run, at) == {"after": at, "to": at}


# On the plan card, a later step that hangs on what the earlier ones find says it may change.
def test_a_step_that_may_change_says_so_on_the_plan(journey, tmp_path, monkeypatch):
    from tests.haskap_agents.test_haskap_agents import TASK
    from tests.support import planner_standin

    plan = [dict(TASK["plan"][0], expected=True), dict(TASK["plan"][1], expected=True)]
    planner_standin.install(monkeypatch).queue += [
        [("call", "propose_task", {**TASK, "plan": plan}), ("text", "Proposed.")]]
    monkeypatch.setattr("harness.haskap_agents.planner.install_problems", lambda doc, steps: [])
    page = _page(journey, tmp_path)
    try:
        page.js("const r = await post('/api/agents/planner', {request: 'Fix it', connection: '"
                + planner_standin.CONNECTION + "'}); location.hash = '#planner/' + r.id;"
                " await until(() => document.querySelector('[data-part=plan-steps] li'), 30000); return 1", timeout=60)
        said = page.js("return [...document.querySelectorAll('[data-part=plan-steps] > ol > li, [data-part=plan-steps] ol.plan-steps > li')].map(l => !!l.querySelector('[data-part=plan-step-expected]'))")
        assert said[:2] == [False, True], "the first step is always firm"
        if SHOTS.name:
            page.shot(SHOTS / "plan-1280-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()
