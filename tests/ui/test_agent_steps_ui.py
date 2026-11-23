# tests/ui/test_agent_steps_ui.py
# Purpose: Checks a person's saved agent as a workflow step on the real page, in Chrome at a
#   desktop's width and a phone's (390 px): the Proposed plan card's graph draws the step as an
#   agent card like any other, with the agent's name and "Your agent" (page/graph.js, harness.ui.
#   plan_graph); its side panel names it with its version; "The workflow in words" and the plan's
#   steps name it ("your agent Secret Spotter", "Your agent, version 1 · runs on Claude Code").
#   On Agents and workflows, View details' Used in lists the saved workflow with a step it does;
#   Delete names that workflow before deleting; once deleted, the workflow's View workflow and
#   its graph show the step as missing. Nothing scrolls sideways.
# Used by: pytest browser runs. Haskap's turns are the fake host sessions of tests/haskap_agents
#   calling its real tools; nothing reaches a provider. HASKAP_TEST_SHOTS names a directory for
#   screenshots (its "agent-steps" folder).

from __future__ import annotations

import pytest

from harness.catalog import custom
from harness.haskap_agents import catalog_view, planner, workflow_recipes
from harness.record import saved_workflows
from tests.haskap_agents.test_agent_steps import AGENT, STEPS, USE
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("agent-steps")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# Every entry counts as installed here: what is installed is this computer's, not the test's.
@pytest.fixture
def here(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.entries import install

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    return world


# The plan card's graph draws the step done by the person's agent as an agent card with its name
# and "Your agent"; its side panel names it and its version; the words and the plan's steps name
# it too.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_graph_draws_a_saved_agent_step(here, tmp_path, size):
    from tests.support.browser import Page

    mine = custom.create(AGENT)
    op, _made = opener([[("call", "propose_task", {**USE, "plan": STEPS}),
                         ("text", ("Here's the plan: Superpowers builds it, your Secret Spotter "
                                  "reviews it."))]])
    v = planner.start("Fix my login bug, and have my Secret Spotter review it", CLAUDE,
                      opener=op)
    assert v["plan"][1]["saved_agent"]["id"] == mine.id, v.get("error")
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    try:
        signin.open_signed_in(page, here, f"/#planner/{v['id']}")
        page.js("""await until(() => document.querySelector('#plan-card [data-part=plan-workflow-graph] svg [data-saved-agent]'), 60000);
            await new Promise(r => setTimeout(r, 600)); return 1""", timeout=90)
        got = page.js("""const c = document.getElementById('plan-card');
            const g = c.querySelector('[data-part=plan-workflow-graph] [data-saved-agent]');
            g.scrollIntoView({block: 'center'});
            const step = c.querySelector('[data-part=plan-steps] li[data-saved-agent]');
            const words = c.querySelector('details.plan-wf-words'); words.open = true;
            return {id: g.dataset.savedAgent, kind: g.dataset.kind, missing: g.dataset.missing || '',
                    text: [...g.querySelectorAll('text')].map(t => t.textContent).join(' | '),
                    aria: g.getAttribute('aria-label'),
                    step: step.innerText, stepPart: step.querySelector('[data-part=plan-step-saved-agent]').innerText,
                    words: c.querySelector('[data-part=plan-workflow-steps] li[data-saved-agent]').innerText,
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        _shot(page, f"plan-graph-{size}.png")
        panel = page.js("""const g = document.querySelector('#plan-card [data-part=plan-workflow-graph] [data-saved-agent]');
            g.dispatchEvent(new MouseEvent('click', {bubbles: true}));
            const p = await until(() => { const x = document.querySelector('#plan-card [data-part=graph-details]');
              return x && !x.hidden && x.dataset.node === g.dataset.node ? x : null; }, 10000);
            return {h3: p.querySelector('h3').innerText, text: p.innerText,
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        _shot(page, f"plan-graph-panel-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["id"] == mine.id and got["kind"] == "agent" and not got["missing"], got
    assert "Secret Spotter" in got["text"] and "Your agent" in got["text"], got["text"]
    assert "Secret Spotter" in got["aria"] and "Your agent" in got["aria"], got["aria"]
    assert got["step"].startswith("Secret Spotter"), got["step"]
    assert got["stepPart"] == "Your agent, version 1 · runs on Claude Code", got["stepPart"]
    assert "your agent Secret Spotter" in got["words"], got["words"]
    assert got["wide"] <= got["win"] + 1, got
    assert panel["h3"] == "Secret Spotter", panel
    assert "Your agent, version 1" in panel["text"] and "reviews the fix for secrets" in panel["text"]
    assert panel["wide"] <= panel["win"] + 1, panel


# Agents and workflows: View details' Used in lists the saved workflow with a step the agent
# does; Delete names that workflow before deleting it; once deleted, View workflow says the step
# is missing, and so does its graph.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_used_in_delete_warns_and_the_workflow_shows_the_step_missing(here, tmp_path, size):
    from tests.support.browser import Page

    mine = custom.create(AGENT)
    steps, why = catalog_view.check_plan(STEPS)
    assert not why, why
    rec = saved_workflows.save(
        workflow_recipes.workflow_of_steps("Secret review", "Build, then my review.", steps),
        name="Secret review", description="Build, then my review.",
        steps=workflow_recipes.plan_steps(steps))
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    try:
        signin.open_signed_in(page, here, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-agents'), 30000); return 1")
        page.js(f"""const c = await until(() => document.getElementById('agent-card-{mine.id}'), 15000);
            c.querySelector('[data-part=view-details]').click();
            await until(() => document.querySelector('[data-part=details-used-in]'), 15000); return 1""")
        used = page.js("""const u = document.querySelector('[data-part=details-used-in]').innerText;
            document.querySelector('.modal [data-part=pop-close]').click();
            await until(() => !document.querySelector('.modal'), 5000); return u""")
        page.js(f"""document.querySelector('#agent-card-{mine.id} [data-part=view-agent]').click();
            await until(() => document.getElementById('agent-delete'), 10000); return 1""")
        page.click("#agent-delete")
        dialog = page.js("""const d = await until(() => document.querySelector('[data-part=agent-delete-dialog]'), 5000);
            return {text: d.innerText, used: (d.querySelector('[data-part=agent-delete-used-in]') || {}).innerText || '',
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        _shot(page, f"delete-warns-{size}.png")
        page.click("#agent-delete-confirm")
        page.js(f"await until(() => !document.getElementById('agent-card-{mine.id}'), 10000); return 1")
        page.click("#aw-tab-workflows")
        page.js(f"""const c = await until(() => document.getElementById('workflow-card-{rec['id']}'), 15000);
            c.querySelector('.aw-does').click();
            await until(() => document.querySelector('.modal.aw-graph [data-part=workflow-graph] svg [data-saved-agent]'), 30000);
            await new Promise(r => setTimeout(r, 400)); return 1""")
        graph = page.js("""const g = document.querySelector('.modal.aw-graph [data-part=workflow-graph] [data-saved-agent]');
            return {missing: g.dataset.missing || '', state: g.dataset.state,
                    text: [...g.querySelectorAll('text')].map(t => t.textContent).join(' | '),
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        _shot(page, f"workflow-missing-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert used == "Secret review (a workflow)", used
    assert dialog["used"] == ("The workflow “Secret review” uses it. Once it is deleted, that "
                              "workflow shows its step as missing and cannot be used until you "
                              "restore it."), dialog
    assert dialog["wide"] <= dialog["win"] + 1, dialog
    assert custom.get(mine.id) is None
    assert graph["missing"] == "true" and graph["state"] == "blocked", graph
    assert "Secret Spotter" in graph["text"] and "missing" in graph["text"], graph["text"]
    assert graph["wide"] <= graph["win"] + 1, graph
    [row] = [r for r in workflow_recipes.listing() if r["id"] == rec["id"]]
    assert "was deleted" in row["steps"][1]["saved_agent"]["missing"]
