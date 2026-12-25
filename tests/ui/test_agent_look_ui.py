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
