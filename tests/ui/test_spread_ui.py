# tests/ui/test_spread_ui.py
# Purpose: The composer's Spread models pill and every agent's roster on the real page
#   (harness.haskap_agents.spread; page/composer.js, page/composer_models.js, page/myagents.js):
#   the pill hidden with one connection and shown with two or more, beside the model chip; a
#   toggle (aria-pressed) for one conversation only (set on the home, for the conversation it
#   starts; the general switch untouched, its tooltip pointing to Agents and workflows); a
#   roster edited in View agent (Add a model from the picker, the listed ones dimmed, reorder by
#   arrows and by drag, remove), saved at once; the quiet system line in a conversation when a
#   guest stays on its first model, and the join line when Spread picked; and the pill's chosen
#   state readable in every built-in theme, light and dark. Screenshots of the pill, the roster
#   editor and the system line at 1280 and 390, light and dark (HASKAP_TEST_SHOTS).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (the clients'
#   lists and Haskap's sessions are stand-ins: tests/ui/test_model_picker.py's worlds).

from __future__ import annotations

import json

import pytest

from harness.haskap_agents import groupchat, spread
from harness.runtime import agent_profiles as ap
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import (  # noqa: F401
    _media,
    _start,
    plan,
    pytestmark,
    six,
)
from tests.ui.test_theme_styles_ui import BUILTIN, _contrast

SHOTS = shots_folder("spread-models")
CLAUDE = "claude-code/claude-opus-5-5"
CHATGPT = "chatgpt/gpt-6-astra"
ROW = {"claude": {"route": "claude-code", "model": "anthropic/claude-opus-5-5"},
       "chatgpt": {"route": "chatgpt", "model": "openai/gpt-6-astra"}}

PILL = """
const b = await until(() => document.getElementById('box').haskapComposer
  && document.querySelector('#box [data-part=composer-model]:not([hidden])')
  && window.HaskapModelPicker && document.querySelector('#box [data-part=composer-spread]'), 30000);
await new Promise(r => setTimeout(r, 300));
const p = document.querySelector('#box [data-part=composer-spread]');
const chip = document.querySelector('#box [data-part=composer-model]');
const r = p.getBoundingClientRect(), c = chip.getBoundingClientRect();
return {hidden: p.hidden || !p.getClientRects().length, pressed: p.getAttribute('aria-pressed'),
  text: p.innerText.trim(), label: p.getAttribute('aria-label'), after: chip.nextElementSibling === p, title: p.title,
  besideChip: r.left >= c.right - 1 && Math.abs((r.top + r.bottom) / 2 - (c.top + c.bottom) / 2) < 6,
  side: document.documentElement.scrollWidth > innerWidth + 1}
"""


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# One connection: no pill (only the model chip). Two or more: the pill right after the chip.
def test_the_pill_hides_with_one_connection_and_shows_with_two(plan, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _start(page, plan)
        page.js("await until(() => window.HaskapModelPicker && document.querySelector('#box [data-part=composer-model]:not([hidden])'), 30000);"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        got = page.js("const p = document.querySelector('#box [data-part=composer-spread]');"
                      " return {exists: !!p, hidden: !p || p.hidden || !p.getClientRects().length}")
        assert got["hidden"], got
        assert not page.errors, page.errors
    finally:
        page.close()


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_pill_shows_with_two_connections_and_toggles(six, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, six)
        got = page.js(PILL)
        assert not got["hidden"] and got["after"] and got["besideChip"], got
        assert got["pressed"] == "false" and got["label"] == "Spread models", got
        assert (got["text"] == "Spread models") if width > 520 else got["text"] == "", got
        assert not got["side"], got
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"pill-off-{width}-{scheme}.png")
        _media(page, "light")
        assert got["title"].endswith("This conversation only. Your general setting is on Agents and workflows"), got
        page.click("#box [data-part=composer-spread]")
        page.js("await until(() => document.querySelector('#box [data-part=composer-spread]').getAttribute('aria-pressed') === 'true', 15000); return 1")
        assert ap.spread_choice() is False, "the home's pill is for the conversation it starts only"
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"pill-on-{width}-{scheme}.png")
        _media(page, "light")
        # Read again after a reload: the home shows the general switch (off).
        signin.open_signed_in(page, six, "/")
        assert page.js(PILL)["pressed"] == "false"
        # The general switch on (Agents and workflows): the home follows it.
        ap.set_spread_choice(True)
        signin.open_signed_in(page, six, "/")
        got = page.js(PILL)
        assert got["pressed"] == "true" and "This conversation only" in got["title"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# In a conversation the pill is that conversation's: on, a guest that finds no other family
# stays on its first model and a quiet line says so in the chat, as joining and leaving are said;
# a guest Spread placed on another family says it on its join line.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_pill_in_a_conversation_and_the_quiet_line(six, tmp_path, monkeypatch, width, height):  # noqa: F811
    planner_standin.install(monkeypatch)
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"]])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, six)
        # Set on the home, the pill is the conversation's it starts (sent with its first
        # message); the general switch stays off.
        page.js(PILL)
        page.click("#box [data-part=composer-spread]")
        page.js("await until(() => document.querySelector('#box [data-part=composer-spread]').getAttribute('aria-pressed') === 'true', 15000); return 1")
        # (Sent as the page's Send sends a fresh chat's first message: this world has no
        # repository chosen, so its box is held at the welcome's steps.)
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Check for secrets', connection: '"
                      + CLAUDE + "', spread: window.HaskapModelPicker.takeHomeSpread()}); location.hash = '#planner/' + r.id;"
                      " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id")
        assert page.js("return window.HaskapModelPicker.takeHomeSpread()") is None, "taken once"
        v = page.js(f"return await api('/api/agents/c/{cid}')")
        assert v["spread"] is True and ap.spread_choice() is False, v.get("spread")
        got = page.js(PILL)
        assert not got["hidden"] and got["pressed"] == "true", got
        # In the conversation the pill is its own: off and on again, the general switch untouched.
        page.click("#box [data-part=composer-spread]")
        page.js("await until(() => document.querySelector('#box [data-part=composer-spread]').getAttribute('aria-pressed') === 'false', 15000); return 1")
        assert page.js(f"return (await api('/api/agents/c/{cid}')).spread") is False
        page.click("#box [data-part=composer-spread]")
        page.js("await until(() => document.querySelector('#box [data-part=composer-spread]').getAttribute('aria-pressed') === 'true', 15000); return 1")
        v = page.js(f"return await api('/api/agents/c/{cid}')")
        assert v["spread"] is True and ap.spread_choice() is False, v.get("spread")
        groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT])
        groupchat.invite(cid, "reviewer", available=[CLAUDE, CHATGPT])
        notices = page.js("""if (typeof npRefresh === 'function') npRefresh();
            await until(() => document.querySelectorAll('[data-part=np-notice]').length >= 3, 20000);
            const n = [...document.querySelectorAll('[data-part=np-notice]')];
            n[n.length - 1].scrollIntoView({block: 'center'});
            return n.map(x => x.innerText.trim())""")
        astra, opus = spread.name_of(CHATGPT), spread.name_of(CLAUDE)
        assert notices[-3:] == [f"Critic joined · on {astra} (spread)", "Reviewer joined the conversation",
                                f"Reviewer stays on {opus}: no other model family it can use is connected"], notices
        style = page.js("""const n = [...document.querySelectorAll('[data-part=np-notice]')];
            return n.map(x => x.className + '|' + x.getAttribute('role'))""")
        assert len(set(style)) == 1 and style[0] == "np-notice|status", style
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"system-line-{width}-{scheme}.png")
        _media(page, "light")
        assert not page.errors, page.errors
    finally:
        page.close()


ROSTER = """
await until(() => document.querySelector('.modal.aw-doc [data-part=agent-roster]'), 15000);
const s = document.querySelector('.modal.aw-doc [data-part=agent-roster]');
return {rows: [...s.querySelectorAll('[data-part=agent-roster-row]')].map(r => r.dataset.ref),
  text: [...s.querySelectorAll('[data-part=agent-roster-row]')].map(r => r.querySelector('.aw-roster-words').innerText),
  none: (s.querySelector('[data-part=agent-roster-none]') || {}).innerText || '',
  said: (s.querySelector('[data-part=agent-roster-said]') || {}).innerText || '',
  head: s.querySelector('h4').innerText,
  side: document.documentElement.scrollWidth > innerWidth + 1}
"""


def _wait_rows(page, n):
    page.js(f"await until(() => document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]').length === {n}"
            " && /Saved/.test((document.querySelector('[data-part=agent-roster-said]') || {}).innerText || ''), 15000); return 1")


def _add(page, route, mid, before=None):
    # (The last menu has faded out first, as a person's next click finds it.)
    page.js("await until(() => !document.querySelector('[data-part=agent-roster-menu]'), 10000); return 1")
    page.click(".modal.aw-doc [data-part=agent-roster-add]")
    page.js("""await until(() => { const m = document.querySelector('[data-part=agent-roster-menu]:not([data-ui-menu=closing])');
        return m && m.dataset.ready === 'true' && m.querySelector('[data-part=composer-model-row]'); }, 20000); return 1""")
    page.js(f"""const m = document.querySelector('[data-part=agent-roster-menu]:not([data-ui-menu=closing])');
        const h = m.querySelector("[data-part=composer-model-section][data-route='{route}'] [data-part=composer-model-section-head]");
        if (h && h.getAttribute('aria-expanded') === 'false') h.click();
        await until(() => m.querySelector("[data-part=composer-model-section][data-route='{route}'] [data-part=composer-model-row][data-model='{mid}']"), 10000);
        return 1""")
    seen = page.js(before) if before else None
    page.click(f"[data-part=agent-roster-menu]:not([data-ui-menu=closing]) [data-part=composer-model-section][data-route='{route}'] "
               f"[data-part=composer-model-row][data-model='{mid}']")
    return seen


LISTED = """const m = document.querySelector('[data-part=agent-roster-menu]:not([data-ui-menu=closing])');
  const h = m.querySelector("[data-part=composer-model-section][data-route='chatgpt'] [data-part=composer-model-section-head]");
  if (h && h.getAttribute('aria-expanded') === 'false') h.click();
  await until(() => m.querySelector("[data-part=composer-model-row][data-listed=true]"), 10000);
  return [...m.querySelectorAll("[data-part=composer-model-row][data-listed=true]")].map(b => [b.dataset.model, b.getAttribute('aria-disabled'),
    b.querySelector('[data-part=composer-model-tag]').innerText])"""


# View agent of the Critic: its list emptied by the person says what it runs on; Add a model twice
# (the second time the first is dimmed "On the list"), reorder with the arrows and by dragging,
# remove; each change saved at once (the person's settings hold the guest's roster).
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_a_roster_is_edited_in_view_agent(six, tmp_path, width, height):  # noqa: F811
    spread.save_roster("critic", [])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, six, "/#agent-profiles")
        page.js("await until(() => document.querySelector('#agent-card-critic [data-part=view-agent]'), 30000); return 1")
        page.click("#agent-card-critic [data-part=view-agent]")
        got = page.js(ROSTER)
        assert got["rows"] == [] and "another model family than Haskap" in got["none"], got
        assert got["head"] == "Critic’s models, in order", got
        _add(page, "chatgpt", "openai/gpt-6-astra")
        _wait_rows(page, 1)
        listed = _add(page, "claude-code", "anthropic/claude-opus-5-5", LISTED)
        assert listed == [["openai/gpt-6-astra", "true", "On the list"]], listed
        _wait_rows(page, 2)
        got = page.js(ROSTER)
        assert got["rows"] == [CHATGPT, CLAUDE], got
        assert ap.guest_roster("critic") == [ROW["chatgpt"], ROW["claude"]]
        assert "1 · " in got["text"][0] and "2 · " in got["text"][1], got
        # The arrows: Opus up to first.
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{CLAUDE}'] [data-part=agent-roster-up]")
        page.js(f"await until(() => document.querySelector('.modal.aw-doc [data-part=agent-roster-row]').dataset.ref === '{CLAUDE}', 15000); return 1")
        assert [r["route"] for r in ap.guest_roster("critic")] == ["claude-code", "chatgpt"]
        # Its Model line follows the roster's first model.
        page.js("await until(() => /Opus/.test(document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText), 15000);"
                " document.activeElement.blur(); return 1")
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"roster-{width}-{scheme}.png")
        _media(page, "light")
        # Drag: Astra (second) dropped on the first row.
        page.js("""const rows = document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]');
            const dt = new DataTransfer();
            rows[1].dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
            rows[0].dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: dt}));
            rows[0].dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: dt}));
            return 1""")
        page.js(f"await until(() => document.querySelector('.modal.aw-doc [data-part=agent-roster-row]').dataset.ref === '{CHATGPT}', 15000); return 1")
        assert [r["route"] for r in ap.guest_roster("critic")] == ["chatgpt", "claude-code"]
        # Remove Opus.
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{CLAUDE}'] [data-part=agent-roster-remove]")
        _wait_rows(page, 1)
        assert ap.guest_roster("critic") == [ROW["chatgpt"]]
        got = page.js(ROSTER)
        assert not got["side"], got
        # The card's model line follows the roster.
        line = page.js("return document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText")
        assert spread.name_of(CHATGPT) in line, line
        assert not page.errors, page.errors
    finally:
        page.close()


# Haskap's roster is its profile's chain: adding a model adds a backup; Haskap's last model can't
# be removed (said in plain words).
def test_haskap_s_roster_is_its_chain(six, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, six, "/#agent-profiles")
        page.js("await until(() => document.querySelector('#agent-card-haskap [data-part=view-agent]'), 30000); return 1")
        page.click("#agent-card-haskap [data-part=view-agent]")
        got = page.js(ROSTER)
        assert got["rows"] == [CLAUDE] and got["head"] == "Haskap’s models, in order", got
        _add(page, "chatgpt", "openai/gpt-6-astra")
        _wait_rows(page, 2)
        cfg = ap.get("spec")
        assert cfg.primary == ROW["claude"] and cfg.backups == [ROW["chatgpt"]]
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{CHATGPT}'] [data-part=agent-roster-remove]")
        _wait_rows(page, 1)
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{CLAUDE}'] [data-part=agent-roster-remove]")
        said = page.js("await until(() => /at least one/.test(document.querySelector('[data-part=agent-roster-said]').innerText), 15000);"
                       " return document.querySelector('[data-part=agent-roster-said]').innerText")
        assert "Haskap needs at least one model" in said, said
        assert ap.get("spec").primary == ROW["claude"]
        assert not page.errors, page.errors
    finally:
        page.close()


# The pill's chosen state in every built-in theme, light and dark: its own accent fill and an inset
# ring that stand apart from the box it sits in, its words readable on its fill.
PICK = """// Any CSS colour (rgb(), color(srgb ...), oklab(), ...) as [r, g, b, a], read through a canvas.
  const cv = document.createElement('canvas'); cv.width = cv.height = 1; const cx = cv.getContext('2d', {willReadFrequently: true});
  const rgba = s => { cx.clearRect(0, 0, 1, 1); cx.fillStyle = '#000'; cx.fillStyle = s; cx.fillRect(0, 0, 1, 1);
    const d = cx.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  // The page's own ground (--bg) under every layer: a glass theme's layers are see-through.
  const g = document.createElement('div'); g.style.background = 'var(--bg)'; document.body.append(g);
  const ground = rgba(getComputedStyle(g).backgroundColor).slice(0, 3); g.remove();
  const blend = (el) => { let layers = []; for (let e = el; e; e = e.parentElement) layers.unshift(rgba(getComputedStyle(e).backgroundColor));
    const c = layers.reduce((b, f) => [0, 1, 2].map(i => f[i] * f[3] + b[i] * (1 - f[3])), ground);
    return 'rgb(' + c.map(Math.round).join(', ') + ')'; };
  const on = document.querySelector('#box [data-part=composer-spread]');
  return {on: blend(on), off: blend(on.parentElement), ring: getComputedStyle(on).boxShadow, ink: 'rgb(' + rgba(getComputedStyle(on).color).slice(0, 3).join(', ') + ')'};"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_pill_reads_in_every_theme(six, tmp_path, scheme):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    got = {}
    try:
        _media(page, scheme)
        _start(page, six)
        page.js("await until(() => window.HaskapAppearance, 30000); return 1")
        page.js(PILL)
        page.click("#box [data-part=composer-spread]")
        page.js("await until(() => document.querySelector('#box [data-part=composer-spread]').getAttribute('aria-pressed') === 'true', 15000); return 1")
        for theme in BUILTIN:
            page.js(f"HaskapAppearance.choose({json.dumps(theme)}); await new Promise(r => setTimeout(r, 150)); return 1")
            got[theme] = page.js(PICK)
            if theme in ("graphite", "neon", "terminal"):
                _shot(page, f"pill-{theme}-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for theme, g in got.items():
        assert _contrast(g["on"], g["off"]) >= 1.15 or "inset" in g["ring"], (theme, scheme, g)
        assert "inset" in g["ring"], (theme, scheme, g)
        assert _contrast(g["ink"], g["on"]) >= 4.5, (theme, scheme, g)
