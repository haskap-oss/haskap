# tests/ui/test_workflow_view_ui.py
# Purpose: Checks how a workflow is looked at in a real Chrome (page/workflow_view.js): its Graph, as every place
#   starts, or its Text, one choice made with the same switch on the Proposed plan card and in the Workspace panel's
#   Plan, changed in one and shown in both, kept when the page is opened again; what must be done or known before
#   starting is under the graph too, an install that is under way going on as the choice changes; and the text says what
#   runs at the same time and who leads whom by indenting it under a heading, as deep as it goes. Desktop and phone
#   width, light and dark, and right to left. (A run's Workflow: tests/ui/test_conversation_run_ui.py,
#   tests/ui/test_workspace_run_ui.py.)
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for screenshots (its
#   "workflow-view" folder).
#
# Haskap's turns are the stand-in planner's and installing is a stand-in: nothing reaches a provider or downloads.

from __future__ import annotations

import pytest

from tests.support import planner_standin, signin
from tests.support.browser import CHROME, Page
from tests.support.install_standin import InstallStandIn
from tests.support.shots import shots_folder
from tests.ui.test_plan_versions_ui import (  # noqa: F401 - the fixtures
    change,
    media,
    open_at,
    pw,
    ready,
    start,
    task,
    world,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("workflow-view")

# Each place's switch and what it shows: [where, pressed, a graph, the steps in words].
SHOWN = """return [['card', '#plan-card [data-part=plan-workflow]'], ['panel', '[data-part=ws-plan-flow]']].map(([k, at]) => { const b = document.querySelector(at);
  return b ? [k, [...b.querySelectorAll('[data-part=workflow-view] [aria-pressed=true]')].map(x => x.dataset.view).join(), b.querySelectorAll('.g-host .g-node').length > 0, b.querySelectorAll('[data-part=plan-steps] li[data-entry]').length] : [k]; })"""
# Waits until every place shows view ``%s``.
WAIT = """await until(() => ['#plan-card [data-part=plan-workflow]', '[data-part=ws-plan-flow]'].every(at => { const b = document.querySelector(at);
  return !b || b.querySelector('%s'); }), 20000); await new Promise(r => setTimeout(r, 500)); return 1"""
GRAPH, TEXT = WAIT % ".g-host .g-node", WAIT % "[data-part=plan-steps] li[data-entry]"


# Nothing scrolls sideways; a screenshot in light and dark with what ``at`` finds in view.
def _looks(page, name: str, at: str, width: int) -> None:
    for scheme in ("light", "dark"):
        media(page, scheme)
        page.js(f"document.querySelector({at!r}).scrollIntoView({{block: 'center'}}); await new Promise(r => setTimeout(r, 300)); return 1")
        wide = page.js("return [document.documentElement.scrollWidth - innerWidth, ...[...document.querySelectorAll('.plan-card, .cr-side-body')].map(b => b.scrollWidth - b.clientWidth)]")
        assert max(wide) <= 1, (name, scheme, wide)
        if SHOTS.name:
            page.screenshot(SHOTS / f"{name}-{scheme}-{width}.png", width)
    media(page)


@pytest.mark.parametrize("width", [1280, 390])
def test_one_choice_for_the_card_and_the_panel_kept_for_the_next_time(pw, tmp_path, width):  # noqa: F811
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=width, height=900)
    try:
        open_at(page, pw, cid, 1)
        change(page, pw, cid, 2)
        ready(page, 2)
        first = page.js(SHOWN)
        _looks(page, "card-graph", "#plan-card [data-part=workflow-view]", width)
        # Pressed on the card: the switch stays where it was, under the pointer and with the focus.
        page.js("const s = document.querySelector('#plan-card [data-part=workflow-view]'); s.scrollIntoView({block: 'center'}); window.__at = s.getBoundingClientRect().top; return 1")
        page.click("#plan-card [data-part=workflow-view] [data-view=text]")
        moved = page.js("await new Promise(r => setTimeout(r, 500)); return [document.querySelector('#plan-card [data-part=workflow-view]').getBoundingClientRect().top - window.__at, document.activeElement.dataset.view]")
        _looks(page, "card-text", "#plan-card [data-part=workflow-view]", width)
        page.click("[data-part=ws-open]")
        page.js(TEXT)
        words = page.js(SHOWN)
        _looks(page, "panel-text", "[data-part=ws-plan-flow] [data-part=workflow-view]", width)
        # Opened again: as it was left. Then Graph in the panel is the card's too.
        page.js("wsClose(); return 1")
        signin.open_signed_in(page, pw, f"/#planner/{cid}")
        page.js(TEXT, timeout=60)
        again = page.js(SHOWN)
        page.click("[data-part=ws-open]")
        page.js(TEXT)
        page.click("[data-part=ws-plan-flow] [data-part=workflow-view] [data-view=graph]")
        page.js(GRAPH)
        back = page.js(SHOWN)
        _looks(page, "panel-graph", "[data-part=ws-plan-flow] [data-part=workflow-view]", width)
        left = page.js("return [hostPlanGraphs.size, wsFlow.gkey !== '', document.querySelectorAll('.g-host').length]")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert first == [["card", "graph", True, 0], ["panel"]], first
    assert abs(moved[0]) <= 2 and moved[1] == "text", moved
    assert words == [["card", "text", False, 2], ["panel", "text", False, 2]], words
    assert again == [["card", "text", False, 2], ["panel"]], again
    assert back == [["card", "graph", True, 0], ["panel", "graph", True, 0]], back
    assert left == [1, True, 2], left


# Under the graph, a line for each step with something to do first, with what does it; in words it is on the step.
@pytest.mark.parametrize("width", [1280, 390])
def test_what_must_be_done_first_is_under_the_graph_too(pw, tmp_path, monkeypatch, width):  # noqa: F811
    from harness.haskap_agents import planner

    pw["standin"].queue.append([("call", "propose_task", task(2)), ("text", "Here is a plan.")])
    v = planner.start("Build me a playable Snake game in pygame.", planner_standin.CONNECTION)
    # (Uninstalled since: a plan is proposed of what is installed.)
    s = InstallStandIn(monkeypatch, tmp_path, ["gitleaks"], placed=["superpowers"])
    page = Page(tmp_path / "chrome", width=width, height=900)
    needs = """return [...document.querySelectorAll('#plan-card [data-part=plan-needs] > li')].map(l => [l.querySelector('b').innerText, l.querySelectorAll('[data-part=plan-step-install]').length, l.innerText])"""
    try:
        open_at(page, pw, v["id"], 1)
        before, waits = page.js(needs), page.js("return document.querySelector('#plan-card #plan-start').disabled")
        _looks(page, "needs-graph", "#plan-card [data-part=plan-needs]", width)
        page.click("#plan-card [data-part=plan-needs] [data-part=plan-step-install-button]")
        page.js("await until(() => /40%/.test(document.querySelector('#plan-card [data-part=plan-needs]').innerText), 30000); return 1", timeout=40)
        going = page.js(needs)
        # Looked at in words the same install goes on, on its step, and back under the graph again.
        page.js("document.querySelector('#plan-card [data-part=plan-step-install]').dataset.mine = '1'; return 1")
        page.click("#plan-card [data-part=workflow-view] [data-view=text]")
        there = page.js("const i = document.querySelector('#plan-card [data-part=plan-step-install]'); return [i.dataset.mine, i.closest('li').dataset.entry, /40%/.test(i.innerText), document.querySelectorAll('#plan-card [data-part=plan-needs]').length]")
        page.click("#plan-card [data-part=workflow-view] [data-view=graph]")
        page.js(GRAPH)
        here = page.js("const i = document.querySelector('#plan-card [data-part=plan-needs] [data-part=plan-step-install]'); return [i.dataset.mine, /40%/.test(i.innerText), document.querySelectorAll('#plan-card [data-part=plan-step-install]').length]")
        s.release("gitleaks")
        page.js("await until(() => document.querySelector('#plan-card #plan-start') && !document.querySelector('#plan-card #plan-start').disabled && !document.querySelector('#plan-card [data-part=plan-step-install]'), 30000); return 1", timeout=40)
        done = page.js("return document.querySelector('#plan-card [data-part=plan-needs]').hidden")
        assert not page.errors, page.errors
    finally:
        s.release_all()
        page.close()
    assert waits and len(before) == 1 and before[0][:2] == ["gitleaks", 1] and "Install" in before[0][2], before
    assert "40%" in going[0][2], going
    assert there == ["1", "gitleaks", True, 0] and here == ["1", True, 1], (there, here)
    assert done is True


# The text of a workflow whose parts go deeper than one: a route led by an agent whose member runs two
# things at the same time.
def test_the_text_indents_what_is_together_and_who_leads_whom(pw, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, pw, "/")
        got = page.js("""const at = (node, label, lead) => ({node, label, lead: lead || ''}), team = at('t', 'Shop', 'Claude Code');
            const steps = [['Plan', []], ['Cart', [team]], ['Card', [team, at('p', 'Pay')]], ['Bank', [team, at('p', 'Pay')]], ['Ship', [team, at('p', 'Send')]],
              ['Docs', [at('t', 'Docs', 'Claude Code')]], ['A', [at('q', 'A')]], ['B', [at('q', 'B')]], ['End', []]].map(([name, p]) => ({name, p}));
            const ol = document.createElement('ol'); ol.className = 'plan-steps'; ol.id = 'nest';
            wfOutline(ol, steps, s => s.p, s => { const li = document.createElement('li'); li.textContent = s.name; return li; }, s => s.name);
            const read = l => [...l.children].map(li => li.classList.contains('wf-group') ? [li.querySelector('.wf-group-h').textContent, ...[...li.querySelector('.wf-routes').children].map(r => [(r.querySelector(':scope > .wf-route-h') || {}).textContent || '', read(r.querySelector(':scope > ol'))])] : li.textContent);
            document.querySelector('main, .main, body').append(ol);
            const left = t => { const li = [...ol.querySelectorAll('li:not(.wf-group)')].find(x => x.textContent.startsWith(t)); return li.getBoundingClientRect().left; };
            const deep = () => ['Plan', 'Cart', 'Card', 'End'].map(left);
            const ltr = deep(); const out = read(ol); ol.dir = 'rtl'; const right = t => { const li = [...ol.querySelectorAll('li:not(.wf-group)')].find(x => x.textContent.startsWith(t)); return li.getBoundingClientRect().right; };
            const rtl = ['Plan', 'Cart', 'Card', 'End'].map(right); ol.remove(); return {out, ltr, rtl}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["out"] == [
        "Plan",
        ["Led by Claude Code", ["Shop", ["Cart", ["At the same time", ["Pay", ["Card", "Bank"]], ["Send", ["Ship"]]]]], ["", ["Docs"]]],
        ["At the same time", ["", ["A"]], ["", ["B"]]],
        "End"], got["out"]
    plan, cart, card, end = got["ltr"]
    assert plan == end and plan + 10 < cart < card - 10, got["ltr"]
    plan, cart, card, end = got["rtl"]
    assert plan == end and plan - 10 > cart > card + 10, got["rtl"]
