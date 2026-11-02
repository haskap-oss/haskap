# tests/ui/test_waiting_sidebar_ui.py
# Purpose: Checks in Chrome that the sidebar's Needs your attention box holds only what waits for a
#   decision of the person's (an approval, an open question, a budget decision, a pause at the
#   planning requests; never a failed turn's Try again), that its rows are shortcuts that open and
#   act on the same records as the list's (where every item is listed too, a run nested under its
#   conversation), that every change from a box row is kept on the one record, and that the conversation menus name the project of the
#   conversation they act on ("Remove from <project>", "Move to another project"). The toasts of
#   finished items: an answer seen in its open conversation is not toasted later, and a toast covers
#   neither the composer nor the end of a run.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in, run-1
# awaiting approval). Conversations are synthetic session files; other runs are a few synthetic audit
# records. Every change goes through the real routes, and the store (harness.decide.conversations) is
# read to check what was kept. No model is asked anything (a Task Planner turn's process is stood
# in). HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844; the
# toasts' at 1440, 768 and 390 px wide, 600 to 640 px high).

from __future__ import annotations

import json
import threading

import pytest

from harness.decide import conversations as conv
from harness.decide import spec_session
from harness.github import auth
from harness.record import events
from harness.ui import server
from tests.support import audit_fixture as af
from tests.support import phone_layout, signin
from tests.support.browser import CHROME, Page
from tests.support.github_world import ROOT, TOKEN, post, publish_cmd
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("needs-attention")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HOME = "#list a.conv[data-id='{}']"
WAIT = "#jobs [data-part=waiting] a.conv[data-id='{}']"


# Saves a synthetic conversation titled by its objective. answered=False leaves the Task Planner's
# question last (it waits for the person's answer); True puts the person's message last (nothing waits).
# failure ends the agent's turn on the person's message as failed with that failure ("timeout": the
# page offers Try again; "planning_requests": paused at the planning requests).
# Returns: its session id.
def _conversation(ui, objective, *, answered=False, failure=""):
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective)
    spec_session.append(s, "human", objective, request_id="r-" + s.session_id)
    spec_session.append(s, "spec", "Which file should change?")
    if answered or failure:
        spec_session.append(s, "human", "src/app.py", request_id="r2-" + s.session_id)
    if failure:
        spec_session.begin_operation(s, op_id="op-" + s.session_id, request_id="r2-" + s.session_id, kind="reply")
        spec_session.end_operation(s, "failed", error="The turn did not finish.", failure=failure)
    spec_session.save(s, ui["state"].tickets_root)
    return s.session_id


# Writes run run_id of conversation sid as the few audit records the run list reads, ending in status.
# Returns: run_id.
def _run(ui, run_id, sid, status):
    d = ui["world"]["run_dir"].parent / run_id
    if (d / "audit.jsonl").exists():
        (d / "audit.jsonl").unlink()
    af.write(d, af.run_start(objective="speed up the parser"),
             events.SpecSessionLinked(ticket_path="", session_id=sid, file=""),
             af.outcome(status), af.run_end())
    # Its agents' conversations, which a run that can be resumed has kept (a run with none is
    # not offered as a decision: no resume of it would start).
    (d / "conversations").mkdir(exist_ok=True)
    return run_id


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


# Starts a second UI server over the same runs and conversations, as a restart does.
# Returns: (its address and session for signin, a function that stops it).
def _restarted(ui):
    srv = server.serve(config=ui["config"], config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=ui["state"].tickets_root, port=0)
    st, was = srv.RequestHandlerClass.state, ui["state"]
    for name in ("github_api", "github_transport", "github_git", "clones_root", "target_override"):
        setattr(st, name, getattr(was, name))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    # Stops the second server.
    def stop():
        srv.shutdown()
        srv.server_close()
    return {"base": base, "session": signin.owner_session(base)}, stop


# A conversation waiting for an answer, one paused at its planning requests, a run waiting for approval
# and a run waiting for its budget are in Needs your attention, with the same id, address and
# conversation as in the list. A conversation whose turn failed (Try again),
# a conversation where nothing waits and a run whose change is not offered for approval are not. A
# run's box row reads its conversation's title; the run is also nested under its conversation, and
# in the list by date every item is listed too. Rename, move, pin, Trash and Restore from a box row
# change the one record (the conversation, never a run's own entry) and show in both places, also in a second tab and after a restart; an answer, a
# budget decision and an approval take the item out of the box and back into the list, where the
# nested run's "..." acts on its conversation.
def test_needs_your_attention_lists_only_decisions_as_the_same_rows(ui, tmp_path, monkeypatch):
    from harness import cli
    from harness.github import client as gh_client

    # GitHub connected (the stand-in's account), as approving and publishing needs.
    auth.save_token(TOKEN)
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    root = ui["state"].tickets_root
    tools, parsers = conv.create_project(root, "Text tools"), conv.create_project(root, "Parsers")
    ask = _conversation(ui, "Add a word counter to the text tools.")
    budget = _conversation(ui, "Speed up the date parser.", answered=True)
    paused = _run(ui, "run-20261019-bg01", budget, "paused_budget")
    quiet = _conversation(ui, "Fix the paginator.", answered=True)
    unoffered = _run(ui, "run-20261019-hs01", quiet, "awaiting_approval")
    retry = _conversation(ui, "Tidy the logging setup.", failure="timeout")
    planning = _conversation(ui, "Rename the settings module.", failure="planning_requests")
    conv.set_project(root, ask, tools["id"])
    conv.set_project(root, "run-1", tools["id"], kind="run")
    conv.set_project(root, budget, parsers["id"])
    page = _open(ui, tmp_path, "desktop")
    other = _open(ui, tmp_path, "desktop", "-2")
    try:
        side = _waiting(page, [ask, planning, "run-1", paused])
        rows = {r["id"]: r for r in side["rows"]}
        assert (rows[ask]["kind"], rows[ask]["conversation"]) == ("session", ask)
        assert (rows["run-1"]["kind"], rows["run-1"]["conversation"]) == ("run", "run-1")
        assert (rows[paused]["kind"], rows[paused]["conversation"]) == ("run", budget)
        # In a project a conversation is listed too (the same id, address and conversation), and a run
        # is nested under its conversation; the run's box row reads its conversation's title.
        for r in side["rows"]:
            if r["id"] in side["home"]:
                h = side["home"][r["id"]]
                assert (h["href"], h["conversation"]) == (r["href"], r["conversation"]), (r, h)
            assert r["href"] == f"#{r['kind']}/{r['id']}", r
        assert side["home"][ask]["project"] == "Text tools" and side["home"]["run-1"]["project"] == "Text tools"
        assert side["home"][paused]["nested"] and side["home"][paused]["project"] == "Parsers", side["home"]
        assert side["home"][budget]["project"] == "Parsers" and rows[paused]["title"] == side["home"][budget]["title"], side
        # A failed turn waits only for a retry: listed below, not in the box.
        assert retry not in rows and retry in side["home"], side
        assert quiet in side["home"] and unoffered in side["home"] and quiet not in rows and unoffered not in rows
        _shot(page, "1-needs-attention", "desktop")

        # By date: every item is listed, also those with a box row.
        by_date = page.js("store.set('sideView', 'recent'); await loadSidebar();"
                          " await until(() => document.querySelector('[data-part=projects-bar] .proj-hd').textContent === 'Recent');"
                          " return [...document.querySelectorAll('#list a.conv')].map(r => r.dataset.id)")
        assert {ask, planning, "run-1", paused, budget, quiet, unoffered, retry} <= set(by_date), by_date
        page.js("store.set('sideView', 'projects'); await loadSidebar(); return 1")

        # Either row opens the same conversation.
        page.click(WAIT.format(ask))
        page.js(f"await until(() => view.id === '{ask}' && location.hash === '#session/{ask}'); return 1")
        # Both are marked as the one open once the list is drawn again.
        page.js(f"await until(() => document.querySelector({json.dumps(WAIT.format(ask))}).getAttribute('aria-current') === 'page'"
                f" && document.querySelector({json.dumps(HOME.format(ask))}).getAttribute('aria-current') === 'page', 10000); return 1")
        page.js("open('none'); return 1")
        page.click(HOME.format(ask))
        page.js(f"await until(() => view.id === '{ask}' && location.hash === '#session/{ask}'); return 1")

        # Rename from the pinned row of the run that waits for its budget: its conversation is renamed,
        # no entry is made for the run, and the list (and the second tab) say the new title.
        # Its menu is its conversation's menu, as the nested row's is.
        m = _menu(page, WAIT.format(paused), "desktop")
        assert m["target"] == budget, m
        assert m["items"] == ["Rename", "Pin", "Move to another project", "Remove from Parsers",
                              "Delete conversation"], m
        assert _menu(page, HOME.format(paused), "desktop")["items"] == m["items"]
        page.click("#cm-rename")
        _answer_dialog(page, "Faster dates")
        for p in (page, other):
            p.js(f"""await until(() => document.querySelector({json.dumps(HOME.format(budget) + ' .l')}).innerText.trim() === 'Faster dates'
                && document.querySelector({json.dumps(WAIT.format(paused))}), 30000); return 1""")
        store = conv.read_all(root)["conversations"]
        assert store[budget]["title"] == "Faster dates" and store[budget]["title_source"] == "user"
        assert paused not in store and unoffered not in store, sorted(store)

        # Move from the pinned row: the conversation's project changes, and both rows follow it.
        assert _menu(page, WAIT.format(ask), "desktop")["target"] == ask
        page.click("#cm-move")
        _choose_project(page, "Parsers")
        page.js(f"""await until(() => {{ const r = document.querySelector({json.dumps(HOME.format(ask))});
            return r && r.closest('[data-part=project]').querySelector('.proj-name').textContent === 'Parsers'; }}, 30000); return 1""")
        assert conv.get(root, ask)["project_id"] == parsers["id"] and conv.get(root, ask)["project_source"] == "manual"
        assert page.js(f"return !!document.querySelector({json.dumps(WAIT.format(ask))})")

        # Pin from the pinned row: one record, shown on both rows and in both menus.
        _menu(page, WAIT.format(ask), "desktop")
        page.click("#cm-pin")
        page.js(f"await until(() => document.querySelector({json.dumps(HOME.format(ask) + ' .pin-mark')})"
                f" && document.querySelector({json.dumps(WAIT.format(ask) + ' .pin-mark')}), 30000); return 1")
        assert conv.get(root, ask)["pinned"] is True
        assert "Unpin" in _menu(page, WAIT.format(ask), "desktop")["items"]
        assert "Unpin" in _menu(page, HOME.format(ask), "desktop")["items"]
        page.js("closeConvMenu(false); return 1")

        # A restart: the same box from the same records.
        again, stop = _restarted(ui)
        third = Page(tmp_path / "chrome-restart", *SIZES["desktop"])
        try:
            signin.open_signed_in(third, again, "/")
            after = _waiting(third, [ask, planning, "run-1", paused])
            assert {(r["id"], r["conversation"], r["title"]) for r in after["rows"]} == {
                (r["id"], r["conversation"], r["title"]) for r in page.js(SIDE)["rows"]}
            assert after["home"][ask]["project"] == "Parsers"
        finally:
            third.close()
            stop()

        # Trash from the pinned row removes it from both places; Restore puts it back in its project.
        _menu(page, WAIT.format(ask), "desktop")
        page.click("#cm-delete")
        page.click("#delete-confirm")
        for p in (page, other):
            p.js(f"await until(() => !document.querySelector({json.dumps(WAIT.format(ask))})"
                 f" && !document.querySelector({json.dumps(HOME.format(ask))}), 30000); return 1")
        assert conv.get(root, ask)["trashed_at"]
        assert post(ui, f"/api/session/{ask}/restore", {})[1]["restored"]
        for p in (page, other):
            side = _waiting(p, [ask, planning, "run-1", paused])
            assert side["home"][ask]["project"] == "Parsers"
        assert conv.get(root, ask)["project_id"] == parsers["id"] and conv.get(root, ask)["pinned"] is True

        # The answer is given: it leaves the box and stays in its project.
        s = spec_session.load(root, ask)
        spec_session.append(s, "human", "src/count.py", request_id="r3-" + ask)
        spec_session.save(s, root)
        # The budget decision is made (the run ends without waiting): out of the box, nested again
        # under its conversation.
        _run(ui, paused, budget, "no_change_needed")
        for p in (page, other):
            side = _waiting(p, [planning, "run-1"])
            assert side["home"][ask]["project"] == "Parsers" and side["home"][paused]["project"] == "Parsers"
            assert side["home"][paused]["nested"], side
        # The nested run's "..." opens its conversation's menu.
        assert _menu(page, HOME.format(paused), "desktop")["target"] == budget
        page.js("closeConvMenu(false); return 1")
        _shot(page, "2-after-answer", "desktop")

        # The approval: published through the stand-in GitHub, it leaves the box; it stays in its project.
        assert publish_cmd("run-1", ui["world"]["tip"], ui) == 0
        for p in (page, other):
            side = _waiting(p, [planning])
            assert side["home"]["run-1"]["project"] == "Text tools"
        assert sorted(conv.read_all(root)["conversations"]) == sorted([ask, budget, "run-1"])
        assert not page.errors and not other.errors, (page.errors, other.errors)
    finally:
        page.close()
        other.close()


# At phone size the "..." of a row in Needs your attention opens the menu of its conversation, and a tap
# opens the same conversation.
def test_needs_your_attention_on_a_phone(ui, tmp_path):
    root = ui["state"].tickets_root
    tools = conv.create_project(root, "Text tools")
    ask = _conversation(ui, "Add a word counter to the text tools.")
    conv.set_project(root, ask, tools["id"])
    page = _open(ui, tmp_path, "phone")
    try:
        _waiting(page, [ask, "run-1"])
        _shot(page, "3-needs-attention", "phone")
        m = _menu(page, WAIT.format(ask), "phone")
        assert m["target"] == ask and "Remove from Text tools" in m["items"], m
        _shot(page, "4-menu", "phone")
        page.js("closeConvMenu(false); return 1")
        page.click(WAIT.format(ask))
        page.js(f"await until(() => view.id === '{ask}' && location.hash === '#session/{ask}'); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# The project items of a conversation's menus name its project as the store says it now: "Remove from
# <project>" and "Move to another project" in a project, "Move to project" and no removal in Ungrouped;
# right after a rename of the project and after a move; a long name whole in its tooltip and accessible
# name; the right conversation with several projects open; the conversation
# header's menu says the same. Removing puts the conversation in Ungrouped and deletes nothing.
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
        assert spec_session.path_for(root, a).is_file()
        page.js("await until(() => [...document.querySelectorAll('[data-part=project-toast]')]"
                ".some(t => t.innerText.includes('Research Experiments')), 10000); return 1")
        _side(page, size)
        m = _menu(page, HOME.format(a), size)
        assert "Move to project" in m["items"] and not any(x.startswith("Remove from") for x in m["items"]), m
        page.js("closeConvMenu(false); return 1")

        # The conversation's own header menu says the same; from the keyboard too (desktop).
        page.click(HOME.format(b))
        page.js(f"await until(() => view.id === '{b}' && document.getElementById('conv-details')); return 1")
        page.click("#conv-details")
        items = page.js("const ul = await until(() => document.querySelector('.menu-list'));"
                        " return [...ul.querySelectorAll('[role=menuitem]')].map(b => b.textContent)")
        assert "Move to another project" in items and "Remove from Research Experiments" in items, items
        _shot(page, "6-header-menu", size)
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'})); document.querySelector('.menu-list') &&"
                " document.querySelector('.menu-list').closest('.popover')?.remove(); return 1")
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


# The toasts as drawn: each one's text.
TOASTS = "return [...document.querySelectorAll('#toasts .toast')].map(t => t.innerText)"


# A Task Planner answer drawn in its open conversation has been seen: when the person has moved to
# another page before the sidebar's next read, no "Haskap answered" toast says it again over that
# page. An answer that came while another page was open is toasted. (The turns' processes are stood
# in: the server's turn_running_here.)
def test_an_answer_seen_in_its_conversation_is_not_toasted_later(ui, tmp_path, monkeypatch):
    root = ui["state"].tickets_root
    seen = _conversation(ui, "Seen in its conversation", answered=True)
    away = _conversation(ui, "Answered while away", answered=True)
    busy = {seen, away}
    for sid in busy:
        s = spec_session.load(root, sid)
        spec_session.begin_operation(s, op_id="op-" + sid, request_id="r2-" + sid, kind="reply")
        spec_session.save(s, root)
    monkeypatch.setattr(ui["state"], "turn_running_here", lambda sid: sid in busy)

    # Ends sid's turn as the Task Planner does: its question saved, the turn completed.
    def answer(sid):
        s = spec_session.load(root, sid)
        spec_session.append(s, "spec", "Which test should cover it?")
        spec_session.end_operation(s, "completed")
        spec_session.save(s, root)
        busy.discard(sid)

    page = _open(ui, tmp_path, "desktop")
    try:
        # Both working as the sidebar last read them; then its reads wait, as between two polls.
        page.js(f"open('session', {seen!r}); await until(() => known && [{seen!r}, {away!r}]"
                ".every(id => (known.get('session:' + id) || {}).running), 20000);"
                " window.sideRead = loadSidebar; loadSidebar = async () => {}; return 1")
        answer(seen)
        page.js(f"await until(() => view.id === {seen!r} && (sessionData.get({seen!r}) || {{}}).in_flight === false"
                " && document.getElementById('thread').innerText.includes('Which test should cover it?'), 20000);"
                " location.hash = '#workflows'; await until(() => view.kind !== 'session'); return 1")
        answer(away)
        got = page.js("loadSidebar = window.sideRead; await loadSidebar(true);"
                      " await until(() => document.querySelector('#toasts .toast'), 10000); " + TOASTS)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert len(got) == 1 and "Haskap answered" in got[0] and "Answered while away" in got[0], got


# A toast covers neither the composer nor the end of a run: it sits above the composer, and the run
# gets room at its end, so every control of the run's page can be scrolled clear of it and tapped.
# On a tablet and a phone the toast spans the page and the end of the run's Approve tab would be
# under it here; on a desktop it is beside the run's column.
@pytest.mark.parametrize("size", ["desktop", "tablet", "phone"])
def test_a_toast_leaves_the_composer_and_the_runs_last_rows_clear(ui, tmp_path, size):
    w, h = {"desktop": (1440, 600), "tablet": (768, 600), "phone": (390, 640)}[size]
    page = Page(tmp_path / f"chrome-{size}", w, h)
    try:
        signin.open_signed_in(page, ui, "/")
        page.js("await until(() => document.getElementById('input') && !document.getElementById('composer').hidden, 20000);"
                " toast({kind: 'run', id: 'run-0', label: 'Another task', status: 'awaiting_approval', dot: 'warn'});"
                " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        start = page.js("const t = document.querySelector('#toasts .toast').getBoundingClientRect();"
                        " return [t.bottom, document.getElementById('composer').getBoundingClientRect().top]")
        if SHOTS.parts:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("await new Promise(r => setTimeout(r, 250)); return 1")   # past its rise
            page.shot(SHOTS / f"toast-over-composer-{size}.png")
        page.js("location.hash = '#run/run-1'; await until(() => document.querySelector('[data-part=run-summary]')"
                " && document.querySelector('[role=tabpanel] button'), 30000); return 1")
        phone_layout.settle(page)
        # Without the room the end of the run would be under the toast (the part of the page above it is shorter).
        under = page.js("const c = document.getElementById('chat'), t = document.querySelector('#toasts .toast');"
                        " return c.scrollHeight - (parseFloat(c.style.paddingBottom) || 0)"
                        " > t.getBoundingClientRect().top - c.getBoundingClientRect().top")
        got = phone_layout.problems(page)
        if SHOTS.parts:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("const c = document.getElementById('chat'); c.scrollTop = c.scrollHeight; return 1")
            page.shot(SHOTS / f"toast-over-run-{size}.png")
        toasts = page.js(TOASTS)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert start[0] <= start[1], ("the toast covers the composer", start)
    assert under or size == "desktop", "the end of the run is clear of the toast anyway: nothing to check"
    assert len(toasts) == 1 and not phone_layout.failures(got), (toasts, phone_layout.failures(got))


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
