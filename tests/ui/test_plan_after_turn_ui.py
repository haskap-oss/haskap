# tests/ui/test_plan_after_turn_ui.py
# Purpose: Checks in a real Chrome that a version of the plan is shown once the turn that proposed it is
#   over, never while Haskap still works on it (page/plan.js hostPlanWaits): meanwhile its line says it
#   is writing the plan and the version before stays open, not to be started; a page opened mid-turn
#   shows the same; the new card eases in and the one before collapses only then; a stopped or failed
#   turn that did propose a plan still shows it; the Workspace panel lists it at the same time.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's (tests/support/planner_standin.py); nothing reaches a
# provider. HASKAP_TEST_SHOTS names a directory for screenshots (its "plan-after-turn" folder).

from __future__ import annotations

import json

import pytest

from tests.journeys.test_ui_journey import CHROME
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_plan_versions_ui import cards, open_at, pw, ready, start, task  # noqa: F401 - pw is the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("plan-after-turn")
# What the page shows while Haskap still works: its steps' words, each card, the panel's versions.
NOW = """const say = [...document.querySelectorAll('[data-part=np-agent-working][data-agent=haskap] .np-line')].slice(0, 1).map(s => s.innerText.replace(/\\s+/g, ' ').trim());
  const c = [...document.querySelectorAll('.plan-card[data-flow=host]')], go = document.querySelector('.plan-card #plan-start');
  return {say, cards: c.map(x => [Number(x.dataset.version), x.dataset.collapsed !== 'true']), start: go && !go.disabled,
    panel: [...document.querySelectorAll('[data-part=ws-plan] li[data-version]')].map(x => Number(x.dataset.version)),
    tab: !!document.querySelector('[data-part=ws-tab][data-tab=workflow]')}"""


# Haskap's turn proposes version n, then keeps working until the gate is set; then it says so (or ends
# as end says).
def propose(page, w, cid: str, n: int, gate: str, end: tuple = ()) -> None:
    w["standin"].queue.append([("call", "propose_task", task(n)), ("wait", gate), end or ("text", f"Done. Version {n} adds it.")])
    page.js(f"const r = await post('/api/agents/c/{cid}/say', {{text: {json.dumps('Add a pause menu.')}}});"
            " if (!r.accepted) throw new Error(JSON.stringify(r)); npRefresh(); return 1")
    # (The version is on the record already, though its turn is not over.)
    page.js(f"await until(async () => ((await api('/api/agents/c/{cid}')).task || {{}}).version === {n}, 20000);"
            " await until(() => document.querySelector('[data-part=np-agent-working] .np-line'), 20000);"
            " await new Promise(r => setTimeout(r, 2600)); return 1")


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# Version 2 is held until its turn is over, on a page that was open and on one opened meanwhile.
def test_a_version_comes_when_its_turn_is_over(pw, tmp_path):  # noqa: F811
    cid = start(pw)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        open_at(page, pw, cid, 1)
        page.js("wsOpen('workflow'); return 1")
        propose(page, pw, cid, 2, "two")
        during = page.js(NOW)
        shot(page, "writing-version-2.png")
        # Opened mid-turn: version 1 still open, read only, and nothing of version 2.
        page.reload()
        page.js("await until(() => document.querySelector('.plan-card [data-part=plan-workflow-graph] svg'), 40000);"
                " await new Promise(r => setTimeout(r, 500)); wsOpen('workflow'); await new Promise(r => setTimeout(r, 500)); return 1", timeout=60)
        opened = page.js(NOW)
        pw["standin"].gate("two").set()
        ready(page, 2)
        after, panel = cards(page), page.js(NOW)["panel"]
        said = page.js("return document.querySelector('[data-part=np-messages]').innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert during["say"] and during["say"][0].startswith("Writing the plan"), during
    assert during["cards"] == [[1, True]] and not during["start"], during
    assert during["panel"] == [1], during
    assert opened["cards"] == [[1, True]] and not opened["start"] and opened["panel"] == [1], opened
    assert opened["say"][0].startswith("Writing the plan"), opened
    assert [(c["v"], c["open"], c["start"]) for c in after] == [(1, False, False), (2, True, True)], after
    assert panel == [2, 1] and "Version 2 adds it" in said, (panel, said)


# The first plan too: no card and no Plan tab until the turn is over; one the person stopped shows the
# plan it did propose, and so does one that failed.
@pytest.mark.parametrize("ends", ["stopped", "failed"])
def test_a_turn_that_did_not_finish_still_shows_its_plan(pw, tmp_path, ends):  # noqa: F811
    from harness.haskap_agents import planner
    from tests.support import planner_standin

    pw["standin"].queue.append([("text", "What kind of game?")])
    cid = planner.start("Build me a game.", planner_standin.CONNECTION)["id"]
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, pw, f"/#planner/{cid}")
        page.js("await until(() => document.querySelector('[data-part=np-messages] .np-msg'), 30000); return 1", timeout=60)
        propose(page, pw, cid, 1, "one", ("fail", "it was cut off") if ends == "failed" else ())
        during = page.js(NOW)
        if ends == "failed":
            pw["standin"].gate("one").set()
        else:
            page.js(f"await post('/api/agents/c/{cid}/stop', {{}}); npRefresh(); return 1")
        page.js("await until(() => document.querySelector('#failed-turn') && document.querySelector('#plan-card[data-version=\"1\"]'), 30000); return 1", timeout=60)
        after = cards(page)
        shot(page, f"{ends}-with-its-plan.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert during["cards"] == [] and not during["tab"] and during["say"][0].startswith("Writing the plan"), during
    assert [(c["v"], c["open"]) for c in after] == [(1, True)], after
