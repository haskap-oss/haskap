# tests/ui/test_plan_spread_ui.py
# Purpose: Checks the plan card's Spread models switch in a real Chrome (page/plan.js hostPlanSpread,
#   POST /api/agents/c/<id>/spread): it is off when a plan is proposed, says the steps run on the
#   model the person picked, and no step names another model though one is connected; turned on, a
#   step moves to a model of another family and says so, and Start gives the run that model; off
#   again, everything is as before; an earlier version's card has no switch; Spread models' mark (the
#   woven knot of the agents' pills) is before its name and a spread step's word; phone width, light
#   and dark.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's; nothing reaches a provider and `harness host` is never
# started. HASKAP_TEST_SHOTS names a directory for screenshots (its "plan-spread" folder).

from __future__ import annotations

import json

import pytest

from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import _media
from tests.ui.test_plan_versions_ui import (  # noqa: F401 - the fixtures
    CHROME,
    change,
    open_at,
    pw,
    ready,
    start,
    world,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("plan-spread")
LOCAL = "local/qwen3-coder"

CARD = """const c = document.querySelector('#plan-card'), s = c.querySelector('[data-part=plan-spread]');
  const b = s && s.querySelector('[data-part=plan-spread-switch]'), m = c.querySelectorAll('[data-part=plan-step-model]');
  return {on: b && b.getAttribute('aria-checked'), name: b && b.getAttribute('aria-label'), said: s && s.querySelector('.plan-spread-said').innerText,
    models: [...m].map(x => x.innerText), mods: (c.querySelector('[data-part=plan-modifiers]') || {}).innerText || '',
    marks: [...c.querySelectorAll('.plan-spread-mark')].map(x => {
      const p = x.querySelector('path'), r = x.getBoundingClientRect();
      return {at: x.parentElement.dataset.part || x.parentElement.className, knot: p.getAttribute('d') === awSpreadPath(), hidden: x.getAttribute('aria-hidden'),
        w: Math.round(r.width), ink: getComputedStyle(p).stroke === getComputedStyle(x.parentElement).color, first: x.parentElement.textContent}; }),
    start: !c.querySelector('[data-part=plan-start]').disabled, side: document.documentElement.scrollWidth > innerWidth + 1}"""


# Presses the switch and waits until the card is drawn again with it ``on``. Returns: CARD.
def press(page, on: bool) -> dict:
    page.click("#plan-card [data-part=plan-spread-switch]")
    page.js(f"""await until(() => {{ const b = document.querySelector('#plan-card [data-part=plan-spread-switch]');
        return b && !b.disabled && b.getAttribute('aria-checked') === '{str(on).lower()}'
          && document.querySelector('#plan-card #plan-start'); }}, 20000); return 1""")
    return page.js(CARD)


# Presses the switch while every change of the card is watched: it is changed in place, never emptied
# or said to be read again, its graph is the same one, and the switch
# stays under the pointer, with the focus.
def pressed_in_place(page) -> dict:
    page.js("""const c = document.querySelector('#plan-card');
        c.querySelector('[data-part=plan-spread-switch]').scrollIntoView({block: 'center'});
        await new Promise(r => setTimeout(r, 300));
        const w = window.watched = {graph: c.querySelector('.g-host'), low: 1e9, words: false, high: c.offsetHeight,
          at: c.querySelector('[data-part=plan-spread-switch]').getBoundingClientRect().top, on: true};
        const look = () => { if (!w.on) return; w.low = Math.min(w.low, c.offsetHeight);
          w.words = w.words || !!c.querySelector('.plan-loading'); requestAnimationFrame(look); };
        look(); return 1""")
    press(page, True)
    return page.js("""await new Promise(r => setTimeout(r, 300)); const w = window.watched; w.on = false;
        const c = document.querySelector('#plan-card'), b = c.querySelector('[data-part=plan-spread-switch]');
        return {shrank: w.high - w.low, words: w.words, graph: !!w.graph && c.querySelector('.g-host') === w.graph,
          moved: Math.round(Math.abs(b.getBoundingClientRect().top - w.at)),
          focus: document.activeElement === b}""")


# Saves the screenshot ``name``, when a directory for them is named.
def shot(page, name: str) -> None:
    if SHOTS.name:
        page.shot(SHOTS / f"{name}.png")


# Saves the card's switch in light and dark as ``name``.
def shots(page, name: str) -> None:
    page.js("document.querySelector('[data-part=plan-spread]').scrollIntoView({block: 'center'}); return 1")
    for scheme in ("light", "dark"):
        _media(page, scheme)
        shot(page, f"{name}-{scheme}")
    _media(page, "light")


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_a_plan_runs_on_the_model_picked_until_spread_is_turned_on(pw, tmp_path, monkeypatch, width, height):  # noqa: F811
    from harness.haskap_agents import hosting, spread
    from tests.support import planner_standin

    mine = planner_standin.CONNECTION
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [mine, LOCAL])
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")
    monkeypatch.setattr(spread.assign_steps, "__kwdefaults__",
                        {"works": lambda s, r: True, "calls": lambda s: s["entry"] != "gitleaks"})
    cid = start(pw)
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        open_at(page, pw, cid, 1)
        page.js("wfChoose('text'); return 1")
        got = page.js(CARD)
        assert got["on"] == "false" and got["name"] == "Spread models" and got["start"], got
        assert got["said"] == f"The steps run on {spread.name_of(mine)}, the model you picked.", got
        assert got["models"] == [] and "Spread" not in got["mods"] and not got["side"], got
        assert got["marks"] == [{"at": "plan-spread-name", "knot": True, "hidden": "true", "w": 14, "ink": True,
                                 "first": "Spread models"}], got["marks"]
        shots(page, f"off-{width}")
        got = press(page, True)
        assert got["said"] == "On for this plan: its steps, and Haskap’s reviews, may use models of other families.", got
        assert got["models"] == [f"Model: {spread.name_of(LOCAL)} · spread"] and "Spread models" in got["mods"], got
        assert got["start"] and not got["side"], got
        assert [(m["at"], m["knot"], m["ink"], m["w"]) for m in got["marks"]] == [
            ("plan-step-spread", True, True, 11), ("plan-spread-name", True, True, 14)], got["marks"]
        shots(page, f"on-{width}")
        page.js("document.querySelector('[data-part=plan-step-model]').scrollIntoView({block: 'center'}); return 1")
        shot(page, f"step-{width}-light")
        got = press(page, False)
        assert got["models"] == [] and "Spread" not in got["mods"], got
        # On again, and a change to the plan before it is started keeps it; the earlier card is read
        # only, with no switch.
        page.js("wfChoose('graph'); await until(() => document.querySelector('#plan-card .g-node'), 20000); await new Promise(r => setTimeout(r, 900)); return 1")
        seen = pressed_in_place(page)
        assert seen["shrank"] <= 1 and not seen["words"] and seen["graph"], seen
        assert seen["moved"] <= 1 and seen["focus"], seen
        change(page, pw, cid, 2)
        ready(page, 2)
        assert page.js(CARD)["on"] == "true"
        assert page.js("return document.querySelectorAll('[data-part=plan-spread]').length") == 1
        page.click("#plan-card #plan-start")
        page.js("await until(async () => ((await api('/api/agents/c/' + view.id)).runs || []).length, 20000); return 1")
        argv = pw["started"][-1]
        mods = json.loads(argv[argv.index("--modifiers") + 1] if "--modifiers" in argv
                          else next(a for a in argv if a.startswith("--modifiers=")).split("=", 1)[1])
        assert LOCAL in [m["settings"].get("model") for m in mods if m["kind"] == "model"], mods
        assert not page.errors, page.errors
    finally:
        page.close()
