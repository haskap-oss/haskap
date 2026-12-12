# tests/ui/test_spread_ui.py
# Purpose: Spread models on the real page (harness.haskap_agents.spread; page/composer.js,
#   page/composer_models.js, page/myagents.js): the composer has no Spread models pill, with one
#   connection or several and with every agent's pill on or off (Spread is set only on Agents and
#   workflows); with their pills on, a conversation's guests spread (the join line when Spread
#   picked, and the quiet system line when every family on a guest's list is in use); a roster
#   edited in View agent (Add a model from the picker, the listed ones dimmed, reorder by arrows
#   and by drag, remove), saved at once, its Model line the latest save's even when an earlier
#   save's library read answers late. Screenshots of the composer, the roster editor and the
#   system line at 1280 and 390, light and dark (HASKAP_TEST_SHOTS).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (the clients'
#   lists and Haskap's sessions are stand-ins: tests/ui/test_model_picker.py's worlds).

from __future__ import annotations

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

SHOTS = shots_folder("spread-models")
CLAUDE = "claude-code/claude-opus-5-5"
CHATGPT = "chatgpt/gpt-6-astra"
ROW = {"claude": {"route": "claude-code", "model": "anthropic/claude-opus-5-5"},
       "chatgpt": {"route": "chatgpt", "model": "openai/gpt-6-astra"}}

# What the composer holds once its model chip is drawn: no Spread models pill or anything named
# Spread in its bar, and none of the picker's old pill state.
NO_PILL = """
await until(() => document.getElementById('box').haskapComposer
  && document.querySelector('#box [data-part=composer-model]:not([hidden])') && window.HaskapModelPicker, 30000);
await new Promise(r => setTimeout(r, 400));
const box = document.getElementById('box'), mp = window.HaskapModelPicker;
return {pill: !!document.querySelector('[data-part=composer-spread], .cmp-spread'),
  named: [...box.querySelectorAll('button, [role=switch]')].filter(b =>
    /\\bspread\\b/i.test(b.innerText + ' ' + (b.getAttribute('aria-label') || '') + ' ' + (b.title || ''))).length,
  api: ['spreadOn', 'spreadGeneral', 'setSpread', 'takeHomeSpread', 'generalChanged'].filter(k => k in mp),
  side: document.documentElement.scrollWidth > innerWidth + 1}
"""


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# Asserts the composer shown has no Spread models pill. Returns: what NO_PILL read.
def _no_pill(page):
    got = page.js(NO_PILL)
    assert not got["pill"] and got["named"] == 0 and got["api"] == [], got
    assert not got["side"], got
    return got


# One connection: no pill.
def test_no_pill_with_one_connection(plan, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _start(page, plan)
        _no_pill(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# Several connections, the general switch off and then on: still no pill on the home.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_no_pill_with_several_connections(six, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, six)
        _no_pill(page)
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"composer-{width}-{scheme}.png")
        _media(page, "light")
        spread.set_all(False)
        signin.open_signed_in(page, six, "/")
        _no_pill(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# With their pills on (the default) a conversation's guests spread: a guest Spread placed on
# another family says it on its join line, and one that finds every family on its list in use
# takes the least used and a quiet line says so in the chat, as joining and leaving are said.
# The conversation's composer has no pill either.
@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_pills_spread_a_conversation_and_the_quiet_line(six, tmp_path, monkeypatch, width, height):  # noqa: F811
    planner_standin.install(monkeypatch)
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    spread.save_roster("reviewer", [ROW["claude"], ROW["chatgpt"]])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, six)
        # (Sent as the page's Send sends a fresh chat's first message: this world has no
        # repository chosen, so its box is held at the welcome's steps.)
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Check for secrets', connection: '"
                      + CLAUDE + "'}); location.hash = '#planner/' + r.id;"
                      " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id")
        v = page.js(f"return await api('/api/agents/c/{cid}')")
        assert "spread" not in v, "a conversation keeps no Spread setting of its own"
        _no_pill(page)
        groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT])
        groupchat.invite(cid, "reviewer", available=[CLAUDE, CHATGPT])
        notices = page.js("""if (typeof npRefresh === 'function') npRefresh();
            await until(() => document.querySelectorAll('[data-part=np-notice]').length >= 2, 20000);
            const n = [...document.querySelectorAll('[data-part=np-notice]')];
            n[n.length - 1].scrollIntoView({block: 'center'});
            return n.map(x => x.innerText.trim())""")
        astra = spread.name_of(CHATGPT)
        rev = page.js(f"return (await api('/api/agents/c/{cid}')).guests[1]")
        # One quiet line per agent, with its model; why that model is the model's tip.
        assert notices[-2:] == [f"Critic joined · {astra}",
                                f"Reviewer joined · {spread.name_of(rev['connection'])}"], notices
        tips = page.js("""return [...document.querySelectorAll('[data-part=np-notice] .np-quiet-model')].map(x => x.title)""")
        assert tips[-2].startswith("A different family from Haskap"), tips
        assert tips[-1] == "Every model on its list is already used by another agent here, so it shares the one used least", tips
        style = page.js("""const n = [...document.querySelectorAll('[data-part=np-notice]')];
            return n.map(x => x.className + '|' + x.getAttribute('role'))""")
        assert set(style[-2:]) == {"np-quiet|status"}, style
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
            " && /Saved/.test(((document.querySelector('.saved-line .saved-words') || {}).textContent || ''))"
            " && document.querySelector('.modal.aw-doc [data-part=agent-roster][data-state=saved]'), 15000); return 1")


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


# Holds the answers to the page's reads of the agents library made by a roster save: each read is
# sent at once, and its answer (window.__arrived counts those come) is given to the page only when
# its window.__held entry (in order) is called; window.__read counts the answers the page has read.
HOLD_LIBRARY = """const real = window.fetch; window.__held = []; window.__arrived = 0; window.__read = 0;
window.fetch = (u, o) => {
  if (!String(u).includes('/api/agents/library') || !/\\bsave\\b/.test(new Error().stack)) return real(u, o);
  const got = real(u, o).then(r => { window.__arrived++;
    const json = r.json.bind(r); r.json = async () => { const v = await json(); window.__read++; return v; }; return r; });
  return new Promise(ok => window.__held.push(() => ok(got)));
};
return 1"""


# Two saves whose library reads answer in the reverse order: the Model line is the latest save's,
# never the earlier one's answered late, and the roster says "saved" only once the latest save's
# line is drawn.
def test_a_late_answer_never_draws_an_older_model_line(six, tmp_path):  # noqa: F811
    spread.save_roster("critic", [ROW["claude"], ROW["chatgpt"]])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, six, "/#agent-profiles")
        page.js("await until(() => document.querySelector('#agent-card-critic [data-part=view-agent]'), 30000); return 1")
        page.click("#agent-card-critic [data-part=view-agent]")
        assert page.js(ROSTER)["rows"] == [CLAUDE, CHATGPT]
        page.js(HOLD_LIBRARY)
        # Astra up to first (its library read answered but the answer held), then Astra removed
        # (held too).
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{CHATGPT}'] [data-part=agent-roster-up]")
        page.js(f"await until(() => document.querySelector('.modal.aw-doc [data-part=agent-roster-row]').dataset.ref === '{CHATGPT}'"
                " && window.__arrived === 1, 15000); return 1")
        page.click(f".modal.aw-doc [data-part=agent-roster-row][data-ref='{CHATGPT}'] [data-part=agent-roster-remove]")
        page.js("await until(() => document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]').length === 1"
                " && window.__arrived === 2, 15000); return 1")
        assert ap.guest_roster("critic") == [ROW["claude"]]
        sec = ".modal.aw-doc [data-part=agent-roster]"
        assert page.js(f"return document.querySelector('{sec}').dataset.state") == "saving"
        # The latest save's read answers first: its line is drawn and the roster is saved.
        line = page.js(f"""window.__held[1]();
            await until(() => document.querySelector("{sec}[data-state=saved]"), 15000);
            return document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText""")
        assert spread.name_of(CLAUDE) in line and "more" not in line, line
        # The earlier save's read answers late: taken, and the line stays the latest save's. (The
        # page takes the answer in the microtasks after its body is read; a zero timeout runs after
        # them.)
        line = page.js("""window.__held[0](); await until(() => window.__read === 2, 15000);
            await new Promise(r => setTimeout(r, 0));
            return document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText""")
        assert spread.name_of(CLAUDE) in line and "more" not in line, line
        assert page.js(f"return document.querySelector('{sec}').dataset.state") == "saved"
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
