# tests/ui/test_agent_models_ui.py
# Purpose: Every agent's models, in order, on Agents & workflows on the real page
#   (page/myagents.js awRoster; harness.haskap_agents.spread), in a world like the owner's (Claude
#   and ChatGPT plans, Kimi and more connected: tests/ui/test_model_picker.py's six): the page has
#   no menu for how agents work together and no Spread models of its own (it is the chat's, under In
#   this chat, and the plan's); View agent of every agent (Haskap, every built-in agent, an agent of
#   the person's), opened from its card, from a link after a fresh load and from a workflow step
#   that is an agent, shows its models in order and Add a model. A built-in agent's default roster,
#   never a pay-per-use model, goes back to its default after an edit; an empty one says why. 1280 and
#   390, no sideways scroll; screenshots with HASKAP_TEST_SHOTS (folder agent-models).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted.

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat, spread
from harness.runtime import agent_profiles as ap
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import pytestmark, six  # noqa: F401

SHOTS = shots_folder("agent-models")
BUILT_IN = ["critic", "red-team", "assumptions", "reviewer", "novelty"]

TOP = """await until(() => document.querySelector('#agent-card-critic') && document.getElementById('agents-new-main'), 30000);
const head = document.querySelector('.aw-head');
return {buttons: [...head.querySelectorAll('button')].map(b => b.id), spread: /spread models|how agents work together/i.test(document.getElementById('thread').innerText),
  switches: document.querySelectorAll('#profiles-page [role=switch]').length, side: document.documentElement.scrollWidth > innerWidth + 1}"""

SHEET = """await until(() => document.querySelector('.modal.aw-doc [data-part=agent-roster] h4'), 15000);
const s = document.querySelector('.modal.aw-doc [data-part=agent-roster]');
const h = s.querySelector('h4');
const reset = s.querySelector('[data-part=agent-roster-reset]'), note = s.querySelector('[data-part=agent-roster-default]');
return {head: h.innerText, spread: /spread/i.test(document.querySelector('.modal.aw-doc .sheet').innerText),
  rows: [...s.querySelectorAll('[data-part=agent-roster-row]')].map(r => r.dataset.ref),
  text: s.innerText, add: !!s.querySelector('[data-part=agent-roster-add]'),
  none: (s.querySelector('[data-part=agent-roster-none]') || {}).innerText || '',
  lead: !!s.querySelector('.aw-roster-lead'),
  paras: [...s.querySelectorAll('p')].filter(x => !x.hidden && x.innerText.trim()).map(x => x.innerText.trim()),
  note: note && !note.hidden ? note.innerText : '', reset: !!reset && !reset.hidden,
  side: document.documentElement.scrollWidth > innerWidth + 1}"""


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def _open(page, w):
    signin.open_signed_in(page, w, "/#agent-profiles")
    return page.js(TOP)


def _close(page):
    page.js("const m = document.querySelector('.modal.aw-doc'); if (m) m.querySelector('[data-part=pop-close]').click();"
            " await until(() => !document.querySelector('.modal.aw-doc'), 5000); return 1")


def _view(page, aid):
    page.click(f"#agent-card-{aid} [data-part=view-agent]")
    return page.js(SHEET)


# View agent of every agent (Haskap, each built-in agent, an agent of the person's) shows its
# models in order, as Haskap's (rows, Add a model), and nothing about Spread models. Opened from the
# card, and from a link (awOpenAgent, as Haskap's links and a saved agent's do) after a fresh load. The
# page's top holds its tabs and the New agent button only.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_view_agent_of_every_agent_shows_its_models(six, tmp_path, width, height):  # noqa: F811
    from harness.catalog import custom
    from tests.planning.test_custom_agents import EXPERIMENTER

    mine = custom.create({**EXPERIMENTER, "name": "Experiment runner"})
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        assert _open(page, six) == {
            "buttons": ["aw-tab-agents", "aw-tab-workflows", "agents-new-main", "agents-new-more"],
            "spread": False, "switches": 0, "side": False}
        lib = page.js("return await api('/api/agents/library')")
        by = {a["id"]: a for a in lib["agents"]}
        assert set(BUILT_IN) <= set(by) and "haskap" in by and mine.id in by, list(by)
        assert set(BUILT_IN) == set(groupchat.GUESTS), "every built-in agent is checked"
        for aid in ["haskap", *BUILT_IN, mine.id]:
            a = by[aid]
            got = _view(page, aid)
            assert got["head"] == a["name"] + "’s models, in order", (aid, got)
            assert not got["spread"] and got["add"] and not got["lead"] and not got["side"], (aid, got)
            assert all(len(p) <= 60 for p in got["paras"]), (aid, got["paras"])
            assert got["rows"] == [r["ref"] for r in a["roster"]], (aid, got)
            if aid != mine.id:
                # Claude, ChatGPT and Kimi connected: Haskap's and every built-in agent's list
                # holds models.
                assert got["rows"], (aid, got)
            if aid == "critic":
                _shot(page, f"view-agent-{aid}-{width}.png")
            _close(page)
        # A fresh load, then a link opens View agent (awOpenAgent).
        for aid in ("critic", "haskap", mine.id):
            signin.open_signed_in(page, six, "/")
            page.js("await until(() => typeof awOpenAgent === 'function', 30000);"
                    f" awOpenAgent({aid!r}); return 1")
            got = page.js(SHEET)
            assert got["head"] == by[aid]["name"] + "’s models, in order", (aid, got)
            assert got["rows"] == [r["ref"] for r in by[aid]["roster"]], (aid, got)
            _close(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent shown inside a workflow (a step that is one of the agents listed) opens its View agent
# from View workflow, with its models; a step that is no listed agent has no link.
def test_an_agent_inside_a_workflow_opens_its_view_agent(six, tmp_path, monkeypatch):  # noqa: F811
    from harness.ui import agents_page

    flow = {"id": "planner-0000000000000001", "name": "Check a change", "by": "@you", "does": "", "model": "",
            "steps": [{"name": "Critic", "does": "Critiques the plan", "agent": "critic"},
                      {"name": "Codex", "does": "Writes the change", "agent": "codex"}],
            "checks": ["You approve the result"], "delivers": ["The change"], "graph": None}
    monkeypatch.setattr(agents_page, "workflows", lambda state, you="@you": [dict(flow)])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _open(page, six)
        lib = page.js("return await api('/api/agents/library')")
        assert [s["agent"] for s in lib["workflows"][0]["steps"]] == ["critic", ""], lib["workflows"]
        page.click("#aw-tab-workflows")
        page.click(f"#workflow-card-{flow['id']} [data-part=view-workflow]")
        links = page.js("await until(() => document.querySelector('[data-part=workflow-doc]'), 10000);"
                        " return [...document.querySelectorAll('[data-part=workflow-step-agent]')].map(b => b.getAttribute('aria-label'))")
        assert links == ["View agent Critic"], links
        page.click("[data-part=workflow-step-agent]")
        got = page.js("await until(() => document.querySelectorAll('.modal.aw-doc').length === 2, 10000);" + SHEET)
        assert got["head"] == "Critic’s models, in order" and got["rows"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# View agent of the Critic: its default roster, from the connected plans, in order and over
# several families, with no pay-per-use model, said in one short line; after an edit "Use the
# default list" puts it back.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_view_agent_shows_a_built_in_agent_s_default_roster(six, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _open(page, six)
        lib = page.js("return await api('/api/agents/library')")
        critic = next(a for a in lib["agents"] if a["id"] == "critic")
        want = [r["ref"] for r in critic["roster"]]
        assert critic["follows_default"] and len(want) >= 2, critic
        assert not any(r["paid"] for r in critic["roster"]), critic["roster"]
        assert len({spread.family(x) for x in want}) >= 2, want
        assert spread.family(want[0]) != "anthropic", "a family other than Haskap's (Claude) first"
        line = page.js("return document.querySelector('#agent-card-critic .aw-model').innerText")
        assert line.startswith(critic["roster"][0]["name"] + " · "), line
        got = _view(page, "critic")
        assert got["rows"] == want, got
        assert "pay per use" not in got["text"] and got["note"] == "Default list, from the plans you’ve connected.", got
        assert not got["reset"] and not got["side"], got
        # Remove the first: the person's list now, kept; Use the default list puts it back.
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{want[0]}'] [data-part=agent-roster-remove]")
        page.js(f"await until(() => document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]').length === {len(want) - 1}, 15000); return 1")
        assert [spread.ref_of(r) for r in ap.guest_roster_saved("critic")] == want[1:]
        got = page.js(SHEET)
        assert got["reset"] and not got["note"], got
        page.click(".modal.aw-doc [data-part=agent-roster-reset]")
        page.js(f"await until(() => document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]').length === {len(want)}, 15000); return 1")
        got = page.js(SHEET)
        assert got["rows"] == want and not got["reset"] and got["note"], got
        assert ap.guest_roster_saved("critic") is None
        assert not page.errors, page.errors
    finally:
        page.close()


# Nothing free connected (no plan or local model): a built-in agent's list is empty and says so
# plainly, on its card and in View agent.
def test_an_empty_default_roster_says_why(six, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spread, "default_options", lambda rts=None: [])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _open(page, six)
        line = page.js("return document.querySelector('#agent-card-critic .aw-model').innerText")
        assert line == "No plan or local model connected yet", line
        got = _view(page, "critic")
        assert got["rows"] == [] and got["none"].startswith(
            "None yet: no plan or local model is connected"), got
        _shot(page, "empty-roster-1280-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# Only paid API keys connected: a default list never uses them, so the card says that instead of
# claiming nothing is connected.
def test_api_keys_only_say_so_on_a_guests_card():
    from harness.ui import agents_page

    assert agents_page._guest_model([], True, True) == agents_page.GUEST_API_ONLY
    assert agents_page._guest_model([], True, False) == agents_page.GUEST_NONE
    assert agents_page._guest_model([], False, True) == agents_page.GUEST_MODEL
