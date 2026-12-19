# tests/ui/test_agent_look_ui.py
# Purpose: An agent's look on Agents & workflows on the real page (page/myagents.js awColor,
#   awHaskapLook; page/agent_marks.js): its View agent shows the named colors in the rainbow's
#   order, then Custom; a picture far bigger than the server keeps is made small in the page and
#   saved, its Saved line shows over the open window, and its card behind shows it at once, with
#   no reload; Remove picture takes it off both. Haskap's View agent shows its logo as its mark,
#   with nothing to upload or choose, and its card has the logo too.
# Used by: pytest browser runs; no model or provider is contacted.

from __future__ import annotations

# (pytestmark: the settings page tests' own needs, a headless Chrome and the sandbox.)
from tests.ui.test_settings_ui import _page, pytestmark  # noqa: F401

OPEN = """location.hash = '#agent-profiles'; await until(() => document.querySelector('#agent-card-{id}'), 30000);
document.querySelector('#agent-card-{id} [data-part=view-agent]').click();
await until(() => document.querySelector('.modal.aw-doc [data-part=agent-color]'), 10000); return 1"""

UPLOAD = """const c = document.createElement('canvas'); c.width = 3000; c.height = 2000;
const g = c.getContext('2d'); g.fillStyle = '#0ea5e9'; g.fillRect(0, 0, 3000, 2000);
const blob = await new Promise(r => c.toBlob(r, 'image/png'));
const dt = new DataTransfer(); dt.items.add(new File([blob], 'big.png', {type: 'image/png'}));
const f = document.querySelector('[data-part=agent-avatar-file]'); f.files = dt.files; f.dispatchEvent(new Event('change'));
await until(() => document.querySelector('[data-part=custom-note]'), 15000);
const note = document.querySelector('[data-part=custom-note]'), r = note.querySelector('.saved-words').getBoundingClientRect();
const top = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
const card = document.querySelector('#agent-card-assumptions [data-part=card-mark]');
await until(() => card.dataset.avatar, 5000);
return {note: note.querySelector('.saved-words').textContent, onTop: note.contains(top),
  mark: document.querySelector('.modal.aw-doc [data-part=agent-mark]').dataset.avatar || '', card: card.dataset.avatar || ''}"""


def test_an_agents_look_shows_at_once_and_haskaps_is_its_logo(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.size(1280, 900)
        page.js(OPEN.replace("{id}", "assumptions"))
        order = page.js("return [...document.querySelectorAll('.modal.aw-doc .aw-swatch')].map(b => b.dataset.color || 'custom')")
        assert order == ["rose", "orange", "amber", "green", "teal", "sky", "violet", "fuchsia", "custom"]
        assert page.js("return document.querySelector('[data-part=agent-color-amber]').title") == "Yellow"

        got = page.js(UPLOAD)
        assert got == {"note": "Assumption auditor’s picture is saved.", "onTop": True, "mark": "1", "card": "1"}

        page.js("""document.querySelector('[data-part=agent-avatar-remove]').click();
await until(() => !document.querySelector('#agent-card-assumptions [data-part=card-mark]').dataset.avatar, 10000);
document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return 1""")

        page.js(OPEN.replace("{id}", "haskap"))
        haskap = page.js("""const s = document.querySelector('.modal.aw-doc [data-part=agent-color]');
return {logo: !!s.querySelector('.aw-mark-logo'), controls: s.querySelectorAll('button, input').length,
  card: !!document.querySelector('#agent-card-haskap .aw-mark-logo')}""")
        assert haskap == {"logo": True, "controls": 0, "card": True}
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent's effort in conversations, in its View agent: Default (what its work calls for) with
# what it does, then the chat box's scale in the same words; High is saved at once (the Saved line says so) and kept; Haskap's View agent has none
# (its effort is the chat box's).
def test_an_agents_effort_is_chosen_in_its_view_agent(journey, tmp_path):
    from harness.haskap_agents import effort

    page = _page(journey, tmp_path)
    try:
        page.size(1280, 900)
        page.js(OPEN.replace("{id}", "critic"))
        got = page.js("""const s = document.querySelector('.modal.aw-doc [data-part=agent-effort]');
            s.scrollIntoView({block: 'center'});
            return {head: s.querySelector('h4').textContent, names: [...s.querySelectorAll('[role=radio]')].map(b => b.textContent),
              on: s.querySelector('[aria-checked=true]').dataset.level, said: s.querySelector('[data-part=agent-effort-said]').textContent}""")
        assert got["head"] == "Effort in conversations" and got["on"] == "auto", got
        assert got["names"] == ["Default", "Low", "Medium", "High", "Extra high", "Max"], got
        assert got["said"].startswith("What this agent’s kind of work calls for"), got
        page.js("document.querySelector('[data-part=agent-effort-high]').click();"
                " await until(() => document.querySelector('[data-part=custom-note]'), 10000); return 1")
        note = page.js("return document.querySelector('[data-part=custom-note] .saved-words').textContent")
        assert note == "Critic’s effort: High.", note
        assert effort.level("critic") == "high"
        assert page.js("return document.querySelector('[data-part=agent-effort] [aria-checked=true]').dataset.level") == "high"
        page.shot(str(tmp_path / "effort.png"))
        page.js("document.querySelector('.modal.aw-doc').remove(); return 1")
        page.js(OPEN.replace("{id}", "haskap").replace("[data-part=agent-color]", "[data-part=agent-acting]"))
        assert not page.js("return !!document.querySelector('.modal.aw-doc [data-part=agent-effort]')")
        assert not page.errors, page.errors
    finally:
        page.close()


# How agents work together sets every agent's effort at once (not Haskap's: the chat box's), on
# the same scale; each agent's View agent then shows it, and while they differ none is marked.
def test_every_agents_effort_is_set_at_once(journey, tmp_path):
    from harness.haskap_agents import effort

    page = _page(journey, tmp_path)
    try:
        page.size(1280, 900)
        page.js("location.hash = '#agent-profiles'; await until(() => document.querySelector('#aw-together'), 30000);"
                " document.querySelector('#aw-together').click();"
                " await until(() => document.querySelector('[data-part=effort-all]'), 10000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=effort-all]');
            return {names: [...s.children].map(b => b.textContent), on: (s.querySelector('[aria-checked=true]') || {}).dataset?.level || '',
              said: document.querySelector('[data-part=effort-all-said]').textContent,
              side: document.documentElement.scrollWidth > innerWidth + 1}""")
        assert got["names"] == ["Default", "Low", "Medium", "High", "Extra high", "Max"], got
        assert got["on"] == "auto" and not got["side"], got
        assert got["said"].startswith("What each agent’s kind of work calls for"), got
        assert page.js("const b = [...document.querySelectorAll('[data-part=effort-all] > button')]; return b.every(x => x.offsetTop === b[0].offsetTop)"), "one row"
        page.js("document.querySelector('[data-part=effort-all-xhigh]').click();"
                " await until(() => document.querySelector('[data-part=custom-note]'), 10000); return 1")
        assert page.js("return document.querySelector('[data-part=custom-note] .saved-words').textContent") \
            == "Every agent’s effort: Extra high."
        assert set(effort.state()["agents"].values()) == {"xhigh"}
        assert effort.level("haskap") == "auto"
        page.shot(str(tmp_path / "effort-all.png"))
        effort.set_level("critic", "low")
        page.js("location.reload(); return 1")
        page.js("await until(() => document.querySelector('#aw-together'), 30000); document.querySelector('#aw-together').click();"
                " await until(() => document.querySelector('[data-part=effort-all]'), 10000); return 1")
        assert page.js("return document.querySelectorAll('[data-part=effort-all] [aria-checked=true]').length") == 0
        assert page.js("return document.querySelector('[data-part=effort-all-said]').textContent") == \
            "Mixed: each agent has its own."
        assert not page.errors, page.errors
    finally:
        page.close()
