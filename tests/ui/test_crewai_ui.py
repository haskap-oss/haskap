# tests/ui/test_crewai_ui.py
# Purpose: crewAI where a person meets it, in a real Chrome at 1280 px and 390 px, light and dark:
#   its card on the Catalog's teams shelf, its View workflow (what it does, its pinned version and
#   licence, its risk in a word), its View graph for each entry point (the crew's hand-offs; a
#   person's own project), and a Proposed plan card whose step is crewAI. Nothing scrolls sideways
#   and each pop-up stays inside the window. With HASKAP_TEST_SHOTS set each is saved.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_catalog_pages_ui import _box, _overflows
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - a fixture
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("crewai")
CARD = "document.querySelector('[data-part=catalog-card][data-entry=crewai]')"


def test_its_card_workflow_and_graphs(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            for width, height in ((1280, 900), (390, 844)):
                page.size(width, height)
                card = page.js(f"""location.hash = '#catalog';
                    await until(() => !document.querySelector('.modal.cat-pop') && {CARD}, 15000);
                    document.querySelector('[data-part=catalog-tabs] [role=tab][data-tab=software]').click();
                    await until(() => {CARD} && !{CARD}.closest('[hidden]'), 15000);
                    {CARD}.scrollIntoView({{block: 'center'}});
                    await new Promise(r => setTimeout(r, 400));
                    return {{text: {CARD}.innerText,
                            group: {CARD}.closest('[data-group]')?.dataset.group || ''}}""")
                assert "crewAI" in card["text"] and "role-playing agents" in card["text"], card
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"card-{width}-{scheme}.png")
                page.js("location.hash = '#catalog/crewai'; return 1")
                sheet = page.js("""await until(() => document.querySelector(
                        '[data-part=entry-workflow-sheet] [data-part=catalog-credit] dd'), 15000);
                    await new Promise(r => setTimeout(r, 300));
                    return document.querySelector('[data-part=entry-workflow-sheet]').innerText""")
                assert "1.15.45" in sheet and "MIT" in sheet and "crewAIInc / crewAI" in sheet, sheet
                assert "R1" not in sheet
                box = _box(page)
                assert box["left"] >= 8 and box["right"] <= box["iw"] - 8, box
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"workflow-{width}-{scheme}.png")
                page.js("location.hash = '#catalog/crewai/graph'; return 1")
                nodes = page.js("""await until(() => document.querySelector(
                        '[data-part=entry-graph-sheet] .g-host [data-node="own:editor"]'), 15000);
                    await new Promise(r => setTimeout(r, 900));
                    return [...document.querySelectorAll('[data-part=entry-graph-sheet] [data-node]')]
                        .map(n => n.dataset.node)""")
                assert {"own:researcher", "own:analyst", "own:editor", "own:ask",
                        "own:manager", "own:planner", "own:tools"} <= set(nodes), nodes
                assert not _overflows(page), (scheme, width)
                if SHOTS.name:
                    page.shot(SHOTS / f"graph-report-{width}-{scheme}.png")
                nodes = page.js("""const s = document.querySelector('[data-part=catalog-graph-point]');
                    s.value = 'run'; s.dispatchEvent(new Event('change'));
                    await until(() => document.querySelector(
                        '[data-part=entry-graph-sheet] .g-host [data-node="own:collect"]'), 15000);
                    await new Promise(r => setTimeout(r, 900));
                    return [...document.querySelectorAll('[data-part=entry-graph-sheet] [data-node]')]
                        .map(n => n.dataset.node)""")
                assert {"own:load", "own:agents", "own:delegate", "own:you"} <= set(nodes), nodes
                if SHOTS.name:
                    page.shot(SHOTS / f"graph-run-{width}-{scheme}.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# A plan whose step is crewAI's report crew: the Proposed plan card names it with its credit and
# draws its workflow, Start run ready, at both widths in light and dark.
def test_a_plan_card_with_a_crewai_step(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.entries import install
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from harness.ui import host_runs
    from tests.haskap_agents.test_haskap_agents import opener
    from tests.support import signin
    from tests.support.browser import Page

    task = {"title": "Compare haskap varieties", "goal": "A sourced comparison of three varieties",
            "done_when": ["each claim names its source"], "kill_criteria": ["no sources found"],
            "assumptions": ["public growers' pages describe them"],
            "plan": [{"entry": "crewai", "entry_point": "report",
                      "does": "research and write the comparison with a crew"}]}
    op, _made = opener([[("call", "propose_task", task), ("text", "Here is a plan.")]])
    monkeypatch.setattr(broker, "session", op)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    ref = "claude-code/claude-opus-5-5"
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": ref, "route": "claude-code", "route_name": "Claude", "model": "claude-opus-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [ref])
    host_runs._REQUESTS.clear()
    from tests.support.standin import FULL, TOKEN

    state = world["state"]
    state.host_runs_root = tmp_path / "host-runs"
    state.github_connect(TOKEN)
    assert state.github_select(FULL).get("ok"), "the stand-in repository could not be chosen"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "berries"})
    page = Page(tmp_path / "chrome-plan", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("""const i = await until(() => document.getElementById('input'), 30000);
            await until(() => document.getElementById('planner-catalog'), 30000);
            i.value = 'Compare three haskap varieties'; i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => !document.getElementById('send').disabled, 30000);
            document.getElementById('send').click();
            await until(() => document.querySelector('#plan-card[data-flow=host] #plan-start'), 60000);
            await until(() => document.querySelector('#plan-card [data-part=plan-workflow-graph] svg'), 30000);
            await new Promise(r => setTimeout(r, 800)); return 1""", timeout=150)
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            for width, height in ((1280, 900), (390, 844)):
                page.size(width, height)
                card = page.js("""await new Promise(r => setTimeout(r, 500));
                    const c = document.getElementById('plan-card');
                    c.scrollIntoView({block: 'start'});
                    return {text: c.innerText, start: document.getElementById('plan-start').disabled,
                            wide: document.documentElement.scrollWidth > innerWidth + 1}""")
                assert "crewAI" in card["text"] and "Start run" in card["text"], card["text"]
                assert card["start"] is False and not card["wide"], (scheme, width)
                if SHOTS.name:
                    page.screenshot(SHOTS / f"plan-{width}-{scheme}.png", width=width)
        assert not page.errors, page.errors
    finally:
        page.close()
