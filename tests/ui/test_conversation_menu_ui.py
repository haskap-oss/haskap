# tests/ui/test_conversation_menu_ui.py
# Purpose: Checks in Chrome, at desktop and phone size, the sidebar conversations' context menu
#   (the "..." button, Shift+F10 and the arrow keys), deleting with its
#   confirmation, "Don't ask me again", the toast's Undo, Pin, Trash with Restore and Delete
#   permanently, the refusal of a conversation with unfinished work, and the conversation settings
#   in Settings, Appearance (asking again, automatic deletion with its days and the preview).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in,
# one run awaiting approval). Conversations are synthetic session files; everything the page does
# goes through the real routes (harness.ui.conversation_care). No model is asked anything.
# HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import json

import pytest

from harness.decide import conversations as conv
from harness.decide import spec_session
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import get
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("conversation-menu")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
ROW = "a.conv[href='#session/{}']"


# Saves a synthetic conversation titled by its objective; run_ids links runs to it.
# Returns: its session id.
def _conversation(ui, objective, run_ids=()):
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective,
                             run_ids=list(run_ids))
    spec_session.append(s, "human", objective, request_id="r-" + s.session_id)
    spec_session.append(s, "spec", "Which file should change?")
    spec_session.save(s, ui["state"].tickets_root)
    return s.session_id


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
            assert page.js("return !document.getElementById('conv-menu') && document.activeElement.getAttribute('href')") == f"#session/{a}"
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
            assert page.js("return !document.getElementById('conv-menu') && document.body.classList.contains('nav-open')"), \
                "Escape closes the menu, not the list"
            page.click(ROW.format(a) + " .conv-more")
            m = page.js("await until(() => document.getElementById('conv-menu'), 3000); " + MENU)
            assert m["target"] == a, m
            # The menu has no Open: the row itself opens the conversation.
            assert not page.js("return !!document.getElementById('cm-open')")
            _key(page, "Escape", "Escape", 27)
            page.click(ROW.format(a))
            assert page.js(f"await until(() => location.hash === '#session/{a}'); return location.hash") == f"#session/{a}"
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
        # Opened from its address, a conversation in Trash says so and offers Restore.
        note = page.js(f"open('session', {b!r}); await until(() => document.querySelector('[data-part=trashed-note]'));"
                       " return document.querySelector('[data-part=trashed-note]').innerText")
        assert "This conversation is in Trash. Restore it to continue." in note

        # Trash: both, newest first; Restore one; delete the other permanently, confirmed.
        page.js("document.querySelectorAll('#toasts .toast').forEach(t => t.remove()); return 1")
        side()
        assert page.js("await until(() => !document.getElementById('nav-trash').hidden); return document.getElementById('nav-trash').textContent") == "Trash (2)"
        page.click("#nav-trash")
        t = page.js("await until(() => document.querySelectorAll('[data-part=trash-item]').length === 2);"
                    " return {ids: [...document.querySelectorAll('[data-part=trash-item]')].map(x => x.dataset.id),"
                    "  text: document.querySelector('[data-part=trash]').innerText, hash: location.hash}")
        assert t["hash"] == "#settings/appearance/trash" and t["ids"] == [b, a], t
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
        assert not spec_session.path_for(root, a).exists()
        assert spec_session.path_for(root, b).is_file()
        assert not page.errors, page.errors
    finally:
        page.close()


# A conversation with a paused run cannot be deleted: the page says why and links the run; nothing
# is moved. One whose change waits for an approval decision can: the dialog and the toast say the
# change was not approved and nothing is published.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_blocked_deletion_says_what_to_finish(ui, tmp_path, size):
    from harness.record import events
    from tests.support import audit_fixture as af

    root = ui["state"].tickets_root
    c = _conversation(ui, "Make total() return the plain sum.", run_ids=["run-1"])
    p = _conversation(ui, "Count the words in a file.")
    d = ui["world"]["run_dir"].parent / "run-20261019-pz01"
    af.write(d, af.run_start(objective="count words"),
             events.SpecSessionLinked(ticket_path="", session_id=p, file="spec_session.jsonl"),
             af.outcome("paused_by_owner"), af.run_end())
    (d / "spec_session.jsonl").write_text(spec_session.path_for(root, p).read_text())
    page = _open(ui, tmp_path, size)

    # Opens row cid's menu and chooses Delete conversation.
    def delete(cid):
        _more(page, ROW.format(cid))
        page.click("#cm-delete")
    try:
        delete(p)
        page.click("#delete-confirm")
        b = page.js("await until(() => document.querySelector('[data-part=delete-blocked]'));"
                    " const s = document.querySelector('[data-part=delete-blocked]');"
                    " return {text: s.innerText, states: [...s.querySelectorAll('li')].map(l => l.dataset.state),"
                    "  link: (s.querySelector('a') || {}).getAttribute && s.querySelector('a').getAttribute('href')}")
        assert b["states"] == ["paused"] and "A run of this conversation is paused and waits to continue." in b["text"], b
        assert "run-20261019" not in b["text"], "no run ids in the words"
        assert "Continue the run or end it" in b["text"] and b["link"] == "#run/run-20261019-pz01"
        _shot(page, "6-blocked", size)
        assert conv.get(root, p)["trashed_at"] == ""
        page.js("document.querySelector('[data-part=delete-blocked] [data-part=dialog-actions] button').click(); return 1")
        # A change waiting for approval: said, then deleted.
        if size == "phone" and not page.js("return document.body.classList.contains('nav-open')"):
            page.js("document.getElementById('menu').click(); await new Promise(r => setTimeout(r, 350)); return 1")
        delete(c)
        line = page.js("await until(() => document.querySelector('[data-part=delete-unapproved]'));"
                       " return document.querySelector('[data-part=delete-unapproved]').textContent")
        assert line == "Its change was not approved. Nothing is published."
        _shot(page, "6b-unapproved-dialog", size)
        page.click("#delete-confirm")
        toast = page.js("await until(() => document.querySelector('[data-part=trash-toast]'));"
                        " return document.querySelector('[data-part=trash-toast]').innerText")
        assert "Its change was not approved. Nothing is published." in toast
        assert conv.get(root, c)["trashed_at"]
        assert not page.errors, page.errors
    finally:
        page.close()


# Settings, Appearance: asking again is reversible; automatic deletion offers 7 to 180 days or a custom
# number, refuses 0 and 3651 in words, shows the server's preview before it is turned on, and saves.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_appearance_conversation_settings(ui, tmp_path, size):
    root = ui["state"].tickets_root
    _conversation(ui, "Add a word counter to the text tools.")
    conv.save_settings(root, ask_before_delete=False)
    page = _open(ui, tmp_path, size)
    try:
        page.js("open('settings', 'appearance'); await until(() => document.getElementById('cleanup-preview')"
                " && document.getElementById('cleanup-preview').textContent); return 1")
        s = page.js("""return {ask: document.getElementById('ask-before-delete').checked,
            auto: document.getElementById('auto-cleanup').checked,
            options: [...document.querySelectorAll('#cleanup-days option')].map(o => o.textContent),
            days: document.getElementById('cleanup-days').value,
            preview: document.getElementById('cleanup-preview').textContent,
            text: document.querySelector('[data-part=conversation-settings]').innerText}""")
        assert s["ask"] is False and s["auto"] is False and s["days"] == "30", s
        assert s["options"] == ["7", "30", "60", "90", "180", "Custom…"]
        assert s["preview"] == "If turned on: No conversations would be moved to Trash."
        assert ("Pinned conversations and conversations with unfinished work or a change waiting for your approval"
                " are never deleted automatically.") in s["text"]
        page.click("#ask-before-delete")
        page.js("await until(() => document.getElementById('ask-before-delete').checked && !document.getElementById('ask-before-delete').disabled); return 1")
        assert get(ui, "/api/conversation-settings")["ask_before_delete"] is True
        # Custom days: refused in words, then accepted.
        page.js("const s = document.getElementById('cleanup-days'); s.value = 'custom'; s.dispatchEvent(new Event('change')); return 1")
        for bad, words in (("0", "at least 1"), ("3651", "at most 3650")):
            page.js(f"const c = document.getElementById('cleanup-custom'); c.value = {bad!r}; c.dispatchEvent(new Event('change'));"
                    f" await until(() => !document.getElementById('cleanup-error').hidden"
                    f" && document.getElementById('cleanup-error').textContent.includes({words!r})); return 1")
        page.js("const c = document.getElementById('cleanup-custom'); c.value = '45'; c.dispatchEvent(new Event('change'));"
                " await until(() => document.getElementById('cleanup-error').hidden); return 1")
        page.click("#auto-cleanup")
        page.js("await until(() => document.getElementById('auto-cleanup').checked && !document.getElementById('auto-cleanup').disabled"
                " && document.getElementById('cleanup-preview').textContent === 'No conversations would be moved to Trash.'); return 1")
        saved = get(ui, "/api/conversation-settings")
        assert saved["auto_cleanup"] is True and saved["auto_cleanup_days"] == 45, saved
        page.js("document.getElementById('settings-heading').scrollIntoView(); return 1")
        _shot(page, "7-appearance", size)
        assert not page.errors, page.errors
    finally:
        page.close()


# A run whose conversation is moved to Trash while its Approve tab is open: the page says so at
# once with Restore and offers no decision (the server refuses one); Restore brings the decision
# back. Once the conversation is deleted permanently, the run says so, and the conversation's own
# address says it was deleted, links the run it kept and has no composer. The tab's title follows.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_run_of_a_trashed_conversation_says_so_and_offers_no_decision(ui, tmp_path, size):
    from tests.support.github_world import post

    root = ui["state"].tickets_root
    c = _conversation(ui, "Make total() return the plain sum.", run_ids=["run-1"])
    page = _open(ui, tmp_path, size)
    approve = ("return {hold: (document.querySelector('[data-part=run-hold]') || {}).innerText || '',"
               " decision: !!document.querySelector('#panel-approve [data-part=approve-decision]'),"
               " approveButton: [...document.querySelectorAll('#panel-approve button')].some(b => /^Approve/.test(b.textContent)),"
               " head: document.querySelector('[data-part=run-headline]').innerText,"
               " dot: !!document.querySelector('[data-part=tab-attention]'),"
               " held: (document.querySelector('#panel-approve [data-part=approve-held]') || {}).innerText || ''}")
    try:
        page.js("open('run', 'run-1', 'approve');"
                " await until(() => document.querySelector('#panel-approve [data-part=approve-decision]'), 30000); return 1")
        assert page.js(approve)["hold"] == ""
        if size == "phone":
            page.js("document.getElementById('menu').click(); await new Promise(r => setTimeout(r, 350)); return 1")
        _more(page, ROW.format(c))
        page.click("#cm-delete")
        dialog = page.js("await until(() => document.querySelector('[data-part=delete-dialog]'));"
                         " return document.querySelector('[data-part=delete-dialog]').innerText")
        assert "while it is in Trash nothing of its runs can be approved, published or continued" in dialog, dialog
        page.click("#delete-confirm")
        got = page.js("await until(() => document.querySelector('[data-part=run-hold]'), 20000); " + approve)
        assert got["hold"].startswith("This run’s conversation “Make total() return the plain sum” is in Trash."), got
        assert not got["decision"] and not got["approveButton"] and got["head"] == "Its conversation is in Trash", got
        assert not got["dot"], "the Approve tab is not marked as waiting for a decision"
        assert got["held"] == "No decision is offered here: its conversation is in Trash. Restore it above to decide.", got
        assert conv.get(root, c)["trashed_at"]
        assert page.js("await until(() => !document.querySelector(\"#side a.conv[href='#run/run-1']\"), 10000); return 1")
        if size == "phone":
            page.js("document.querySelectorAll('#toasts .toast').forEach(t => t.remove()); setNav(false); return 1")
        _shot(page, "7-run-in-trash", size)
        page.click("[data-part=run-hold-restore]")
        got = page.js("await until(() => !document.querySelector('[data-part=run-hold]')"
                      " && document.querySelector('#panel-approve [data-part=approve-decision]'), 20000); " + approve)
        assert got["decision"] and got["dot"] and conv.get(root, c)["trashed_at"] == "", got

        # Deleted permanently: the run says so; the conversation's address says it was deleted.
        assert post(ui, f"/api/session/{c}/trash", {})[0] == 200
        assert post(ui, f"/api/session/{c}/purge", {"confirm": True})[0] == 200
        page.js("open('run', 'run-1', 'approve'); await until(() => document.querySelector('[data-part=run-hold][data-state=deleted]'), 20000); return 1")
        got = page.js(approve)
        assert "was deleted permanently" in got["hold"] and not got["decision"] and got["head"] == "Its conversation was deleted", got
        assert not page.js("return !!document.querySelector('[data-part=run-hold-restore]')")
        gone = page.js(f"open('session', {c!r}); await until(() => document.querySelector('[data-part=conversation-gone]'), 20000);"
                       " const g = document.querySelector('[data-part=conversation-gone]');"
                       " return {kind: g.dataset.kind, text: g.innerText, runs: [...g.querySelectorAll('a')].map(a => a.getAttribute('href')),"
                       "  title: document.getElementById('title').textContent, doc: document.title,"
                       "  composer: !document.getElementById('box').hidden && !document.getElementById('composer').hidden}")
        assert gone["kind"] == "deleted" and "deleted permanently" in gone["text"], gone
        assert gone["runs"] == ["#run/run-1"] and gone["title"] == "Conversation deleted", gone
        assert gone["doc"] == "Conversation deleted · Haskap" and not gone["composer"], gone
        _shot(page, "8-deleted-conversation", size)
        assert not page.errors, page.errors
    finally:
        page.close()


# A run started from a terminal (listed by its task, no conversation) has Delete run in its menu,
# with the same confirmation, Trash and Undo as a conversation.
def test_a_run_started_from_a_terminal_is_deleted_from_its_menu(ui, tmp_path):
    from tests.support import audit_fixture as af

    root = ui["state"].tickets_root
    af.write(ui["world"]["run_dir"].parent / "run-20261020-term", af.run_start(objective="Tidy the logs."),
             af.outcome("no_change_needed"), af.run_end())
    page = _open(ui, tmp_path, "desktop")
    row = "a.conv[href='#run/run-20261020-term']"
    try:
        page.js(f"await until(() => document.querySelector({json.dumps(row)}), 20000); return 1")
        _more(page, row)
        m = page.js("await until(() => document.getElementById('conv-menu')); " + MENU)
        assert m["target"] == "run-20261020-term" and m["items"][-1] == "Delete run", m
        page.click("#cm-delete")
        d = page.js("await until(() => document.querySelector('[data-part=delete-dialog]'));"
                    " return document.querySelector('[data-part=delete-dialog]').innerText")
        assert "Delete this run?" in d and "Its record, evidence and Git records are kept." in d, d
        page.click("#delete-confirm")
        page.js(f"await until(() => document.querySelector('[data-part=trash-toast]') && !document.querySelector({json.dumps(row)})); return 1")
        assert conv.get(root, "run-20261020-term")["trashed_at"]
        page.click("#trash-undo")
        page.js(f"await until(() => document.querySelector({json.dumps(row)}), 20000); return 1")
        assert conv.get(root, "run-20261020-term")["trashed_at"] == ""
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
        assert value == "Add a word counter to the text tools"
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
