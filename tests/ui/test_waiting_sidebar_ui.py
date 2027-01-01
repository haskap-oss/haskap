# tests/ui/test_waiting_sidebar_ui.py
# Purpose: Checks in Chrome that the sidebar's Needs your attention box holds a conversation with
#   Haskap that waits for the person's answer, that its rows are shortcuts that open and act on the
#   same records as the list's, that the conversation menus name the project of the conversation
#   they act on ("Remove from <project>", "Move to another project"), and that a hovered card stays.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in).
# Conversations are synthetic conversations with Haskap. Every change goes through the real routes,
# and the store (harness.record.conversations) is read to check what was kept. No model is asked
# anything. HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import json

import pytest

from harness.haskap_agents import conversation
from harness.record import conversations as conv
from tests.support import phone_layout, signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("needs-attention")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HOME = "#list a.conv[data-id='{}']"
WAIT = "#jobs [data-part=waiting] a.conv[data-id='{}']"


# Saves a synthetic conversation with Haskap titled by its objective. answered=False leaves it
# asking the person (Haskap's question waits for an answer); True leaves nothing waiting.
# Returns: its id.
def _conversation(ui, objective, *, answered=False):
    import secrets

    cid = "planner-" + secrets.token_hex(8)
    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"id": cid, "kind": "planner", "version": 1, "request": objective,
           "messages": [{"who": "person", "text": objective, "at": 1.0},
                        {"who": "planner", "text": "Which file should change?", "at": 2.0}],
           "runs": [], "created": 1.0, "updated": 2.0, "state": "open" if answered else "asking"}
    (folder / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


# Opens a signed-in Chrome page at size on the empty page, the sidebar drawn (shown on a phone).
# Returns: the Page.
def _open(ui, tmp_path, size, name=""):
    page = Page(tmp_path / f"chrome-{size}{name}", *SIZES[size])
    signin.open_signed_in(page, ui, "/")
    page.js("await until(() => document.querySelector('#list a.conv'), 20000); return 1")
    _side(page, size)
    return page


# Shows the phone's sidebar when the page closed it.
def _side(page, size):
    if size == "phone" and not page.js("return document.body.classList.contains('nav-open')"):
        page.js("document.getElementById('menu').click(); await until(() => document.body.classList.contains('nav-open'));"
                " await new Promise(r => setTimeout(r, 350)); return 1")


# Saves a viewport screenshot named name at size when screenshots are wanted.
def _shot(page, name, size):
    if SHOTS.parts:
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        page.shot(SHOTS / f"{name}-{size}.png")


# Returns: Needs your attention as drawn: each row's id, kind, conversation, address and title; and
#   every row in the list by id (the same, with the project section it is in and whether it is nested).
SIDE = """const box = document.querySelector('#jobs [data-part=waiting]');
  const row = r => ({id: r.dataset.id, kind: r.dataset.kind, conversation: r.dataset.conversation,
    href: r.getAttribute('href'), title: r.querySelector('.l').innerText.trim(), nested: r.classList.contains('nested')});
  const rows = box ? [...box.querySelectorAll('a.conv')].map(row) : [];
  const home = {};
  for (const r of document.querySelectorAll('#list a.conv')) {
    const sec = r.closest('[data-part=project]');
    home[r.dataset.id] = {...row(r), project: sec ? sec.querySelector('.proj-name').textContent : ''};
  }
  return {rows, home}"""


# Waits until Needs your attention holds exactly the ids want (in any order). Returns: SIDE.
def _waiting(page, want):
    page.js(f"""const want = {json.dumps(sorted(want))};
      await until(() => JSON.stringify([...document.querySelectorAll('#jobs [data-part=waiting] a.conv')]
        .map(r => r.dataset.id).sort()) === JSON.stringify(want), 30000); return 1""")
    return page.js(SIDE)


# Opens the menu of the row selector names with its "..." button (the pointer over the row first, as
#   a person's is on a desktop) and returns its target and items (label, tooltip, accessible name).
def _menu(page, selector, size):
    # A toast that covers the row on a phone is dismissed first, as a person would.
    page.js("document.getElementById('conv-menu') && closeConvMenu(false);"
            " document.querySelectorAll('#toasts .toast').forEach(t => t.remove()); return 1")
    at = page.js(f"const e = document.querySelector({json.dumps(selector)}); e.scrollIntoView({{block: 'center'}});"
                 " const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]")
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=at[0], y=at[1])
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.click(selector + " .conv-more")
    return page.js("""const m = await until(() => document.getElementById('conv-menu'));
      return {target: m.dataset.target, items: [...m.querySelectorAll('[role=menuitem]')].map(b => b.textContent),
        tips: Object.fromEntries([...m.querySelectorAll('[role=menuitem]')].map(b => [b.id, [b.title, b.getAttribute('aria-label') || '']]))}""")


# Types value into the one-field dialog that is open and saves it.
def _answer_dialog(page, value):
    page.js(f"const i = await until(() => document.getElementById('proj-ask'), 10000); i.value = {json.dumps(value)}; return 1")
    page.click("[data-part=proj-save]")


# Chooses project name in the open Move dialog and moves.
def _choose_project(page, name):
    page.js(f"""const r = await until(() => [...document.querySelectorAll('input[name=proj-choice]')]
        .find(x => x.parentElement.innerText.trim() === {json.dumps(name)}), 10000); r.click(); return 1""")
    page.click("[data-part=proj-move]")


# At phone size the "..." of a row in Needs your attention opens the menu of its conversation, and a tap
# opens the same conversation.
def test_needs_your_attention_on_a_phone(ui, tmp_path):
    root = ui["state"].tickets_root
    tools = conv.create_project(root, "Text tools")
    ask = _conversation(ui, "Add a word counter to the text tools.")
    conv.set_project(root, ask, tools["id"])
    page = _open(ui, tmp_path, "phone")
    try:
        _waiting(page, [ask])
        _shot(page, "3-needs-attention", "phone")
        m = _menu(page, WAIT.format(ask), "phone")
        assert m["target"] == ask and "Remove from Text tools" in m["items"], m
        _shot(page, "4-menu", "phone")
        page.js("closeConvMenu(false); return 1")
        page.click(WAIT.format(ask))
        page.js(f"await until(() => view.id === '{ask}' && location.hash === '#planner/{ask}'); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# The project items of a conversation's menus name its project as the store says it now: "Remove from
# <project>" and "Move to another project" in a project, "Move to project" and no removal in Ungrouped;
# right after a rename of the project and after a move; a long name whole in its tooltip and accessible
# name; the right conversation with several projects open. Removing puts the conversation in
# Ungrouped and deletes nothing.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_menu_labels_follow_the_project_of_the_conversation(ui, tmp_path, size):
    root = ui["state"].tickets_root
    a_proj, b_proj = conv.create_project(root, "test"), conv.create_project(root, "Research Experiments")
    a = _conversation(ui, "Count the words in a file.", answered=True)
    b = _conversation(ui, "Plot the results of the trial.", answered=True)
    loose = _conversation(ui, "Try a quick idea.", answered=True)
    conv.set_project(root, a, a_proj["id"])
    conv.set_project(root, b, b_proj["id"])
    page = _open(ui, tmp_path, size)
    try:
        m = _menu(page, HOME.format(a), size)
        assert m["target"] == a and m["items"] == ["Rename", "Pin", "Move to another project", "Remove from test",
                                                   "Delete conversation"], m
        m = _menu(page, HOME.format(b), size)
        assert m["target"] == b and "Remove from Research Experiments" in m["items"], m
        m = _menu(page, HOME.format(loose), size)
        assert m["target"] == loose and m["items"] == ["Rename", "Pin", "Move to project", "Delete conversation"], m
        page.js("closeConvMenu(false); return 1")

        # The project is renamed to a long name: the menu says it at once, whole in its tooltip.
        long = "Research on the reading speed of very long project names"
        page.click(f"[data-part=project][data-project='{a_proj['id']}'] [data-part=project-menu]")
        page.click("#project-rename")
        _answer_dialog(page, long)
        page.js(f"await until(() => [...document.querySelectorAll('.proj-name')].some(x => x.textContent === {json.dumps(long)}), 30000); return 1")
        _side(page, size)
        m = _menu(page, HOME.format(a), size)
        assert m["target"] == a and m["tips"]["cm-unproject"] == ["Remove from " + long, "Remove from " + long], m
        _shot(page, "5-menu-long-name", size)

        # Moved to the other project: the label names it.
        page.click("#cm-move")
        page.js("await until(() => document.querySelector('.modal')); return 1")
        _choose_project(page, "Research Experiments")
        page.js(f"""await until(() => document.querySelector({json.dumps(HOME.format(a))})
            && document.querySelector({json.dumps(HOME.format(a))}).closest('[data-project="{b_proj['id']}"]'), 30000); return 1""")
        _side(page, size)
        assert "Remove from Research Experiments" in _menu(page, HOME.format(a), size)["items"]

        # Removed: Ungrouped, nothing deleted, and the menu offers "Move to project" only.
        page.click("#cm-unproject")
        page.js(f"""await until(() => document.querySelector({json.dumps(HOME.format(a))})
            && !document.querySelector({json.dumps(HOME.format(a))}).closest('[data-part=project]'), 30000); return 1""")
        rec = conv.get(root, a)
        assert rec["project_id"] == "" and rec["project_source"] == "manual" and rec["trashed_at"] == ""
        assert (conversation.store() / f"{a}.json").is_file()
        page.js("await until(() => [...document.querySelectorAll('[data-part=project-toast]')]"
                ".some(t => t.innerText.includes('Research Experiments')), 10000); return 1")
        _side(page, size)
        m = _menu(page, HOME.format(a), size)
        assert "Move to project" in m["items"] and not any(x.startswith("Remove from") for x in m["items"]), m
        page.js("closeConvMenu(false); return 1")

        # From the keyboard too (desktop).
        if size == "desktop":
            page.js(f"document.querySelector({json.dumps(HOME.format(loose))}).focus(); return 1")
            for kind in ("rawKeyDown", "keyUp"):
                page.call("Input.dispatchKeyEvent", type=kind, key="F10", code="F10", windowsVirtualKeyCode=121, modifiers=8)
            m = page.js("const m = await until(() => document.getElementById('conv-menu'));"
                        " return {target: m.dataset.target, items: [...m.querySelectorAll('[role=menuitem]')].map(b => b.textContent)}")
            assert m["target"] == loose and "Move to project" in m["items"], m
        assert not page.errors, page.errors
    finally:
        page.close()


# A pointer resting on a toast holds it past its time, and says so (its bar stops and "Paused"
# shows); moving away lets it finish what was left of its time and go.
def test_a_hovered_toast_stays_and_says_it_is_paused(ui, tmp_path):
    page = Page(tmp_path / "chrome", 1440, 900)
    try:
        signin.open_signed_in(page, ui, "/")
        page.js("await until(() => document.getElementById('toasts'), 20000);"
                " const t = el('div', 'toast'); t.id = 'held-toast'; t.append(el('div', 'tb', 'Saved.'));"
                " $('#toasts').append(toastLife(t, 2500)); return 1")
        phone_layout.settle(page)   # placeToasts has lifted it clear of the composer
        x, y = page.js("const r = document.getElementById('held-toast').getBoundingClientRect();"
                       " return [r.left + r.width / 2, r.top + r.height / 2]")
        page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        page.js("await new Promise(r => setTimeout(r, 3000)); return 1")   # well past its 2.5 s
        held = page.js("const t = document.getElementById('held-toast'); if (!t) return null;"
                       " const s = t.querySelector('.toast-held'), b = t.querySelector('.toast-life');"
                       " return {held: t.classList.contains('held'), said: s.textContent,"
                       " shown: getComputedStyle(s).opacity, bar: getComputedStyle(b).animationPlayState}")
        page.call("Input.dispatchMouseEvent", type="mouseMoved", x=5, y=5)
        page.js("await until(() => !document.getElementById('held-toast'), 5000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert held == {"held": True, "said": "Paused", "shown": "1", "bar": "paused"}, held


# A conversation whose record is damaged in one part keeps its row, which says so; the others keep theirs and say nothing.
@pytest.mark.parametrize("size", SIZES)
def test_a_damaged_record_keeps_its_row_and_says_so(ui, tmp_path, size):
    whole, damaged = (_conversation(ui, text, answered=True) for text in ("Name the files", "Count the lines"))
    path = conversation.store() / f"{damaged}.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "runs": 7}), encoding="utf-8")
    page = _open(ui, tmp_path, size)
    try:
        said = page.js("""const out = {}; for (const r of document.querySelectorAll('#list a.conv')) {
            const d = r.querySelector('[data-part=side-record-damaged]');
            out[r.dataset.id] = [r.querySelector('.l').innerText.trim(), d ? d.innerText : '', d ? d.scrollWidth <= d.clientWidth : true]; }
          return out""")
        _shot(page, "damaged-record", size)
        assert said[whole] == ["Name the files", "", True], said
        assert said[damaged] == ["Count the lines", "Part of this conversation\u2019s record cannot be read.", True], said
        assert not page.errors, page.errors
    finally:
        page.close()
