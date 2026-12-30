# tests/ui/test_composer_ui.py
# Purpose: The shared composer (page/composer.js) on the real page, at desktop and phone widths:
#   one round button (Voice, a sound wave, while the box is empty; the arrow once something is
#   typed); voice mode with "Listening…", the wave above the box and the two round buttons,
#   ended by End voice; the @ list above the box, as wide as it and 8px above it, one row per agent that joins
#   conversations with its maker, picked with the arrows and Enter, closed by Escape; the model as
#   a small picker inside the box and nothing under the composer; the page title in the left
#   gutter, ending before the content column; no sideways scroll. The round button stays at the
#   right end of the box with the model picker shown, hidden, or not there at all.
#   The bar, left to right: Attach, the model, the approval mode chip, the round button, on one
#   row (the chip's label hidden under 420px, named in its title and aria-label); the chip's
#   pop-up, like Claude Code's Modes menu, opens upward from the chip, right-aligned to it and
#   about 420px wide (8px inside the window on a phone), above the box: a small "Approval"
#   heading, then the three modes in the owner's words in order, each with its icon, the default
#   noted and a tick on the current one, and nothing else (when a change applies and the rules no
#   mode changes are in Help); arrows move, Enter chooses (saved on the server, read back),
#   Escape closes and gives focus back to the chip. Haskap working is the two small arcs; the
#   page loader the logo inside the two arcs, still under reduced motion. The start page's box is
#   open with no GitHub and no repository, which the steps call optional; it is locked (read-only,
#   no voice mode, no call) only while no model is connected.
# Used by: pytest browser runs; no model or provider is contacted (Haskap is the stand-in of
#   tests/support/planner_standin.py).

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.runtime import approval_settings, confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("composer-approval")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# The start page's first two steps (Connect GitHub, Choose a repository) as the server reports
# them (stand-ins for UIState.github_status and target_chosen; nothing reaches GitHub): done
# unless a test changes them.
@pytest.fixture(autouse=True)
def steps(monkeypatch):
    from harness.ui import server

    done = {"github": True, "repo": True}
    status = server.UIState.github_status
    monkeypatch.setattr(server.UIState, "github_status", lambda self: (
        {"connected": True, "login": "octo", "source": "token", "can_disconnect": True}
        if done["github"] else status(self)))
    monkeypatch.setattr(server.UIState, "target_chosen", lambda self: done["repo"])
    return done


# The start page's box as the page has it now: locked, its placeholder, the round button.
LOCK = """const i = document.getElementById('input'), s = document.getElementById('send');
  return {readOnly: i.readOnly, place: i.placeholder, disabled: s.disabled, mode: s.dataset.mode,
          title: s.title, attach: document.getElementById('attach').disabled,
          locked: document.getElementById('box').dataset.locked || ''}"""


# A first message needs neither GitHub nor a repository: with none, the start page's box takes
# typing, files, voice mode and a call; the steps say both are optional and that Haskap can start a
# new project, and the first idea is to make something new. The steps follow what is connected and
# chosen with no reload.
def test_the_start_page_needs_no_github_and_no_repository(world, steps, tmp_path, monkeypatch):  # noqa: F811
    from harness.ui import server

    # Haskap has its model (the stand-in answers its turns), so a fresh chat's call can start.
    planner_standin.install(monkeypatch)
    options = server.UIState._planner_options
    route, model = planner_standin.CONNECTION.split("/", 1)
    monkeypatch.setattr(server.UIState, "_planner_options", lambda self: {
        **options(self), "selected": {"route": route, "model": model, "name": "Haiku 5.5",
                                      "route_name": "Claude", "route_kind": "subscription"}})
    steps.update(github=False, repo=False)
    look = """const t = [...document.querySelectorAll('[data-part=first-run-step]')];
      return {states: t.map(s => s.dataset.state), said: t.map(s => s.querySelector('.what .dim').textContent),
              primary: t.filter(s => s.querySelector('button.primary')).length,
              idea: document.querySelector('.prompt-idea-label').textContent}"""
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer && metaLoaded"
                " && ghLoaded && plannerOpts, 30000); await new Promise(r => setTimeout(r, 200));"
                " return 1", timeout=60)
        got = page.js(LOCK)
        assert not got["readOnly"] and not got["disabled"] and not got["attach"], got
        assert got["mode"] == "voice" and got["locked"] == "", got
        assert page.js(look) == {
            "states": ["later", "later", "current"], "primary": 0, "idea": "Make something new",
            "said": ["optional: lets Haskap clone your repository", "optional: one of your GitHub repositories",
                     "With no repository, Haskap can start a new project for it."]}
        # Voice mode, with the call between Mute and End.
        page.click("#send")
        page.js("await until(() => document.querySelector('[data-voice-btn=end]'), 10000); return 1")
        assert page.js("return [...document.querySelectorAll('[data-voice-btn]')].map(b => "
                       "b.dataset.voiceBtn)") == ["mute", "call", "end"]
        page.click("[data-voice-btn=end]")
        # The first idea fills the box, which takes typing.
        page.click(".prompt-idea")
        assert page.js("return document.getElementById('input').value").startswith("Help me make something new")
        page.click("#input")
        page.call("Input.insertText", text="a")
        assert "a" in page.js("return document.getElementById('input').value")
        # GitHub connected and a repository chosen: said at once, the same page.
        steps.update(github=True, repo=True)
        page.js("window.notReloaded = 1; await loadGithub(); await loadMeta(); return 1")
        got = page.js(look)
        assert got["states"] == ["done", "done", "current"] and got["idea"] == "Understand the repository", got
        assert got["said"][2] == "Then review the proposed setup and start."
        assert page.js("return window.notReloaded") == 1
        assert not page.errors, page.errors
    finally:
        page.close()


# A model picked on the start page is the one the first message goes to: what Haskap runs on is read
# again at once, and an answer asked for before the pick, coming in after it, is not used.
def test_the_first_message_goes_to_the_model_just_picked(world, steps, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        got = page.js("""await until(() => document.getElementById('box').haskapComposer && metaLoaded && ghLoaded && plannerOpts, 30000);
            const real = window.fetch, late = []; let model = 'old';
            window.fetch = (u, ...r) => { if (new URL(u.url || u, location.href).pathname !== '/api/planner') return real(u, ...r);
              const mine = () => new Response(JSON.stringify({catalog: {connection: 'claude-code/' + mine.of}, selected: {name: mine.of}, configured: true, connections: []}),
                {headers: {'content-type': 'application/json'}}); mine.of = model;
              return model === 'old' ? new Promise(ok => late.push(() => ok(mine()))) : Promise.resolve(mine()); };
            const fill = window.HaskapModelPicker.fill; let o = null;
            window.HaskapModelPicker.fill = (h, x) => { o = x; };
            loadPlanner();
            document.querySelector('[data-part=composer-model]').click(); await until(() => o, 5000);
            model = 'new'; o.onChange({}); await new Promise(r => setTimeout(r, 50));
            late.forEach(f => f()); await new Promise(r => setTimeout(r, 50));
            const now = plannerOpts.catalog.connection; window.fetch = real; window.HaskapModelPicker.fill = fill; return now""", timeout=60)
        assert got == "claude-code/new"
        assert not page.errors, page.errors
    finally:
        page.close()


# With no model for Haskap, nothing can be typed or said in a new conversation, New agent, New
# workflow or Describe a theme: the box is read-only and says what to do, and its voice button
# shows, greyed; with a model, New agent's box is open again.
def test_no_model_locks_every_new_box(world, steps, tmp_path):  # noqa: F811
    steps.update(github=True, repo=True)
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer && metaLoaded"
                " && ghLoaded && plannerOpts, 30000); return 1", timeout=60)
        none = "{selected: null, configured: false, connections: []}"
        page.js(f"window.__real = plannerOpts; plannerOpts = {none}; updateComposerNow(); return 1")
        got = page.js(LOCK)
        assert got == {"readOnly": True, "place": "Connect a model first, in Settings, Models",
                       "disabled": True, "mode": "voice",
                       "title": "Connect a model first, in Settings, Models", "attach": True,
                       "locked": "no-model"}, got
        for start in ("npStartAgent()", "npStartWorkflow()", "npStartEntry()"):
            page.js(f"{start}; await loadPlanner(); plannerOpts = {none}; updateComposerNow(); return 1")
            got = page.js(LOCK)
            assert got["readOnly"] and got["mode"] == "voice" and got["disabled"], (start, got)
            assert got["locked"] == "no-model" and got["place"].startswith("Connect a model first"), got
        page.click("#input")
        page.call("Input.insertText", text="a")
        assert page.js("return document.getElementById('input').value") == ""
        # Describe a theme, the same.
        page.js("window.HaskapThemeWizard.openDescribe(); await until(() => document.getElementById('tw-describe'), 10000);"
                " await new Promise(r => setTimeout(r, 200)); return 1")
        theme = page.js("""const i = document.getElementById('tw-describe'), s = document.getElementById('tw-make');
            return {readOnly: i.readOnly, place: i.placeholder, disabled: s.disabled, mode: s.dataset.mode}""")
        assert theme == {"readOnly": True, "place": "Connect a model first, in Settings, Models",
                         "disabled": True, "mode": "voice"}, theme
        page.js("document.getElementById('tw-describe-close').click(); return 1")
        # A model again: New agent's box is open.
        page.js("plannerOpts = window.__real; npStartAgent(); updateComposerNow(); return 1")
        got = page.js(LOCK)
        assert not got["readOnly"] and got["locked"] == "", got
        assert not page.errors, page.errors
    finally:
        page.close()


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_composer(world, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/")
        # (The start page's box unlocks once GitHub and the repository are read: steps.)
        page.js("await until(() => document.getElementById('box').haskapComposer && metaLoaded"
                " && ghLoaded && !document.getElementById('input').readOnly, 30000); return 1")
        first = page.js("""const s = document.getElementById('send'), i = document.getElementById('input');
            const empty = s.dataset.mode;
            i.value = 'hello'; i.dispatchEvent(new Event('input', {bubbles: true}));
            const typed = s.dataset.mode;
            i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true}));
            return {empty, typed, again: s.dataset.mode, label: s.getAttribute('aria-label'),
              wave: [...s.querySelectorAll('.cmp-mic path')].map(p => p.getAttribute('d')),
              model: !!document.querySelector('#box [data-part=composer-model]'),
              under: getComputedStyle(document.getElementById('modeopts')).display,
              talk: !!document.querySelector('#box .vc-btn:not([hidden])') &&
                !document.querySelector('#box .vc').hidden}""")
        assert first["empty"] == "voice" and first["typed"] == "send" and first["again"] == "voice"
        assert first["label"] == "Voice" and first["model"] and first["under"] == "none"
        assert first["wave"] == ["M6 10v4", "M10 7v10", "M14 5v14", "M18 9v6"]   # a sound wave, not a microphone
        assert not first["talk"]                     # no second Talk button beside Attach
        # The @ list.
        at = page.js("""const i = document.getElementById('input'); i.focus();
            i.value = '@'; i.selectionStart = i.selectionEnd = 1;
            i.dispatchEvent(new Event('input', {bubbles: true}));
            // Measured once it has opened (its motion ended).
            await until(() => document.querySelector('[data-part=composer-mentions][data-ui-menu=open] [role=option]'), 10000);
            const list = document.querySelector('[data-part=composer-mentions]'), box = document.getElementById('box');
            const l = list.getBoundingClientRect(), b = box.getBoundingClientRect();
            const rows = [...list.querySelectorAll('[role=option]')].map(o => o.innerText.replace(/\\s+/g, ' ').trim());
            return {rows, gap: b.top - l.bottom, wl: Math.abs(l.left - b.left), wr: Math.abs(l.right - b.right),
              bg: getComputedStyle(list).backgroundColor}""")
        assert len(at["rows"]) >= 4 and all(" @" in r and "haskap-oss" not in r for r in at["rows"])
        assert any(r.startswith("Critic") for r in at["rows"])
        assert 6 <= at["gap"] <= 10 and at["wl"] <= 2 and at["wr"] <= 2
        picked = page.js("""const i = document.getElementById('input');
            i.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
            i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
            // Gone once its close has faded (about 100ms).
            await until(() => !document.querySelector('[data-part=composer-mentions]'), 1000).catch(() => 0);
            return {value: i.value, open: !!document.querySelector('[data-part=composer-mentions]'),
              mode: document.getElementById('send').dataset.mode}""")
        assert picked["value"].startswith("@") and picked["value"].endswith(" ")
        assert not picked["open"] and picked["mode"] == "send"
        closed = page.js("""const i = document.getElementById('input');
            i.value = '@cr'; i.selectionStart = i.selectionEnd = 3;
            i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => document.querySelector('[data-part=composer-mentions] [role=option]'), 10000);
            const n = document.querySelectorAll('[data-part=composer-mentions] [role=option]').length;
            i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            await until(() => !document.querySelector('[data-part=composer-mentions]'), 1000).catch(() => 0);
            const open = !!document.querySelector('[data-part=composer-mentions]');
            i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true}));
            return {n, open}""")
        assert closed == {"n": 1, "open": False}
        # Voice mode, then End voice.
        voice = page.js("""document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=composer-listening]'), 10000);
            const box = document.getElementById('box');
            const got = {place: document.getElementById('input').placeholder,
              mute: !!box.querySelector('.cmp-voice-mute'), end: !!box.querySelector('.cmp-voice-end'),
              sendShown: getComputedStyle(document.getElementById('send')).display !== 'none',
              overflow: document.documentElement.scrollWidth - innerWidth};
            box.querySelector('.cmp-voice-end').click();
            await new Promise(r => setTimeout(r, 50));
            got.after = !!document.querySelector('[data-part=composer-listening]');
            got.mode = document.getElementById('send').dataset.mode;
            return got""")
        assert voice["place"] in ("Listening…", "Muted") and voice["mute"] and voice["end"]
        assert not voice["sendShown"] and voice["overflow"] <= 1
        assert not voice["after"] and voice["mode"] == "voice"
        # The title in the left gutter, before the content column (desktop).
        if width > 860:
            t = page.js("""const t = document.getElementById('title').getBoundingClientRect();
                const th = document.getElementById('thread'), col = [...th.children].find(c => c.offsetWidth > 0) || th;
                return {right: t.right, col: col.getBoundingClientRect().left,
                  gutter: document.querySelector('.main').classList.contains('gutter-title')}""")
            assert t["gutter"] and t["right"] <= t["col"] + 1
        assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
        shots = Path(os.environ.get("HASKAP_TEST_SHOTS") or tmp_path)
        page.js("""const i = document.getElementById('input'); i.focus(); i.value = '@';
            i.selectionStart = i.selectionEnd = 1; i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => document.querySelector('[data-part=composer-mentions] [role=option]'), 10000);
            return 1""")
        page.shot(shots / f"composer-mentions-{width}.png")
        page.js("""const i = document.getElementById('input'); i.value = '';
            i.dispatchEvent(new Event('input', {bubbles: true}));
            document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=composer-listening]'), 10000); return 1""")
        page.shot(shots / f"composer-voice-{width}.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# Where the round button sits in a box: how far its right edge is from the box's right edge
# (inside its padding), and from the box's left, for the page's own box and for a composer of
# its own with the model picker shown, hidden (a run that calls no model), and not there.
BUTTON_AT = """
const at = box => { const b = box.getBoundingClientRect(), s = box.querySelector('.send').getBoundingClientRect();
  const pad = parseFloat(getComputedStyle(box).paddingRight) || 0;
  return {right: Math.round(b.right - pad - s.right), left: Math.round(s.left - b.left),
          shown: s.width > 0, row: Math.round(s.top - b.top)}; };
const host = document.createElement('div');
host.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:999';
document.body.append(host);
const make = model => { const c = HaskapComposer.create({placeholder: 'Say', onSend() {}, model});
  host.append(c.el); return c; };
const picked = make({label: () => 'GPT-6 Luna'});
const hidden = make({label: () => ''});
const none = make(null);
const got = {page: at(document.getElementById('box')), picked: at(picked.box), hidden: at(hidden.box),
  none: at(none.box),
  pickerShown: getComputedStyle(picked.box.querySelector('[data-part=composer-model]')).display !== 'none',
  pickerHidden: getComputedStyle(hidden.box.querySelector('[data-part=composer-model]')).display === 'none',
  noPicker: !none.box.querySelector('[data-part=composer-model]')};
for (const c of [picked, hidden, none]) {
  c.input.value = 'hello'; c.input.dispatchEvent(new Event('input', {bubbles: true})); }
got.typed = {picked: at(picked.box), hidden: at(hidden.box), none: at(none.box)};
got.overflow = document.documentElement.scrollWidth - innerWidth;
host.remove();
return got;
"""


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_round_button_is_at_the_right_end_with_or_without_the_model(
        world, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer, 30000); return 1")
        got = page.js(BUTTON_AT)
        assert got["pickerShown"] and got["pickerHidden"] and got["noPicker"], got
        for name in ("page", "picked", "hidden", "none"):
            b = got[name]
            assert b["shown"] and abs(b["right"]) <= 2, (name, got)
            assert b["left"] > width / 4 if width > 860 else b["left"] > 150, (name, got)
        for name, b in got["typed"].items():
            assert b["shown"] and abs(b["right"]) <= 2, (name, got)
        # The same row whatever the picker: hidden or none, it is where it is with one.
        assert got["hidden"]["row"] == got["none"]["row"], got
        assert got["overflow"] <= 1
        assert not page.errors, page.errors
    finally:
        page.close()


# Where each control of a bar is, left to right as shown: [{part, left, right, mid}].
BAR = """
const bar = box => [...box.querySelector('.box-bar').children].filter(c => c.offsetWidth > 0).map(c => {
  const r = c.getBoundingClientRect();
  return {part: c.id === 'attach' ? 'attach' : c.classList.contains('send') ? 'send' : c.dataset.part || c.className,
          left: Math.round(r.left), right: Math.round(r.right), mid: Math.round(r.top + r.height / 2)}; });
"""

# The approval chip's pop-up as shown: its heading, its modes, its lines, where it is (and its
# chip and box) and what has focus.
MENU = """
const m = document.querySelector('[data-part=composer-approval-menu]');
if (!m) return null;
const r = m.getBoundingClientRect(), chip = document.querySelector('[aria-controls="' + m.id + '"]');
const cr = chip.getBoundingClientRect(), br = chip.closest('.box').getBoundingClientRect();
const head = m.querySelector('[data-part=composer-approval-head]');
return {head: head ? head.innerText : '', headFirst: m.firstElementChild === head,
        headDim: head ? getComputedStyle(head).color !== getComputedStyle(m.querySelector('b')).color : false,
        icons: [...m.querySelectorAll('[role=option]')].map(o => !!o.firstElementChild.matches('svg.cmp-apm-icon')),
        modes: [...m.querySelectorAll('[role=option]')].map(o => ({id: o.dataset.mode, name: o.querySelector('b').innerText,
          more: (o.querySelector('.cmp-apm-default') || {}).innerText || '', text: o.querySelector('small').innerText,
          selected: o.getAttribute('aria-selected'), tick: getComputedStyle(o.querySelector('.cmp-apm-tick')).visibility})),
        chats: [...m.querySelectorAll('[role=option]')].map(o => (o.querySelector('[data-part=composer-approval-chats]') || {}).innerText || ''),
        scope: [...m.querySelectorAll('[data-part=composer-approval-scope]')].map(x => x.innerText),
        lines: [...m.querySelectorAll('p:not(.cmp-apm-note)')].filter(p => p.offsetHeight).map(p => p.innerText),
        always: (m.querySelector('[data-part=composer-approval-always]') || {}).innerText || '',
        fills: [...m.querySelectorAll('[role=option]')].map(o => getComputedStyle(o).backgroundColor),
        focus: document.activeElement.dataset.mode || '', left: r.left, right: r.right, top: r.top, bottom: r.bottom,
        width: r.width, chipRight: cr.right, boxTop: br.top, boxWidth: br.width, iw: innerWidth,
        role: m.getAttribute('role'), label: m.getAttribute('aria-label')};
"""

CHIP = """const c = document.querySelector('#box [data-part=composer-approval]'), w = c.querySelector('.cmp-approval-word');
return {label: c.getAttribute('aria-label'), title: c.title, word: w.innerText, shown: getComputedStyle(w).display !== 'none',
        expanded: c.getAttribute('aria-expanded'), focused: document.activeElement === c, mode: c.dataset.mode,
        width: c.offsetWidth};"""

WORDS = {
    "ask": ("Ask", "I ask you before I keep anything."),
    "auto_checks": ("Checks pass", "I keep it for you when all my checks pass. If one fails, I ask."),
    "full_auto": ("Full auto", "I keep everything for you and tell you what the checks found."),
}


# The pop-up opens upward from the chip, above the box (never over it): right-aligned to the chip
# and about 420px wide where there is room; on a phone as wide as the window allows, 8px inside it.
def _placed(menu, width):
    assert menu["bottom"] <= menu["boxTop"] + 1, menu
    if width > 600:
        assert abs(menu["right"] - menu["chipRight"]) <= 1 and 400 <= menu["width"] <= 421, menu
        assert menu["width"] < menu["boxWidth"], menu
    else:
        assert menu["left"] >= 7.5 and menu["right"] <= menu["iw"] - 7.5, menu
        assert menu["right"] >= menu["chipRight"] - 1, menu


# Sets the page's colour scheme and motion preference.
def _media(page, **features):
    page.call("Emulation.setEmulatedMedia", features=[
        {"name": k.replace("_", "-"), "value": v} for k, v in features.items()])


# Waits, at most about the close's fade and then some (1s), until nothing matches selector.
def _gone(page, selector):
    page.js(f"await until(() => !document.querySelector({json.dumps(selector)}), 1000).catch(() => 0); return 1")


# Saves a screenshot when HASKAP_TEST_SHOTS is set.
def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# The bar: Attach, the model, the approval chip, the round button, on one row, at desktop and
# phone widths; the chip's pop-up in the owner's words; arrows move, Enter chooses (saved on the
# server and read back), Escape closes and gives focus back; a click chooses too; the run page's
# own composer (create) has the chip by its round button as well.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_the_approval_chip(world, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("await until(() => document.querySelector('#box [data-part=composer-approval]:not([hidden])'), 30000); return 1")
        bar = page.js(BAR + "return bar(document.getElementById('box'))")
        parts = [b["part"] for b in bar if b["part"] in ("attach", "composer-model", "composer-approval", "send")]
        assert parts == ["attach", "composer-model", "composer-approval", "send"], bar
        at = {b["part"]: b for b in bar}
        assert at["composer-model"]["left"] - at["attach"]["right"] <= 12, bar        # right after Attach
        assert at["send"]["left"] - at["composer-approval"]["right"] <= 12, bar       # right before the button
        assert at["composer-approval"]["left"] - at["composer-model"]["right"] > 20, bar
        assert max(b["mid"] for b in bar) - min(b["mid"] for b in bar) <= 3, bar     # one row: nothing wraps
        chip = page.js(CHIP)
        assert chip["label"] == "Approval mode: Ask" and "Ask" in chip["title"]
        assert chip["word"] == "Ask" and chip["mode"] == "ask" and chip["expanded"] == "false"
        assert chip["shown"] is (width > 420), chip                                   # icon only on a phone
        # A composer of its own (the run page's): the model, then the chip, then the button.
        own = page.js(BAR + """const host = document.createElement('div'); document.body.append(host);
            host.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:999';
            const c = HaskapComposer.create({placeholder: 'Say', onSend() {}, model: {label: () => 'GPT-6 Luna'}});
            host.append(c.el);
            await until(() => c.box.querySelector('[data-part=composer-approval]:not([hidden])'), 10000);
            const got = bar(c.box).map(b => b.part); c.destroy(); host.remove(); return got""")
        assert own == ["composer-model", "composer-approval", "send"], own
        # The pop-up, opened by a click: the three modes, Ask chosen and the default, focus on it.
        page.click("#box [data-part=composer-approval]")
        page.js("await until(() => document.querySelector('[data-part=composer-approval-menu][data-ready][data-ui-menu=open]'), 15000);"
                " await new Promise(r => setTimeout(r, 50)); return 1")
        menu = page.js(MENU)
        assert menu["role"] == "dialog" and menu["label"] == "Approval mode"
        assert [(m["id"], m["name"], m["text"]) for m in menu["modes"]] == [(k, *v) for k, v in WORDS.items()]
        assert [m["more"].strip() for m in menu["modes"]] == ["(default)", "", ""]
        assert [m["selected"] for m in menu["modes"]] == ["true", "false", "false"]
        assert [m["tick"] for m in menu["modes"]] == ["visible", "hidden", "hidden"]
        assert menu["head"] == "Approval" and menu["headFirst"] and menu["headDim"], menu
        assert menu["icons"] == [True, True, True], menu
        # The current row alone has a filled highlight.
        assert menu["fills"][0] not in ("rgba(0, 0, 0, 0)", "transparent"), menu
        assert menu["fills"][1] == menu["fills"][2] == "rgba(0, 0, 0, 0)", menu
        # Nothing but the heading and the rows: when a change applies, R3 and GitHub are in Help.
        assert menu["lines"] == [], menu
        # What each mode does to the agents in chats, one line under it, and once what the mode covers.
        assert menu["chats"] == [approval_settings.CHATS[k] for k in WORDS], menu
        assert menu["scope"] == ["The mode applies to all your chats and runs."], menu
        # What always asks, said where the mode is chosen.
        assert menu["always"].startswith("In every mode, Haskap asks for your approval") and "Very high" in menu["always"], menu
        assert menu["focus"] == "ask" and menu["left"] >= 0 and menu["right"] <= menu["iw"], menu
        _placed(menu, width)
        assert page.js(CHIP)["expanded"] == "true"
        assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
        _shot(page, f"approval-menu-home-{width}-light.png")
        # The keyboard: arrows move (wrapping), Enter chooses; the server has it.
        page.press("ArrowDown")
        page.press("ArrowDown")
        assert page.js(MENU)["focus"] == "full_auto"
        page.press("ArrowDown")
        assert page.js(MENU)["focus"] == "ask"
        page.press("ArrowUp")
        page.press("ArrowUp")
        assert page.js(MENU)["focus"] == "auto_checks"
        page.press("Enter")
        page.js("await until(() => /Saved/.test(document.querySelector('[data-part=composer-approval-said]').innerText), 15000); return 1")
        assert approval_settings.current()["mode"] == "auto_checks"
        assert page.js("return (await api('/api/approval-mode')).mode") == "auto_checks"
        menu = page.js(MENU)
        assert [m["selected"] for m in menu["modes"]] == ["false", "true", "false"]
        assert menu["lines"][-1] == "Saved: Checks pass."
        chip = page.js(CHIP)
        assert chip["word"] == "Checks pass" and chip["label"] == "Approval mode: Checks pass"
        # Escape closes it and gives focus back to the chip; the pop-up is gone once its close has faded.
        page.press("Escape")
        chip = page.js(CHIP)
        _gone(page, "[data-part=composer-approval-menu]")
        assert page.js(MENU) is None and chip["expanded"] == "false" and chip["focused"], chip
        # The chip by keyboard: Enter opens it on the current mode; a click on another chooses.
        page.press("Enter")
        page.js("await until(() => document.querySelector('[data-part=composer-approval-menu][data-ready][data-ui-menu=open]'), 15000);"
                " await new Promise(r => setTimeout(r, 50)); return 1")
        assert page.js(MENU)["focus"] == "auto_checks"
        page.click("[data-part=composer-approval-menu] [data-mode=full_auto]")
        page.js("await until(() => /Saved/.test(document.querySelector('[data-part=composer-approval-said]').innerText), 15000); return 1")
        assert approval_settings.current()["mode"] == "full_auto"
        assert page.js(CHIP)["word"] == "Full auto"
        # A click outside closes it.
        page.click("#input")
        _gone(page, "[data-part=composer-approval-menu]")
        assert page.js(MENU) is None
        assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
        assert not page.errors, page.errors
    finally:
        page.close()


# Haskap's conversation: the chip in its composer, its pop-up at desktop and phone widths in light
# and dark; Haskap working is the two small arcs (no logo) beside "Working…", the page loader the
# logo inside the two arcs, both still under reduced motion.
def test_the_conversation_chip_the_working_arcs_and_the_loader(world, tmp_path, monkeypatch):  # noqa: F811
    standin = planner_standin.install(monkeypatch)
    standin.holding.set()
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("await until(() => document.querySelector('#box [data-part=composer-approval]:not([hidden])'), 30000); return 1")
        for scheme in ("light", "dark"):
            _media(page, prefers_color_scheme=scheme)
            for w, h in ((1440, 900), (390, 844)):
                page.size(w, h)
                _shot(page, f"home-composer-{w}-{scheme}.png")
        _media(page, prefers_color_scheme="light")
        page.size(1440, 900)
        page.js("const r = await post('/api/agents/planner', {request: 'Check for secrets', connection: '"
                + planner_standin.CONNECTION + "'}); location.hash = '#planner/' + r.id;"
                " await until(() => document.querySelector('[data-part=np-agent-working] [data-part=np-work-line]'), 30000); return 1")
        working = page.js("""const b = document.querySelector('[data-part=np-agent-working]'), w = b.querySelector('[data-part=np-work-line]'), a = w.querySelector('[data-part=working-arcs]');
            const arcs = [...a.querySelectorAll('.ui-arc')].map(x => { const s = getComputedStyle(x);
              return {w: x.offsetWidth, anim: s.animationName, dur: s.animationDuration, bg: s.backgroundImage}; });
            return {text: w.innerText, who: b.querySelector('b').innerText, role: w.getAttribute('role'), arcs, logo: !!a.querySelector('img'), hidden: a.getAttribute('aria-hidden'),
              line: !!document.querySelector('[data-part=np-working]'),
              chip: !!document.querySelector('#box [data-part=composer-approval]:not([hidden])')}""")
        # The running turn is Haskap's own line from its start: its name, the working arcs, what it does
        # and its timer (no line without a name).
        assert working["who"] == "Haskap" and "Thinking" in working["text"] and working["role"] == "status", working
        assert not working["line"], working
        assert not working["logo"] and working["hidden"] == "true", working
        assert [(a["w"], a["anim"], a["dur"]) for a in working["arcs"]] == [
            (14, "ui-arc-spin", "1.3s"), (9, "ui-arc-back", "1.9s")], working
        assert working["chip"]
        # The page loader: the two arcs (no logo), then "Loading" with three stepping dots.
        page.js("""const p = document.createElement('div'); p.id = 'loader-shot'; document.getElementById('thread').prepend(p);
            p.append(uiLogoLoader()); return 1""")
        loader = page.js("""const l = document.querySelector('#loader-shot [data-part=loading]');
            const arcs = [...l.querySelectorAll('.ui-arc')].map(x => [x.offsetWidth, getComputedStyle(x).animationName]);
            const dots = [...l.querySelectorAll('.ui-loading-word .ui-dot')].map(d => getComputedStyle(d).animationName);
            return {label: l.getAttribute('aria-label'), word: l.querySelector('.ui-loading-word').firstChild.textContent,
              arcs, img: !!l.querySelector('img'), dots}""")
        assert loader == {"label": "Loading", "word": "Loading", "arcs": [[56, "ui-arc-spin"], [44, "ui-arc-back"]],
                          "img": False, "dots": ["ui-dot1", "ui-dot2", "ui-dot3"]}, loader
        for scheme in ("light", "dark"):
            _media(page, prefers_color_scheme=scheme)
            for w, h in ((1440, 900), (390, 844)):
                page.size(w, h)
                page.js("document.getElementById('chat').scrollTop = 0; return 1")
                _shot(page, f"loader-and-working-{w}-{scheme}.png")
                page.click("#box [data-part=composer-approval]")
                page.js("await until(() => document.querySelector('[data-part=composer-approval-menu][data-ready][data-ui-menu=open]'), 15000); return 1")
                m = page.js(MENU)
                assert m["left"] >= 0 and m["right"] <= m["iw"] and m["top"] >= 0, (w, m)
                _placed(m, w)
                assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
                _shot(page, f"conversation-approval-menu-{w}-{scheme}.png")
                page.press("Escape")
        # Reduced motion: both arcs still, both shown.
        _media(page, prefers_color_scheme="light", prefers_reduced_motion="reduce")
        still = page.js("""return [...document.querySelectorAll('#loader-shot .ui-arc, [data-part=np-work-line] .ui-arc')]
            .map(x => [getComputedStyle(x).animationName, x.offsetWidth > 0])""")
        assert len(still) == 4 and all(x == ["none", True] for x in still), still
        page.js("document.getElementById('loader-shot').remove(); return 1")
        assert not page.errors, page.errors
    finally:
        standin.holding.clear()
        page.close()


# The approval pop-up's motion as shown: its state (page/00_menu_motion.js), opacity, transform and
# its origin against its size, and how many there are.
MOTION = """
const all = document.querySelectorAll(SEL), m = all[0];
if (!m) return {count: 0};
const s = getComputedStyle(m);
return {count: all.length, state: m.dataset.uiMenu || '', opacity: Number(s.opacity), transform: s.transform,
        origin: s.transformOrigin, w: m.offsetWidth, h: m.offsetHeight, out: document.querySelectorAll('.ui-menu-out').length};
"""


def _motion(page, sel="[data-part=composer-approval-menu]"):
    return page.js(f"const SEL = {json.dumps(sel)};" + MOTION)


# A real double-click (two presses, the second a double-click's) in the middle of selector.
def _double_click(page, selector):
    x, y = page.js(f"const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                   " return [r.left + r.width / 2, r.top + r.height / 2]")
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    for n in (1, 2):
        for kind in ("mousePressed", "mouseReleased"):
            page.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=n)


# The menus' motion (page/00_menu_motion.js), on the approval chip's pop-up: seen mid-way with the
# page slowed down tenfold, it opens partly faded, moved and scaled from the chip's corner (its
# origin bottom right), and is at rest once open; Escape fades it out and it is gone once its close
# has ended. At full speed a menu closed with Escape is gone within its fade (and a second); a
# double-click on the chip leaves exactly one pop-up, open and at rest, and so do three fast
# clicks (open, close, open); the model picker's pop-up too. The slowed frames are saved.
def test_the_menus_open_and_close_with_motion(world, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    frames = SHOTS if SHOTS.name else tmp_path
    try:
        signin.open_signed_in(page, world, "/")
        page.js("await until(() => document.querySelector('#box [data-part=composer-approval]:not([hidden])'), 30000); return 1")
        page.call("Animation.enable")
        page.call("Animation.setPlaybackRate", playbackRate=0.1)
        page.js("document.querySelector('#box [data-part=composer-approval]').click(); return 1")
        opening = []
        for n in range(14):
            opening.append(_motion(page))
            page.shot(frames / f"motion-open-{n:02d}.png")
            if opening[-1].get("state") == "open":
                break
            page.js("await new Promise(r => setTimeout(r, 120)); return 1")
        mid = [f for f in opening if f.get("state") == "opening" and 0 < f["opacity"] < 1]
        assert mid and all(f["transform"] != "none" for f in mid), opening
        # From the chip's corner: the pop-up's bottom right.
        for f in mid:
            ox, oy = (float(v.rstrip("px")) for v in f["origin"].split())
            assert abs(ox - f["w"]) <= 1 and abs(oy - f["h"]) <= 1, f
        assert opening[-1]["state"] == "open" and opening[-1]["opacity"] == 1, opening
        assert opening[-1]["transform"] == "none" and opening[-1]["count"] == 1, opening
        page.press("Escape")
        closing = []
        for n in range(12):
            closing.append(_motion(page))
            page.shot(frames / f"motion-close-{n:02d}.png")
            if not closing[-1]["count"]:
                break
            page.js("await new Promise(r => setTimeout(r, 100)); return 1")
        assert any(f.get("state") == "closing" and 0 < f["opacity"] < 1 for f in closing), closing
        assert closing[-1]["count"] == 0, closing
        page.call("Animation.setPlaybackRate", playbackRate=1)

        # Full speed: Escape, then gone after the fade.
        page.click("#box [data-part=composer-approval]")
        page.js("await until(() => document.querySelector('[data-part=composer-approval-menu][data-ready][data-ui-menu=open]'), 15000); return 1")
        page.press("Escape")
        assert page.js("return document.querySelector('#box [data-part=composer-approval]').getAttribute('aria-expanded')") == "false"
        page.js("await until(() => !document.querySelector('[data-part=composer-approval-menu]'), 1000); return 1")
        # A double-click: exactly one, open and at rest, nothing half faded.
        _double_click(page, "#box [data-part=composer-approval]")
        page.js("await until(() => document.querySelector('[data-part=composer-approval-menu][data-ui-menu=open]'), 2000);"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        got = _motion(page)
        assert got["count"] == 1 and got["state"] == "open" and got["opacity"] == 1 and got["out"] == 0, got
        assert page.js("return document.querySelector('#box [data-part=composer-approval]').getAttribute('aria-expanded')") == "true"
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=composer-approval-menu]'), 1000); return 1")
        # Three fast clicks: open, close, open: never two, and one at rest at the end.
        fast = page.js("""const c = document.querySelector('#box [data-part=composer-approval]');
            c.click(); c.click(); c.click();
            const right = document.querySelectorAll('[data-part=composer-approval-menu]').length;
            await until(() => document.querySelector('[data-part=composer-approval-menu][data-ui-menu=open]'), 2000);
            await new Promise(r => setTimeout(r, 300)); return right""")
        got = _motion(page)
        assert fast == 1 and got["count"] == 1 and got["state"] == "open" and got["opacity"] == 1 and got["out"] == 0, (fast, got)
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=composer-approval-menu]'), 1000); return 1")
        # The model picker's pop-up: a double-click leaves one, from its bottom left.
        _double_click(page, "#box [data-part=composer-model]")
        page.js("await until(() => document.querySelector('[data-part=composer-model-menu][data-ui-menu=open]'), 2000);"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        got = _motion(page, "[data-part=composer-model-menu]")
        assert got["count"] == 1 and got["opacity"] == 1 and got["out"] == 0, got
        assert page.js("return getComputedStyle(document.querySelector('[data-part=composer-model-menu]'))"
                       ".getPropertyValue('--ui-menu-origin').trim()") == "left bottom"
        assert not page.errors, page.errors
    finally:
        page.close()
