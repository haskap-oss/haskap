# tests/ui/test_planner_trash.py
# Purpose: Checks that a conversation with Haskap (the sidebar's "planner-…" conversations) is
#   deleted, restored, pinned and deleted permanently like any conversation, through the real UI
#   server: it goes to Trash and is listed there with its title, Restore brings it back, Pin
#   keeps it, permanent deletion only from Trash removes its record and keeps its runs, and a
#   turn still answering blocks deletion. Automatic grouping places it in its project's group.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The world is tests/support/github_world.py's (the real UI server, signed in). The conversation
# is a saved record written into Haskap's conversation store; no model is asked anything.
from __future__ import annotations

import json

import pytest

from harness.haskap_agents import conversation
from harness.record import conversations as conv
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import get, post


# Saves a conversation with Haskap started on the project at path. Returns: its id.
def _planner(cid: str, path: str = "", request: str = "Make a word counter") -> str:
    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"id": cid, "kind": "planner", "version": 1, "request": request, "messages": [],
           "runs": [], "created": 1.0, "updated": 1.0, "state": "open"}
    if path:
        doc["project"] = {"name": "demo", "path": path}
    (folder / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


def test_a_conversation_with_haskap_goes_to_trash_and_back_and_is_deleted(ui):
    cid = _planner("planner-0123456789abcdef")
    root = ui["state"].tickets_root
    status, r = post(ui, f"/api/conversation/{cid}/trash", {})
    assert status == 200 and r["trashed"] and r["kind"] == "planner", r
    assert r["title"] == "Make a word counter"
    t = get(ui, "/api/trash")
    item = next(x for x in t["items"] if x["id"] == cid)
    assert item["title"] == "Make a word counter" and item["kind"] == "planner"
    # Restore brings it back; Pin keeps it.
    status, r = post(ui, f"/api/conversation/{cid}/restore", {})
    assert status == 200 and r["restored"] and not conv.get(root, cid).get("trashed_at")
    status, r = post(ui, f"/api/conversation/{cid}/pin", {"pinned": True})
    assert status == 200 and r["pinned"] and conv.get(root, cid)["pinned"]
    # Permanent deletion: refused outside Trash, then removes its record from Trash.
    status, r = post(ui, f"/api/conversation/{cid}/purge", {"confirm": True})
    assert status == 409, r
    post(ui, f"/api/conversation/{cid}/trash", {})
    status, r = post(ui, f"/api/conversation/{cid}/purge", {"confirm": True})
    # (It had no workspace of Haskap's: harness.haskap_agents.workspace.)
    assert status == 200 and r["deleted"] and r["removed"] == {"conversation": True,
                                                               "workspace": False}, r
    assert not (conversation.store() / f"{cid}.json").exists()


def test_haskap_answering_blocks_deleting_its_conversation(ui):
    cid = _planner("planner-fedcba9876543210")
    with conversation._lock(cid):
        status, r = post(ui, f"/api/conversation/{cid}/trash", {})
    assert status == 409 and r["kind"] == "blocked", r
    assert "Haskap is answering" in r["error"]
    status, r = post(ui, f"/api/conversation/{cid}/trash", {})
    assert status == 200 and r["trashed"], r


def test_a_conversation_with_haskap_is_grouped_into_its_project(ui, tmp_path):
    work = tmp_path / "word-tools"
    work.mkdir()
    cid = _planner("planner-00112233aabbccdd", path=str(work))
    root = ui["state"].tickets_root
    assert conv.settings(root)["auto_group"] is True
    get(ui, "/api/conversations")
    rec = conv.get(root, cid)
    assert rec.get("project_id"), rec
    project = conv.read_all(root)["projects"][rec["project_id"]]
    assert project["name"], project


# In the browser: a conversation with Haskap's row has the sliding "⋯", its menu offers Pin and
# Delete conversation, and Delete (asked first) moves it to Trash, off the list.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_its_row_has_the_sliding_menu_with_pin_and_delete(ui, tmp_path):
    from tests.support.browser import Page

    cid = _planner("planner-a1b2c3d4e5f60718", request="Tidy the word counter")
    page = Page(tmp_path / "chrome", 1440, 900)
    row = f"a.conv[href='#planner/{cid}']"
    try:
        signin.open_signed_in(page, ui, "/")
        page.js(f"await until(() => document.querySelector({json.dumps(row)}), 20000); return 1")
        # Its "⋯" (hidden at rest where the screen can hover; always shown on touch screens).
        assert page.js(f"return !!document.querySelector({json.dumps(row)} + ' .conv-more')")
        page.click(row + " .conv-more")
        items = page.js("await until(() => document.querySelector('[role=menu]')); "
                        "return [...document.querySelectorAll('[role=menu] [role=menuitem]')].map(x => x.innerText.trim())")
        assert "Pin" in items and "Delete conversation" in items, items
        page.js("[...document.querySelectorAll('[role=menu] [role=menuitem]')].find(x => x.innerText.trim() === 'Delete conversation').click(); return 1")
        page.js("await until(() => document.getElementById('delete-confirm'), 10000); document.getElementById('delete-confirm').click();"
                f" await until(() => !document.querySelector({json.dumps(row)}), 15000); return 1")
        assert conv.get(ui["state"].tickets_root, cid).get("trashed_at")
        assert not page.errors, page.errors
    finally:
        page.close()


# In the browser: a conversation with Haskap started on a project's repository is listed inside
# that project's group in the sidebar, not under Ungrouped.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_it_is_listed_inside_its_project_in_the_sidebar(ui, tmp_path):
    from tests.support.browser import Page

    work = tmp_path / "word-tools"
    work.mkdir()
    cid = _planner("planner-99aa88bb77cc66dd", path=str(work), request="Count the words")
    get(ui, "/api/conversations")
    pid = conv.get(ui["state"].tickets_root, cid)["project_id"]
    assert pid
    page = Page(tmp_path / "chrome", 1440, 900)
    row = f"a.conv[href='#planner/{cid}']"
    try:
        signin.open_signed_in(page, ui, "/")
        got = page.js(f"""await until(() => document.querySelector({json.dumps(row)}), 20000);
            const r = document.querySelector({json.dumps(row)});
            const grp = r.closest('[data-project]');
            return grp ? grp.dataset.project : (r.closest('[data-part]') || {{}}).dataset?.part || ''""")
        assert got == pid, got
        assert not page.errors, page.errors
    finally:
        page.close()
