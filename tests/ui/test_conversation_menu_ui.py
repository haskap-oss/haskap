# tests/ui/test_conversation_menu_ui.py
# Purpose: Checks in Chrome, at desktop and phone size, the sidebar conversations' context menu
#   (the "..." button, Shift+F10 and the arrow keys), deleting with its
#   confirmation, "Don't ask me again", the toast's Undo, Pin, Trash with Restore and Delete
#   permanently, the refusal of a conversation with unfinished work, and the conversation settings
#   in Settings, System, Appearance (asking again, automatic deletion with its days and the preview).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in,
# one run awaiting approval). Conversations are synthetic conversations with Haskap; everything the page does
# goes through the real routes (harness.ui.conversation_care). No model is asked anything.
# HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import json
import time

import pytest

from harness.haskap_agents import conversation
from harness.record import conversations as conv
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import get
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("conversation-menu")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
ROW = "a.conv[href='#planner/{}']"


# Saves a synthetic conversation with Haskap titled by its objective, with Haskap's question.
# Returns: its id.
def _conversation(ui, objective):
    import secrets

    cid = "planner-" + secrets.token_hex(8)
    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    # (Used just now, so automatic cleanup would not move it.)
    now = time.time()
    doc = {"id": cid, "kind": "planner", "version": 1, "request": objective,
           "messages": [{"who": "person", "text": objective, "at": now - 1},
                        {"who": "planner", "text": "Which file should change?", "at": now}],
           "runs": [], "created": now - 1, "updated": now, "state": "open"}
    (folder / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


# Opens a signed-in Chrome page at size on the empty page, the sidebar drawn (shown on a phone).
# Returns: the Page.
def _open(ui, tmp_path, size):
    from tests.support.browser import Page

    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    signin.open_signed_in(page, ui, "/")
    page.js("await until(() => document.querySelector('#list a.conv'), 20000); return 1")
    if size == "phone":
        page.js("document.getElementById('menu').click(); await until(() => document.body.classList.contains('nav-open'));"
                " await new Promise(r => setTimeout(r, 350)); return 1")
    return page


# Saves a viewport screenshot named name at size when screenshots are wanted.
def _shot(page, name, size):
    if SHOTS.parts:
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        page.shot(SHOTS / f"{name}-{size}.png")


# The open menu: its target, item labels and which item has focus.
MENU = """const m = document.getElementById('conv-menu'); if (!m) return null;
  return {target: m.dataset.target, items: [...m.querySelectorAll('[role=menuitem]')].map(b => b.textContent),
          focus: document.activeElement.textContent, role: m.getAttribute('role')}"""


# Clicks the "..." of the row selector names, the pointer over the row first as a person's is.
def _more(page, selector):
    at = page.js(f"const e = document.querySelector({json.dumps(selector)}); e.scrollIntoView({{block: 'center'}});"
                 " const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]")
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=at[0], y=at[1])
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.click(selector + " .conv-more")


# A key with modifiers (8 = Shift) on whatever has focus.
def _key(page, key, code, vk, modifiers=0):
    for kind in ("rawKeyDown", "keyUp"):
        page.call("Input.dispatchKeyEvent", type=kind, key=key, code=code, windowsVirtualKeyCode=vk,
                  modifiers=modifiers)


# The menu on each kind of opening, for the row it was opened on: the "..." button (desktop and phone,
# which does not open the row), and Shift+F10 then the arrow keys and Escape (desktop).
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_menu_opens_on_the_targeted_row(ui, tmp_path, size):
    a = _conversation(ui, "Add a word counter to the text tools.")
    b = _conversation(ui, "Fix the date parser for leap years.")
    page = _open(ui, tmp_path, size)
    try:
        want = ["Rename", "Pin", "Move to project", "Delete conversation"]
        if size == "desktop":
            _more(page, ROW.format(a))
            m = page.js("await until(() => document.getElementById('conv-menu')); " + MENU)
            assert m["target"] == a and m["items"] == want and m["focus"] == "Rename", m
            assert page.js("return location.hash") in ("", "#"), "the button does not open the row"
            assert m["role"] == "menu"
            _shot(page, "1-menu", size)
            # Keyboard: down twice, up once, End, Escape back to the row.
            for key in ("ArrowDown", "ArrowDown", "ArrowUp"):
                page.press(key)
            assert page.js("return document.activeElement.textContent") == "Pin"
            _key(page, "End", "End", 35)
            assert page.js("return document.activeElement.textContent") == "Delete conversation"
            _key(page, "Escape", "Escape", 27)
            # Gone once its close has faded (page/00_menu_motion.js, about 100ms).
            assert page.js("await until(() => !document.getElementById('conv-menu'), 1000).catch(() => 0);"
                           " return !document.getElementById('conv-menu') && document.activeElement.getAttribute('href')") == f"#planner/{a}"
            # Shift+F10 on another focused row opens that row's menu.
            page.js(f"document.querySelector({json.dumps(ROW.format(b))}).focus(); return 1")
            _key(page, "F10", "F10", 121, modifiers=8)
            m = page.js("await until(() => document.getElementById('conv-menu')); " + MENU)
            assert m["target"] == b and m["focus"] == "Rename", m
            _key(page, "Escape", "Escape", 27)
        else:
            page.click(ROW.format(b) + " .conv-more")
            m = page.js("await until(() => document.getElementById('conv-menu')); " + MENU)
            assert m["target"] == b and m["items"] == want, m
            assert page.js("return location.hash") in ("", "#"), "the button does not open the row"
            _shot(page, "1-menu", size)
            _key(page, "Escape", "Escape", 27)
            assert page.js("await until(() => !document.getElementById('conv-menu'), 1000).catch(() => 0);"
                           " return !document.getElementById('conv-menu') && document.body.classList.contains('nav-open')"), \
                "Escape closes the menu, not the list"
            page.click(ROW.format(a) + " .conv-more")
            m = page.js("await until(() => document.getElementById('conv-menu'), 3000); " + MENU)
            assert m["target"] == a, m
            # The menu has no Open: the row itself opens the conversation.
            assert not page.js("return !!document.getElementById('cm-open')")
            _key(page, "Escape", "Escape", 27)
            page.click(ROW.format(a))
            assert page.js(f"await until(() => location.hash === '#planner/{a}'); return location.hash") == f"#planner/{a}"
        assert not page.errors, page.errors
    finally:
        page.close()


# Delete with its confirmation (Cancel keeps it), the toast's Undo, "Don't ask me again" (then no
# dialog, still an Undo), Pin, Trash with Restore and Delete permanently (always confirmed).
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_delete_undo_dont_ask_again_and_trash(ui, tmp_path, size):
    root = ui["state"].tickets_root
    a = _conversation(ui, "Add a word counter to the text tools.")
    b = _conversation(ui, "Fix the date parser for leap years.")
    project = conv.create_project(root, "Text tools")
    conv.set_project(root, a, project["id"])
    page = _open(ui, tmp_path, size)

    # Opens row cid's menu and chooses item.
    def menu(cid, item):
        _more(page, ROW.format(cid))
        page.js("await until(() => document.getElementById('conv-menu')); return 1")
        page.click("#" + item)

    # Opens the phone's sidebar again after the page closed it.
    def side():
        if size == "phone" and not page.js("return document.body.classList.contains('nav-open')"):
            page.js("document.getElementById('menu').click(); await new Promise(r => setTimeout(r, 350)); return 1")
    try:
        menu(a, "cm-pin")
        page.js(f"await until(() => document.querySelector({json.dumps(ROW.format(a) + ' .pin-mark')})); return 1")
        assert conv.get(root, a)["pinned"] is True
        menu(a, "cm-delete")
        d = page.js("await until(() => document.querySelector('[data-part=delete-dialog]'));"
                    " const s = document.querySelector('[data-part=delete-dialog]');"
                    " return {h: s.querySelector('h3').textContent, text: s.innerText,"
                    "  focus: document.activeElement.id, check: !!document.getElementById('delete-dont-ask')}")
        assert d["h"] == "Delete this conversation?" and d["check"] and d["focus"] == "delete-cancel", d
        for words in ("moves to Trash", "30 days", "runs, their evidence and Git records are kept",
                      "Don’t ask me again when deleting conversations."):
            assert words in d["text"], words
        _shot(page, "2-dialog", size)
        page.click("#delete-cancel")
        assert conv.get(root, a)["trashed_at"] == "" and page.js("return !document.querySelector('[data-part=delete-dialog]')")
        side()
        menu(a, "cm-delete")
        page.click("#delete-confirm")
        page.js(f"await until(() => document.querySelector('[data-part=trash-toast]') && !document.querySelector({json.dumps(ROW.format(a))})); return 1")
        assert conv.get(root, a)["trashed_at"], "moved to Trash"
        _shot(page, "3-toast-undo", size)
        page.click("#trash-undo")
        side()
        page.js(f"await until(() => document.querySelector({json.dumps(ROW.format(a))})); return 1")
        rec = conv.get(root, a)
        assert rec["trashed_at"] == "" and rec["project_id"] == project["id"], "back in its project"

        # Don't ask me again: saved, and the next deletion asks nothing but still offers Undo.
        menu(a, "cm-delete")
        page.click("#delete-dont-ask")
        page.click("#delete-confirm")
        page.js("await until(() => document.querySelector('[data-part=trash-toast]')); return 1")
        assert get(ui, "/api/conversation-settings")["ask_before_delete"] is False
        page.js("document.querySelectorAll('[data-part=trash-toast]').forEach(t => t.remove()); return 1")
        side()
        menu(b, "cm-delete")
        page.js(f"await until(() => document.querySelector('[data-part=trash-toast]') && !document.querySelector({json.dumps(ROW.format(b))})); return 1")
        assert page.js("return !document.querySelector('[data-part=delete-dialog]')")
        assert conv.get(root, b)["trashed_at"]

        # Trash: both, newest first; Restore one; delete the other permanently, confirmed.
        page.js("document.querySelectorAll('#toasts .toast').forEach(t => t.remove()); return 1")
        side()
        assert page.js("await until(() => !document.getElementById('nav-trash').hidden); return document.getElementById('nav-trash').textContent") == "Trash (2)"
        page.click("#nav-trash")
        t = page.js("await until(() => document.querySelectorAll('[data-part=trash-item]').length === 2);"
                    " return {ids: [...document.querySelectorAll('[data-part=trash-item]')].map(x => x.dataset.id),"
                    "  text: document.querySelector('[data-part=trash]').innerText, hash: location.hash}")
        assert t["hash"] == "#settings/system/trash" and t["ids"] == [b, a], t
        assert "Deleted permanently in 30 days" in t["text"] and "Project Text tools" in t["text"]
        _shot(page, "4-trash", size)
        page.click(f"[data-part=trash-item][data-id='{b}'] [data-part=trash-restore]")
        page.js("await until(() => document.querySelectorAll('[data-part=trash-item]').length === 1); return 1")
        assert conv.get(root, b)["trashed_at"] == ""
        page.click(f"[data-part=trash-item][data-id='{a}'] [data-part=trash-purge]")
        p = page.js("await until(() => document.querySelector('[data-part=purge-dialog]')"
                    " && document.activeElement.id === 'purge-cancel', 3000);"
                    " return {text: document.querySelector('[data-part=purge-dialog]').innerText, focus: document.activeElement.id}")
        assert "You cannot undo this." in p["text"] and p["focus"] == "purge-cancel", p
        _shot(page, "5-purge-dialog", size)
        page.click("#purge-confirm")
        page.js("await until(() => document.querySelector('[data-part=trash]') && /Trash is empty/.test(document.querySelector('[data-part=trash]').innerText)); return 1")
        assert not (conversation.store() / f"{a}.json").exists()
        assert (conversation.store() / f"{b}.json").is_file()
        assert not page.errors, page.errors
    finally:
        page.close()


# Settings, System, Conversations: asking again is a switch, reversible; moving inactive ones to
# Trash is Never, 7 to 180 days or a custom number, refuses 0 and 3651 in words, says the server's
# preview of what it would move, and saves; Never turns it off again.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_appearance_conversation_settings(ui, tmp_path, size):
    root = ui["state"].tickets_root
    _conversation(ui, "Add a word counter to the text tools.")
    conv.save_settings(root, ask_before_delete=False)
    page = _open(ui, tmp_path, size)
    try:
        page.js("open('settings', 'system'); await until(() => document.querySelectorAll('#cleanup-days option').length"
                " && document.getElementById('ask-before-delete').getAttribute('aria-checked') === 'false'); return 1")
        s = page.js("""return {ask: document.getElementById('ask-before-delete').getAttribute('aria-checked'),
            options: [...document.querySelectorAll('#cleanup-days option')].map(o => o.textContent),
            days: document.getElementById('cleanup-days').value,
            text: document.getElementById('settings-group-conversations').innerText}""")
        assert s["ask"] == "false" and s["days"] == "never", s
        assert s["options"] == ["Never", "After 7 days", "After 30 days", "After 60 days", "After 90 days",
                                "After 180 days", "Custom…"]
        assert "Pinned ones and those waiting on you are kept." in s["text"]
        page.click("#ask-before-delete")
        page.js("await until(() => document.getElementById('ask-before-delete').getAttribute('aria-checked') === 'true'"
                " && !document.getElementById('ask-before-delete').disabled); return 1")
        assert get(ui, "/api/conversation-settings")["ask_before_delete"] is True
        # 30 days: the preview, then saved.
        page.js("const s = document.getElementById('cleanup-days'); s.value = '30'; s.dispatchEvent(new Event('change'));"
                " await until(() => document.getElementById('cleanup-preview').textContent === 'No conversations would be moved to Trash.'); return 1")
        saved = get(ui, "/api/conversation-settings")
        assert saved["auto_cleanup"] is True and saved["auto_cleanup_days"] == 30, saved
        # Custom days: refused in words, then accepted.
        page.js("const s = document.getElementById('cleanup-days'); s.value = 'custom'; s.dispatchEvent(new Event('change')); return 1")
        for bad, words in (("0", "at least 1"), ("3651", "at most 3650")):
            page.js(f"const c = document.getElementById('cleanup-custom'); c.value = {bad!r}; c.dispatchEvent(new Event('change'));"
                    f" await until(() => !document.getElementById('cleanup-error').hidden"
                    f" && document.getElementById('cleanup-error').textContent.includes({words!r})); return 1")
        page.js("const c = document.getElementById('cleanup-custom'); c.value = '45'; c.dispatchEvent(new Event('change'));"
                " await until(() => document.getElementById('cleanup-error').hidden); return 1")
        page.js("await until(async () => (await api('/api/conversation-settings')).auto_cleanup_days === 45); return 1")
        saved = get(ui, "/api/conversation-settings")
        assert saved["auto_cleanup"] is True and saved["auto_cleanup_days"] == 45, saved
        page.js("document.getElementById('settings-heading').scrollIntoView(); return 1")
        _shot(page, "7-appearance", size)
        # Never: off again.
        page.js("const s = document.getElementById('cleanup-days'); s.value = 'never'; s.dispatchEvent(new Event('change'));"
                " await until(async () => (await api('/api/conversation-settings')).auto_cleanup === false); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# Rename, then Save without changing the automatic title: nothing is renamed, so the title keeps
# following the conversation; a changed title is the person's own.
def test_saving_the_automatic_title_unchanged_renames_nothing(ui, tmp_path):
    root = ui["state"].tickets_root
    a = _conversation(ui, "Add a word counter to the text tools.")
    page = _open(ui, tmp_path, "desktop")
    try:
        _more(page, ROW.format(a))
        page.click("#cm-rename")
        value = page.js("const i = await until(() => document.getElementById('proj-ask'), 10000); return i.value")
        # A conversation with Haskap's automatic title is the sidebar's own (its request), not the
        # store's: the box starts empty, and leaving it empty keeps that title.
        assert value == ""
        page.click("[data-part=proj-save]")
        page.js("await until(() => !document.getElementById('proj-ask')); return 1")
        assert conv.get(root, a)["title_source"] == "" and conv.get(root, a)["title"] == ""
        _more(page, ROW.format(a))
        page.click("#cm-rename")
        page.js("const i = await until(() => document.getElementById('proj-ask'), 10000); i.value = 'Word counter'; return 1")
        page.click("[data-part=proj-save]")
        page.js("await until(() => !document.getElementById('proj-ask')); return 1")
        assert conv.get(root, a)["title_source"] == "user" and conv.get(root, a)["title"] == "Word counter"
        assert not page.errors, page.errors
    finally:
        page.close()
