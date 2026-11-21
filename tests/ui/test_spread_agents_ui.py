# tests/ui/test_spread_agents_ui.py
# Purpose: Spread models on Agents and workflows on the real page (page/myagents.js;
#   harness.haskap_agents.spread): each agent card has its own Spread pill; hovering it or
#   focusing it shows what it does with the agent's models in order (Escape hides it); clicking
#   toggles it ("Spread" on, dimmed "Spread off"), saved with the person's settings and kept
#   through a reload; the general switch at the top (not a pill: role=switch, "Spread models · On
#   for all agents") turns Spread off for every agent (the pills inactive, each keeping its own
#   setting) and back on, with its own explanation on hover and focus; View agent shows a built-in
#   agent's default roster ("Critic's models, in order") built from the connected plans, never a
#   pay-per-use model, and goes back to it after an edit; with nothing connected it says so
#   plainly. Light and dark, 1280 and 390, no sideways scroll; screenshots with HASKAP_TEST_SHOTS.
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (the
#   six-connection world of tests/ui/test_model_picker.py).

from __future__ import annotations

import pytest

from harness.haskap_agents import spread
from harness.runtime import agent_profiles as ap
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import _hover, _media, pytestmark, six  # noqa: F401

SHOTS = shots_folder("spread-agents")

CARDS = """await until(() => document.querySelector('#agent-card-critic [data-part=agent-spread]')
  && document.getElementById('aw-spread-general'), 30000);
const cards = [...document.querySelectorAll('#aw-agents [data-part=agent-card]')];
const sw = document.getElementById('aw-spread-general');
return {cards: cards.map(c => { const p = c.querySelector('[data-part=agent-spread]');
    return {id: c.id.replace('agent-card-', ''), pill: !!p, pressed: p && p.getAttribute('aria-pressed'),
      inactive: p && p.dataset.inactive, text: p && p.innerText.trim(), label: p && p.getAttribute('aria-label')}; }),
  sw: {role: sw.getAttribute('role'), checked: sw.getAttribute('aria-checked'), text: sw.innerText.replace(/\\s+/g, ' ').trim(),
    label: sw.getAttribute('aria-label'), pill: sw.classList.contains('aw-pill')},
  top: document.querySelector('[data-part=spread-bar]').getBoundingClientRect().top
    < document.getElementById('aw-agents').getBoundingClientRect().top,
  side: document.documentElement.scrollWidth > innerWidth + 1}
"""

TIP = """const t = [...document.querySelectorAll('[data-part=spread-tip]')].filter(x => x.isConnected && x.getClientRects().length);
if (!t.length) return null;
const r = t[0].getBoundingClientRect();
return {n: t.length, text: [...t[0].children].map(c => c.innerText).join(' '), role: t[0].getAttribute('role'),
  inside: r.left >= 0 && r.right <= innerWidth + 1 && r.top >= 0 && r.bottom <= innerHeight + 1,
  described: (document.querySelector('[aria-describedby="' + t[0].id + '"]') || {}).dataset}"""


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def _open(page, w):
    signin.open_signed_in(page, w, "/#agent-profiles")
    return page.js(CARDS)


def _tip(page):
    return page.js("await until(() => [...document.querySelectorAll('[data-part=spread-tip]')].some(x => x.isConnected), 5000);"
                   + TIP)


def _away(page):
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=2, y=2)
    page.js("if (document.activeElement) document.activeElement.blur(); return 1")


# The words a pill's tooltip says of agent ``a``'s models, from the library's roster.
def _in_order(rows):
    return ", ".join(f"{i} {r['name']} · {r['plan']}" + (", pay per use" if r["paid"] else "")
                     for i, r in enumerate(rows, 1))


# Every card has its pill, on by default; hovering and focusing show what it does with the
# agent's models in order; a click toggles it, saved and kept through a reload; the general
# switch at the top turns every agent off (pills inactive, keeping their own settings) and on.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_each_card_s_pill_and_the_general_switch(six, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        got = _open(page, six)
        ids = [c["id"] for c in got["cards"]]
        assert ids[0] == "haskap" and "critic" in ids and "researcher" in ids, ids
        assert all(c["pill"] and c["pressed"] == "true" and c["text"] == "Spread" for c in got["cards"]), got
        assert next(c for c in got["cards"] if c["id"] == "critic")["label"] == "Spread models for Critic"
        # The general switch: off at first (the person never turned it on), at the top, no pill.
        assert got["sw"] == {"role": "switch", "checked": "false", "text": "Spread models · Off for all agents",
                             "label": "Spread models for all agents", "pill": False}, got["sw"]
        assert got["top"] and not got["side"], got
        assert all(c["inactive"] == "true" for c in got["cards"]), got
        # Turned on for all.
        page.click("#aw-spread-general")
        page.js("await until(() => document.getElementById('aw-spread-general').getAttribute('aria-checked') === 'true', 10000); return 1")
        assert ap.spread_choice() is True
        got = page.js(CARDS)
        assert got["sw"]["text"] == "Spread models · On for all agents", got["sw"]
        assert all(c["inactive"] == "false" for c in got["cards"]), got
        # Hover the Critic's pill: what it does and its models in order, from its roster.
        lib = page.js("return await api('/api/agents/library')")
        critic = next(a for a in lib["agents"] if a["id"] == "critic")
        assert critic["roster"], critic
        _hover(page, "#agent-card-critic [data-part=agent-spread]")
        tip = _tip(page)
        want = ("Spread models is on for Critic. Its models, in order: " + _in_order(critic["roster"])
                + ". With Spread on, Critic takes the first one whose model family no other agent in the conversation is using.")
        assert tip["text"].startswith(want), (tip, want)
        assert tip["n"] == 1 and tip["role"] == "tooltip" and tip["inside"], tip
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"pill-tip-on-{width}-{scheme}.png")
        _media(page, "light")
        _away(page)
        assert page.js(TIP) is None
        # Keyboard focus shows it too; Escape hides it.
        page.js("document.querySelector('#agent-card-critic [data-part=agent-spread]').focus(); return 1")
        assert _tip(page)["text"].startswith("Spread models is on for Critic.")
        page.press("Escape")
        assert page.js(TIP) is None
        # Click: off for the Critic, said in its tooltip; saved.
        page.click("#agent-card-critic [data-part=agent-spread]")
        page.js("await until(() => document.querySelector('#agent-card-critic [data-part=agent-spread]').getAttribute('aria-pressed') === 'false', 10000); return 1")
        assert ap.spread_agent("critic") is False and ap.spread_agent("reviewer") is True
        got = page.js(CARDS)
        off = next(c for c in got["cards"] if c["id"] == "critic")
        assert off["text"] == "Spread off", off
        assert _tip(page)["text"].startswith(
            "Spread models is off for Critic: it always uses the first available model on its list.")
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"pill-off-{width}-{scheme}.png")
        _media(page, "light")
        _away(page)
        # Kept through a reload.
        got = _open(page, six)
        assert next(c for c in got["cards"] if c["id"] == "critic")["pressed"] == "false"
        assert got["sw"]["checked"] == "true"
        # The switch off: every pill inactive, each keeping its own setting.
        _hover(page, "#aw-spread-general")
        assert _tip(page)["text"].startswith("Spread models is on for all agents.")
        page.click("#aw-spread-general")
        page.js("await until(() => document.getElementById('aw-spread-general').getAttribute('aria-checked') === 'false', 10000); return 1")
        assert ap.spread_choice() is False and ap.spread_agent("critic") is False
        tip = _tip(page)
        assert tip["text"].startswith("Spread models is off for all agents.") and "keeps its own setting" in tip["text"], tip
        got = page.js(CARDS)
        assert all(c["inactive"] == "true" for c in got["cards"]), got
        assert {c["id"]: c["pressed"] for c in got["cards"]}["critic"] == "false"
        assert all(c["pressed"] == "true" for c in got["cards"] if c["id"] != "critic"), got
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"switch-off-{width}-{scheme}.png")
        _media(page, "light")
        _away(page)
        # A pill's tooltip says Spread is off for all now.
        _hover(page, "#agent-card-haskap [data-part=agent-spread]")
        assert _tip(page)["text"].startswith("Spread models is off for all agents right now")
        _away(page)
        # Back on: the pills are active again with the states they kept.
        page.click("#aw-spread-general")
        page.js("await until(() => document.getElementById('aw-spread-general').getAttribute('aria-checked') === 'true', 10000); return 1")
        got = page.js(CARDS)
        assert all(c["inactive"] == "false" for c in got["cards"]), got
        assert {c["id"]: c["pressed"] for c in got["cards"]}["critic"] == "false"
        assert all(c["pressed"] == "true" for c in got["cards"] if c["id"] != "critic"), got
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"switch-on-{width}-{scheme}.png")
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        assert not page.errors, page.errors
    finally:
        page.close()


ROSTER = """await until(() => document.querySelector('.modal.aw-doc [data-part=agent-roster]'), 15000);
const s = document.querySelector('.modal.aw-doc [data-part=agent-roster]');
const reset = s.querySelector('[data-part=agent-roster-reset]'), note = s.querySelector('[data-part=agent-roster-default]');
return {rows: [...s.querySelectorAll('[data-part=agent-roster-row]')].map(r => r.dataset.ref),
  text: s.innerText, head: s.querySelector('h4').innerText,
  none: (s.querySelector('[data-part=agent-roster-none]') || {}).innerText || '',
  note: note && !note.hidden ? note.innerText : '', reset: !!reset && !reset.hidden,
  side: document.documentElement.scrollWidth > innerWidth + 1}"""


# View agent of the Critic: its default roster, from the connected plans, in order and over
# several families, with no pay-per-use model, said to follow what is connected; after an edit
# "Use the default list" puts it back.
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
        # The card's model line is its first model.
        line = page.js("return document.querySelector('#agent-card-critic .aw-model').innerText")
        assert line.startswith(critic["roster"][0]["name"] + " · "), line
        page.click("#agent-card-critic [data-part=view-agent]")
        got = page.js(ROSTER)
        assert got["head"] == "Critic’s models, in order" and got["rows"] == want, got
        assert "pay per use" not in got["text"] and got["note"].startswith("Its default list"), got
        assert not got["reset"] and not got["side"], got
        page.js("document.activeElement.blur(); return 1")
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"default-roster-{width}-{scheme}.png")
        _media(page, "light")
        # Remove the first: the person's list now, kept; Use the default list puts it back.
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{want[0]}'] [data-part=agent-roster-remove]")
        page.js(f"await until(() => document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]').length === {len(want) - 1}, 15000); return 1")
        assert [spread.ref_of(r) for r in ap.guest_roster_saved("critic")] == want[1:]
        got = page.js(ROSTER)
        assert got["reset"] and not got["note"], got
        page.click(".modal.aw-doc [data-part=agent-roster-reset]")
        page.js(f"await until(() => document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]').length === {len(want)}, 15000); return 1")
        got = page.js(ROSTER)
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
  const blend = (el, own) => { let layers = []; for (let e = el; e; e = e.parentElement) layers.unshift(rgba(getComputedStyle(e).backgroundColor));
    if (own) layers.push(rgba(own));
    const c = layers.reduce((b, f) => [0, 1, 2].map(i => f[i] * f[3] + b[i] * (1 - f[3])), ground);
    return 'rgb(' + c.map(Math.round).join(', ') + ')'; };
  const ink = e => 'rgb(' + rgba(getComputedStyle(e).color).slice(0, 3).join(', ') + ')';
  const on = document.querySelector('#agent-card-haskap [data-part=agent-spread]');
  const off = document.querySelector('#agent-card-critic [data-part=agent-spread]');
  const track = document.querySelector('#aw-spread-general .aw-switch-track');
  const words = document.querySelector('#aw-spread-general .aw-switch-words b');
  return {on: blend(on), card: blend(on.parentElement), onInk: ink(on), ring: getComputedStyle(on).boxShadow,
    off: blend(off), offInk: ink(off), track: blend(track), bar: blend(track.parentElement),
    words: ink(words), wordsOn: blend(words)}"""


# The pills and the switch read in every built-in theme, light and dark: the pill's own fill and
# inset ring stand apart from its card, its words readable; the dimmed "Spread off" still
# readable; the switch's track, on, stands apart from its bar and its label is readable.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_pills_and_the_switch_read_in_every_theme(six, tmp_path, scheme):  # noqa: F811
    from tests.ui.test_theme_styles_ui import BUILTIN, _contrast

    ap.set_spread_choice(True)
    spread.set_takes_part("critic", False)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    got = {}
    try:
        _media(page, scheme)
        _open(page, six)
        page.js("await until(() => window.HaskapAppearance, 30000); return 1")
        for theme in BUILTIN:
            page.js(f"HaskapAppearance.choose({theme!r}); await new Promise(r => setTimeout(r, 150)); return 1")
            got[theme] = page.js(THEMED)
            if theme in ("graphite", "neon", "terminal"):
                _shot(page, f"theme-{theme}-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for theme, g in got.items():
        assert "inset" in g["ring"] or _contrast(g["on"], g["card"]) >= 1.15, (theme, scheme, g)
        assert _contrast(g["onInk"], g["on"]) >= 4.5, (theme, scheme, g)
        assert _contrast(g["offInk"], g["off"]) >= 3, (theme, scheme, g)
        assert _contrast(g["track"], g["bar"]) >= 1.3, (theme, scheme, g)
        assert _contrast(g["words"], g["wordsOn"]) >= 4.5, (theme, scheme, g)


# Nothing free connected (no plan or local model): a built-in agent's list is empty and says so
# plainly, on its card, in View agent and in its pill's tooltip.
def test_an_empty_default_roster_says_why(six, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spread, "default_options", lambda rts=None: [])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _open(page, six)
        line = page.js("return document.querySelector('#agent-card-critic .aw-model').innerText")
        assert line == "No plan or local model connected yet", line
        _hover(page, "#agent-card-critic [data-part=agent-spread]")
        assert "It has no models yet: no plan or local model is connected." in _tip(page)["text"]
        _away(page)
        page.click("#agent-card-critic [data-part=view-agent]")
        got = page.js(ROSTER)
        assert got["rows"] == [] and got["none"].startswith(
            "None yet: no plan or local model is connected"), got
        _shot(page, "empty-roster-1280-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()
