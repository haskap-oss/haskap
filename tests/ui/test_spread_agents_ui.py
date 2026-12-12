# tests/ui/test_spread_agents_ui.py
# Purpose: Spread models on Agents and workflows on the real page (page/myagents.js;
#   harness.haskap_agents.spread), in a world like the owner's (Claude and ChatGPT plans, Kimi and
#   more connected: tests/ui/test_model_picker.py's six): no agent card has a Spread pill and there
#   is no switch card at the top; the toolbar row (the Agents and Workflows tabs and New agent)
#   holds one button, styled as the page's, reading "Spread models: On for all", "Off for all" or
#   "On for N of M", with a short description on hover and focus; clicking it sets every agent's
#   pill (mixed: all on). View agent of every agent (Haskap, every built-in agent, an agent of the
#   person's), opened from its card, from a link after a fresh load and from a workflow step that
#   is an agent, shows its models in order
#   (the roster, as Haskap's) with one small "Spread models" pill on that heading's line and no
#   lead paragraph; hovering or focusing the pill shows one paragraph; toggling it is saved
#   through a reload and counted by the button. A built-in agent's default roster, never a
#   pay-per-use model, goes back to its default after an edit; an empty one says why. Light and
#   dark, every built-in theme, 1280 and 390, no sideways scroll; screenshots with
#   HASKAP_TEST_SHOTS (folder spread-view-agent).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted.

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat, spread
from harness.runtime import agent_profiles as ap
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import _hover, _media, pytestmark, six  # noqa: F401

SHOTS = shots_folder("spread-view-agent")
BUILT_IN = ["critic", "red-team", "assumptions", "reviewer", "explainer", "researcher"]

TOP = """await until(() => document.getElementById('aw-together') && document.querySelector('#agent-card-critic'), 30000);
const b = document.getElementById('aw-together'), head = document.querySelector('.aw-head');
const tabs = head.querySelector('.tabs'), main = document.getElementById('agents-new-main');
const mid = e => { const r = e.getBoundingClientRect(); return (r.top + r.bottom) / 2; };
return {text: b.innerText.trim(), label: b.getAttribute('aria-label'), expanded: b.getAttribute('aria-expanded'), ghost: b.classList.contains('ghost'),
  inHead: b.closest('.aw-head') === head, besideNew: b.closest('.aw-tools') === main.closest('.aw-tools'),
  sameRow: Math.abs(mid(b) - mid(main)) < 4, rowWithTabs: Math.abs(mid(b) - mid(tabs)) < 12,
  height: Math.round(b.getBoundingClientRect().height), newHeight: Math.round(main.getBoundingClientRect().height),
  cardPills: document.querySelectorAll('.aw-card [data-part=agent-spread], .aw-card .aw-pill, .aw-card [data-part=agent-spread-pill], .aw-card .aw-spread-pill').length,
  switchCard: !!document.querySelector('[data-part=spread-bar], .aw-spread-bar, .aw-switch, [role=switch]#aw-spread-general'),
  above: (() => { const out = []; for (let e = head.previousElementSibling; e; e = e.previousElementSibling) out.push(e.innerText); return out.join(' '); })(),
  side: document.documentElement.scrollWidth > innerWidth + 1}"""

TIP = """const t = [...document.querySelectorAll('[data-part=spread-tip]')].filter(x => x.isConnected && x.getClientRects().length);
if (!t.length) return null;
const r = t[0].getBoundingClientRect();
return {n: t.length, paras: t[0].children.length, text: t[0].innerText.trim(), role: t[0].getAttribute('role'),
  inside: r.left >= 0 && r.right <= innerWidth + 1 && r.top >= 0 && r.bottom <= innerHeight + 1}"""

SHEET = """await until(() => document.querySelector('.modal.aw-doc [data-part=agent-roster] [data-part=agent-spread-pill]'), 15000);
const s = document.querySelector('.modal.aw-doc [data-part=agent-roster]');
const h = s.querySelector('h4'), p = s.querySelector('[data-part=agent-spread-pill]');
const hr = h.getBoundingClientRect(), pr = p.getBoundingClientRect();
const reset = s.querySelector('[data-part=agent-roster-reset]'), note = s.querySelector('[data-part=agent-roster-default]');
return {head: h.innerText, pill: p.innerText.trim(), pressed: p.getAttribute('aria-pressed'), label: p.getAttribute('aria-label'),
  sameLine: p.parentElement === h.parentElement && pr.top < hr.bottom && pr.bottom > hr.top,
  pillHeight: Math.round(pr.height),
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


def _tip(page):
    return page.js("await until(() => [...document.querySelectorAll('[data-part=spread-tip]')].some(x => x.isConnected), 5000);"
                   + TIP)


def _away(page):
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=2, y=2)
    page.js("if (document.activeElement) document.activeElement.blur(); return 1")


def _close(page):
    page.js("const m = document.querySelector('.modal.aw-doc'); if (m) m.querySelector('[data-part=pop-close]').click();"
            " await until(() => !document.querySelector('.modal.aw-doc'), 5000); return 1")


# Opens How agents work together. Returns: its panel: the Spread models switch's label and state,
#   the group chats' level marked, and whether it is within the window.
PANEL = """document.getElementById('aw-together').click();
const p = await until(() => document.querySelector('[data-part=agents-together-panel] #aw-spread-all') && document.querySelector('[data-part=agents-together-panel]'), 10000);
await new Promise(r => setTimeout(r, 200));
const sw = p.querySelector('#aw-spread-all'), r = p.getBoundingClientRect();
return {label: sw.querySelector('.switch-label').innerText.trim(), checked: sw.getAttribute('aria-checked'), role: sw.getAttribute('role'),
  level: (p.querySelector('[data-part=acting-all] [aria-checked=true]') || {dataset: {}}).dataset.level || '',
  text: p.innerText, inside: r.left >= 0 && r.right <= innerWidth + 1}"""


def _panel(page):
    page.js("const p = document.querySelector('[data-part=agents-together-panel]'); if (p) document.getElementById('aw-together').click();"
            " await until(() => !document.querySelector('[data-part=agents-together-panel]'), 5000); return 1")
    return page.js(PANEL)


def _view(page, aid):
    page.click(f"#agent-card-{aid} [data-part=view-agent]")
    return page.js(SHEET)


# The page's top: no switch card and no pill on any card; one button in the toolbar row, How agents
# work together, styled as the page's buttons, beside New agent; it opens a panel with Spread
# models' switch for every agent (On for all, Off for all, On for 5 of 7: mixed, then all on) and
# the group chats' level for every agent; each change said in the Saved line.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_toolbar_button_for_all_and_no_pills_on_the_cards(six, tmp_path, width, height):  # noqa: F811
    from harness.haskap_agents import acting

    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        got = _open(page, six)
        assert got["cardPills"] == 0 and not got["switchCard"], got
        assert "spread" not in got["above"].lower(), "nothing about Spread above the toolbar row"
        # (At phone width only its icons show; its name is its accessible name.)
        assert got["text"] == ("How agents work together" if width >= 1280 else ""), got
        assert got["label"] == "How agents work together" and got["expanded"] == "false", got
        assert got["ghost"] and got["inHead"] and got["besideNew"] and got["sameRow"], got
        assert got["height"] == got["newHeight"] and not got["side"], got
        if width >= 1280:
            assert got["rowWithTabs"], got
        panel = _panel(page)
        assert (panel["label"], panel["checked"], panel["role"]) == ("On for all", "true", "switch"), panel
        assert "Spread models" in panel["text"] and "In group chats" in panel["text"] and panel["inside"], panel
        assert panel["level"] == "ask", panel
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"page-top-{width}-{scheme}.png")
        _media(page, "light")
        # All on: off for all.
        page.click("#aw-spread-all")
        page.js("await until(() => document.querySelector('#aw-spread-all .switch-label').innerText.trim() === 'Off for all', 10000); return 1")
        assert not any(spread.state()["agents"].values())
        assert page.js("return document.getElementById('aw-spread-all').getAttribute('aria-checked')") == "false"
        # Said in the Saved line, as other changes on the page are.
        assert page.js("return (await until(() => document.querySelector('[data-part=custom-note] .saved-words'), 5000)).innerText") \
            == "Spread models is off for all agents."
        # All off: on for all.
        page.click("#aw-spread-all")
        page.js("await until(() => document.querySelector('#aw-spread-all .switch-label').innerText.trim() === 'On for all', 10000); return 1")
        assert all(spread.state()["agents"].values())
        # Group chats for every agent: Works with others (Haskap's: replies on its own).
        page.click("[data-part=acting-all-team]")
        page.js("await until(() => document.querySelector('[data-part=acting-all-team]').getAttribute('aria-checked') === 'true', 10000); return 1")
        levels = acting.state()["agents"]
        assert levels["haskap"] == "join" and {v for k, v in levels.items() if k != "haskap"} == {"team"}, levels
        # Mixed: the count, then all on.
        spread.set_takes_part("critic", False)
        spread.set_takes_part("reviewer", False)
        n = len(spread.state()["agents"])
        _open(page, six)
        panel = _panel(page)
        assert panel["label"] == f"On for {n - 2} of {n}" and panel["checked"] == "mixed", panel
        if width >= 1280:
            _shot(page, f"page-top-mixed-{width}-light.png")
        page.click("#aw-spread-all")
        page.js("await until(() => document.querySelector('#aw-spread-all .switch-label').innerText.trim() === 'On for all', 10000); return 1")
        assert all(spread.state()["agents"].values())
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# View agent of every agent (Haskap, each built-in agent, an agent of the person's) shows its
# models in order, as Haskap's (rows, Add a model), with the small pill on the heading's line and
# no lead paragraph; the pill's hover shows one paragraph. Opened from the card, and from a link
# (awOpenAgent, as Haskap's links and a saved agent's do) after a fresh load.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_view_agent_of_every_agent_shows_its_roster_and_the_pill(six, tmp_path, width, height):  # noqa: F811
    from harness.catalog import custom
    from tests.planning.test_custom_agents import EXPERIMENTER

    mine = custom.create({**EXPERIMENTER, "name": "Experiment runner"})
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _open(page, six)
        lib = page.js("return await api('/api/agents/library')")
        by = {a["id"]: a for a in lib["agents"]}
        assert set(BUILT_IN) <= set(by) and "haskap" in by and mine.id in by, list(by)
        assert set(BUILT_IN) == set(groupchat.GUESTS), "every built-in agent is checked"
        for aid in ["haskap", *BUILT_IN, mine.id]:
            a = by[aid]
            got = _view(page, aid)
            assert got["head"] == a["name"] + "’s models, in order", (aid, got)
            assert got["pill"] == "Spread models" and got["pressed"] == "true", (aid, got)
            assert got["label"] == "Spread models for " + a["name"], (aid, got)
            assert got["sameLine"] and got["pillHeight"] <= 30, (aid, got)
            assert got["add"] and not got["lead"] and not got["side"], (aid, got)
            assert all(len(p) <= 60 for p in got["paras"]), (aid, got["paras"])
            assert got["rows"] == [r["ref"] for r in a["roster"]], (aid, got)
            if aid != mine.id:
                # Claude, ChatGPT and Kimi connected: Haskap's and every built-in agent's list
                # holds models.
                assert got["rows"], (aid, got)
            # Its pill's description: one paragraph.
            page.js("document.activeElement && document.activeElement.blur(); return 1")
            _hover(page, f".modal.aw-doc #agent-spread-{aid}")
            tip = _tip(page)
            assert tip["paras"] == 1 and tip["inside"], (aid, tip)
            if aid == "haskap":
                assert tip["text"].startswith("When on, each step of Haskap’s plans tries to use a model of a different family"), tip
            else:
                assert tip["text"].startswith(f"When on, {a['name']} tries to use a model of a different family from every other agent"), tip
                assert "When off, it uses the first available model on its list." in tip["text"], tip
            if aid in ("critic", "haskap"):
                for scheme in ("light", "dark"):
                    _media(page, scheme)
                    _shot(page, f"view-agent-{aid}-tip-{width}-{scheme}.png")
                _away(page)
                for scheme in ("light", "dark"):
                    _media(page, scheme)
                    _shot(page, f"view-agent-{aid}-{width}-{scheme}.png")
                _media(page, "light")
            _away(page)
            _close(page)
        # Focus shows it too; Escape hides it.
        _view(page, "critic")
        page.js("document.querySelector('.modal.aw-doc #agent-spread-critic').focus(); return 1")
        assert _tip(page)["text"].startswith("When on, Critic tries")
        page.press("Escape")
        assert page.js(TIP) is None
        _close(page)
        # A fresh load, then a link opens View agent (awOpenAgent): the roster and pill are there.
        for aid in ("critic", "haskap", mine.id):
            signin.open_signed_in(page, six, "/")
            page.js("await until(() => typeof awOpenAgent === 'function', 30000);"
                    f" awOpenAgent({aid!r}); return 1")
            got = page.js(SHEET)
            assert got["head"] == by[aid]["name"] + "’s models, in order" and got["sameLine"], (aid, got)
            assert got["rows"] == [r["ref"] for r in by[aid]["roster"]], (aid, got)
            _close(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# Toggling an agent's pill in View agent is saved, counted by the button, and kept through a
# reload; Haskap's too.
def test_toggling_the_pill_is_saved_across_a_reload(six, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _open(page, six)
        n = len(spread.state()["agents"])
        _view(page, "critic")
        page.click(".modal.aw-doc #agent-spread-critic")
        page.js("await until(() => document.querySelector('#agent-spread-critic').getAttribute('aria-pressed') === 'false', 10000); return 1")
        assert ap.spread_agent("critic") is False and ap.spread_agent("reviewer") is True
        _close(page)
        assert _panel(page)["label"] == f"On for {n - 1} of {n}"
        _away(page)
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"view-agent-critic-off-1280-{scheme}.png")
        _media(page, "light")
        _close(page)
        _open(page, six)
        got = _view(page, "critic")
        assert got["pressed"] == "false", got
        _close(page)
        got = _view(page, "haskap")
        page.click(".modal.aw-doc #agent-spread-haskap")
        page.js("await until(() => document.querySelector('#agent-spread-haskap').getAttribute('aria-pressed') === 'false', 10000); return 1")
        assert not spread.takes_part("haskap")
        _close(page)
        _open(page, six)
        assert _view(page, "haskap")["pressed"] == "false"
        _close(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent shown inside a workflow (a step that is one of the agents listed) opens its View agent
# from View workflow, with its models and its pill; a step that is no listed agent has no link.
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
        assert got["head"] == "Critic’s models, in order" and got["sameLine"] and got["rows"], got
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


THEMED = """const cv = document.createElement('canvas'); cv.width = cv.height = 1; const cx = cv.getContext('2d', {willReadFrequently: true});
  const rgba = s => { cx.clearRect(0, 0, 1, 1); cx.fillStyle = '#000'; cx.fillStyle = s; cx.fillRect(0, 0, 1, 1);
    const d = cx.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const g = document.createElement('div'); g.style.background = 'var(--bg)'; document.body.append(g);
  const ground = rgba(getComputedStyle(g).backgroundColor).slice(0, 3); g.remove();
  const blend = el => { let layers = []; for (let e = el; e; e = e.parentElement) layers.unshift(rgba(getComputedStyle(e).backgroundColor));
    const c = layers.reduce((b, f) => [0, 1, 2].map(i => f[i] * f[3] + b[i] * (1 - f[3])), ground);
    return 'rgb(' + c.map(Math.round).join(', ') + ')'; };
  const ink = e => 'rgb(' + rgba(getComputedStyle(e).color).slice(0, 3).join(', ') + ')';
  const pill = document.querySelector('.modal.aw-doc [data-part=agent-spread-pill]');
  const all = document.getElementById('aw-together');
  return {pill: blend(pill), sheet: blend(pill.parentElement), pillInk: ink(pill), pressed: pill.getAttribute('aria-pressed'),
    border: getComputedStyle(pill).borderTopColor, dot: blend(pill.querySelector('.aw-spread-dot')),
    all: blend(all), allInk: ink(all)}"""


# The pill (on and off) and the button read in every built-in theme, light and dark.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_pill_and_the_button_read_in_every_theme(six, tmp_path, scheme):  # noqa: F811
    from tests.ui.test_theme_styles_ui import BUILTIN, _contrast

    spread.set_takes_part("critic", False)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    got = {}
    try:
        _media(page, scheme)
        _open(page, six)
        page.js("await until(() => window.HaskapAppearance, 30000); return 1")
        for theme in BUILTIN:
            page.js(f"HaskapAppearance.choose({theme!r}); await new Promise(r => setTimeout(r, 150)); return 1")
            for aid in ("haskap", "critic"):
                _view(page, aid)
                _away(page)
                got[(theme, aid)] = page.js(THEMED)
                if theme in ("graphite", "neon", "terminal") and aid == "critic":
                    _shot(page, f"theme-{theme}-{scheme}.png")
                _close(page)
        assert page.errors == [], page.errors
    finally:
        page.close()
    for (theme, aid), g in got.items():
        assert g["pressed"] == ("true" if aid == "haskap" else "false"), (theme, aid, g)
        assert _contrast(g["pillInk"], g["pill"]) >= (4.5 if aid == "haskap" else 3), (theme, scheme, aid, g)
        assert _contrast(g["allInk"], g["all"]) >= 4.5, (theme, scheme, g)
        if aid == "haskap":
            assert _contrast(g["dot"], g["pill"]) >= 1.3 or _contrast(g["pill"], g["sheet"]) >= 1.15, (theme, scheme, g)


# Nothing free connected (no plan or local model): a built-in agent's list is empty and says so
# plainly, on its card and in View agent, which still has its pill.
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
        assert got["pill"] == "Spread models" and got["sameLine"], got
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


# Opening How agents work together draws the Spread models switch in its state at once: it never
# flips (and slides) as the panel opens.
def test_the_switch_is_drawn_in_its_state_as_the_panel_opens(six, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _open(page, six)
        got = page.js("""const seen = [];
          new MutationObserver(ms => { for (const m of ms) if (m.target.id === 'aw-spread-all') seen.push(m.target.getAttribute('aria-checked')); })
            .observe(document.body, {attributes: true, subtree: true, attributeFilter: ['aria-checked']});
          document.getElementById('aw-together').click(); await new Promise(r => setTimeout(r, 400));
          return {seen, now: document.getElementById('aw-spread-all').getAttribute('aria-checked')}""")
        assert got == {"seen": [], "now": "true"}, got
    finally:
        page.close()
