# tests/ui/test_message_edit_page.py
# Purpose: Checks Edit on the person's latest message through the real page and the real sandboxed
#   Task Planner turn, at desktop and phone size.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server on the stand-ins (tests/support/standin.py: the scripted Task Planner runs in
# the real sandboxed `harness spec-turn` child; it holds while the spec-hold file exists). What is
# checked is what the page shows and what the server recorded: the session's turns, revisions and
# edits, the turns' operation ids, the Task Planner's own runs for the conversation (one per turn
# it took), what each was sent, and the conversation's request ledger.
# Desktop (1440x900): a quiet pencil on hover or keyboard focus. Phone (390x844): a "⋯" message
# menu with Edit message. In the editor: the bubble's width, Enter for a new line, Escape cancels,
# Ctrl+Enter saves; the stopped turn's error card goes once the edited turn starts.
# HASKAP_TEST_SHOTS names a directory for screenshots (message-edit/).

from __future__ import annotations

import json
import threading
import time

import pytest

from harness.decide import spec_session
from harness.runtime import confine
from harness.subscription import planning_requests
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_ui_conversation import TYPE, _signed_in

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("message-edit")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
NEW = "Pagination drops the last partial page."

# The person's messages and the edit controls as the page shows them.
SEEN = """
    const ms = [...document.querySelectorAll('#thread [data-part=message][data-who=person]')];
    const last = ms[ms.length - 1], pen = document.getElementById('edit-message'), more = document.getElementById('message-actions');
    const vis = e => !!e && getComputedStyle(e).display !== 'none' && e.offsetParent !== null;
    return {texts: ms.map(m => (m.querySelector('.txt') || {}).textContent || null),
            editing: !!document.getElementById('edit-message-text'),
            pencil: vis(pen) ? +getComputedStyle(pen).opacity : null, pencilName: pen && pen.getAttribute('aria-label'),
            more: vis(more), moreName: more && more.getAttribute('aria-label'),
            failed: !!document.getElementById('failed-turn'), working: !!document.querySelector('.working-turn'),
            edited: !!(last && last.querySelector('[data-part=edited]')),
            sent: (document.querySelector('[data-part=edit-sent]') || {}).textContent || '',
            focus: document.activeElement && (document.activeElement.id || document.activeElement.tagName)};"""


# Sends a real key press with modifiers (2 = Ctrl) to whatever has focus.
def _key(page, key: str, modifiers: int = 0) -> None:
    vk = {"Enter": 13, "Escape": 27}[key]
    extra = {"text": "\r"} if key == "Enter" and not modifiers else {}
    page.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=key, modifiers=modifiers,
              windowsVirtualKeyCode=vk, **extra)
    page.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=key, modifiers=modifiers,
              windowsVirtualKeyCode=vk)


# Moves the pointer onto the latest message of the person's (on) or to the page's corner.
def _hover(page, on: bool) -> None:
    x, y = page.js("const ms = document.querySelectorAll('#thread [data-part=message][data-who=person] .txt');"
                   " const r = ms[ms.length - 1].getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]") \
        if on else (2, 2)
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)


# Waits until the conversation's turn has ended and been recorded by the server.
def _settled(journey, sid, timeout: float = 120.0) -> None:
    state, deadline = journey["state"], time.monotonic() + timeout
    while state.turn_running_here(sid):
        assert time.monotonic() < deadline, "the turn did not end"
        time.sleep(0.1)


# Saves a screenshot of the viewport when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        time.sleep(0.3)
        page.shot(SHOTS / name)


# Counts the server's edit requests, optionally holding each at `gate` before it is handled.
# Returns: (calls, gate).
def _counted_edits(journey, monkeypatch, hold: bool = False):
    state = journey["state"]
    real, calls, gate = state.edit_message, [], threading.Event()
    if not hold:
        gate.set()

    # Records the request, waits at the gate (60 s at most), then edits.
    def counted(sid, body, request_id):
        calls.append({"sid": sid, "request_id": request_id, "text": body.get("text")})
        gate.wait(60)
        return real(sid, body, request_id)

    monkeypatch.setattr(state, "edit_message", counted)
    return calls, gate


# The Task Planner's own runs for conversation sid (one per turn it took), oldest first by the
# time each recorded its start.
def _planner_runs(journey, sid):
    from harness.ui import conversation_list, reader

    state = journey["state"]
    found = []
    for _s, d in reader.run_dirs(state.roots):
        if conversation_list.run_facts(d).get("spec_turn_of") == sid:
            with open(d / "audit.jsonl", encoding="utf-8") as fh:
                found.append((json.loads(fh.readline())["ts"], d))
    return [d for _t, d in sorted(found)]


# Everything the Task Planner was sent in one of its runs (its recorded model requests).
def _sent(run_dir) -> str:
    out = []
    for name in ("spans.jsonl", "proxy.jsonl"):
        p = run_dir / name
        if p.exists():
            out.append(p.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(out)


# The conversation's request ledger lines.
def _ledger(journey, sid) -> list[str]:
    p = planning_requests.folder(journey["state"].tickets_root, sid) / "request_ledger.jsonl"
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


# Starts a conversation "hey" from the page and stops its turn with the composer's Stop while the
# Task Planner holds after reading a file. Returns the session id.
def _stopped_hey(page, journey) -> str:
    journey["spec_hold"].write_text("hold")
    page.js(TYPE.format(text="'hey'") + " document.getElementById('send').click(); return 1")
    page.js("await until(() => location.hash.startsWith('#session/'), 20000);"
            " await until(() => document.getElementById('send').dataset.mode === 'stop', 30000);"
            " await until(() => (document.querySelector('.working-turn') || {}).textContent?.includes('Read src/paginate.py'), 60000);"
            " return 1")
    sid = page.js("return location.hash.split('/')[1]")
    page.click("#send")
    page.js("await until(() => document.getElementById('failed-turn'), 60000);"
            " await until(() => document.getElementById('send').dataset.mode === 'send', 30000); return 1")
    return sid


# The interrupted "hey" edited in place and resent: the pencil (desktop) or the message menu
# (phone) opens an editor at the bubble's width with "hey" in it; Escape cancels with the message
# unchanged and focus back on the control; Enter makes a new line and sends nothing; Ctrl+Enter
# saves. The message is replaced (no second one), the error card goes as the edited turn starts,
# "Sent. Haskap is answering." shows, and the Task Planner takes exactly one new turn, for the
# edit's operation, sent the new text and not "hey". The ledger keeps every earlier line.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_stopped_hey_is_edited_in_place_and_resent_once(journey, tmp_path, monkeypatch, size):
    from tests.support.browser import Page

    calls, _gate = _counted_edits(journey, monkeypatch)
    state = journey["state"]
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        _signed_in(page, journey)
        sid = _stopped_hey(page, journey)
        journey["spec_hold"].unlink()
        stopped = state.session_view(spec_session.load(state.tickets_root, sid))
        ledger_before = _ledger(journey, sid)
        runs_before = _planner_runs(journey, sid)
        page.js("await until(() => document.getElementById('message-actions'), 20000); return 1")
        idle = page.js(SEEN)
        if size == "desktop":
            _hover(page, True)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            hovered = page.js(SEEN)
            _shot(page, "edit-1-hover-pencil-desktop.png")
            _hover(page, False)
            page.js("document.getElementById('edit-message').focus();"
                    " await new Promise(r => setTimeout(r, 300)); return 1")
            focused = page.js(SEEN)
            page.js("document.getElementById('edit-message').click(); return 1")
        else:
            page.click("#message-actions")
            page.js("await until(() => document.getElementById('menu-edit-message'), 5000); return 1")
            menu = page.js("return [...document.querySelectorAll('[role=menu] [role=menuitem]')].map(b => b.textContent)"
                           " .concat([document.querySelector('.popover .pop-head b').textContent])")
            _shot(page, "edit-1-message-menu-phone.png")
            page.click("#menu-edit-message")
        box = page.js("const before = [...document.querySelectorAll('#thread .msg.me .body')].pop().getBoundingClientRect();"
                      " await until(() => document.getElementById('edit-message-text'), 5000);"
                      " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));"
                      " const t = document.getElementById('edit-message-text'), r = t.getBoundingClientRect();"
                      " return {value: t.value, width: r.width, body: before.width, height: r.height,"
                      "  focused: document.activeElement === t, save: document.getElementById('edit-save').disabled,"
                      "  name: document.querySelector('label[for=edit-message-text]').textContent}")
        _shot(page, f"edit-2-edit-mode-{size}.png")
        # Escape: the message as it was, focus back on its control.
        _key(page, "Escape")
        cancelled = page.js(SEEN)
        # Again, this time Enter makes a new line and nothing is sent.
        if size == "desktop":
            page.js("document.getElementById('edit-message').click(); return 1")
        else:
            page.click("#message-actions")
            page.click("#menu-edit-message")
        page.js("await until(() => document.activeElement && document.activeElement.id === 'edit-message-text', 5000);"
                " document.execCommand('selectAll'); return 1")
        page.type("Pagination drops")
        _key(page, "Enter")
        page.type("the last partial page.")
        newline = page.js("return document.getElementById('edit-message-text').value")
        page.js("const t = document.getElementById('edit-message-text'); t.value = " + json.dumps(NEW)
                + "; t.dispatchEvent(new Event('input')); return 1")
        assert calls == []
        _key(page, "Enter", modifiers=2)
        page.js("await until(() => !document.getElementById('edit-message-text'), 30000);"
                " await until(() => document.querySelector('[data-part=edit-sent]'), 10000); return 1")
        saved = page.js(SEEN)
        _shot(page, f"edit-3-sent-{size}.png")
        page.js("await until(() => document.querySelector('[data-part=message][data-who=agent]:not([data-state=working]) .txt'), 90000);"
                " await until(() => document.getElementById('send').dataset.mode === 'send', 30000); return 1")
        answered = page.js(SEEN)
        assert not page.errors, page.errors
        _settled(journey, sid)
    finally:
        page.close()
        journey["spec_hold"].unlink(missing_ok=True)
    assert idle["texts"] == ["hey"] and idle["failed"] is True, idle
    if size == "desktop":
        assert idle["pencil"] == 0 and idle["more"] is False and idle["pencilName"] == "Edit message", idle
        assert hovered["pencil"] == 1, hovered
        assert focused["pencil"] == 1 and focused["focus"] == "edit-message", focused
    else:
        assert idle["pencil"] is None and idle["more"] is True and idle["moreName"] == "Message actions", idle
        assert menu == ["Edit message", "Message"], menu
    assert box["value"] == "hey" and box["focused"] is True and box["save"] is True, box
    assert abs(box["width"] - box["body"]) <= 2, box
    assert box["name"] == "Edit your message", box
    assert cancelled["texts"] == ["hey"] and not cancelled["editing"], cancelled
    assert cancelled["focus"] == ("edit-message" if size == "desktop" else "message-actions"), cancelled
    assert newline == "Pagination drops\nthe last partial page.", newline
    assert len(calls) == 1 and calls[0]["text"] == NEW, calls
    assert saved["texts"] == [NEW] and saved["failed"] is False and saved["working"] is True, saved
    assert saved["sent"] == "Sent. Haskap is answering." and saved["edited"] is True, saved
    assert answered["texts"] == [NEW] and answered["failed"] is False, answered
    # The server's record: one message, revision 2, the stopped turn kept with the edit.
    s = spec_session.load(state.tickets_root, sid)
    assert [t.text for t in s.turns if t.who == "human"] == [NEW]
    assert s.turns[0].rev == 2 and s.edits[0]["previous"]["text"] == "hey"
    assert s.edits[0]["operation"]["id"] == stopped["turn"]["id"]
    assert s.edits[0]["operation"]["failure"] == "stopped"
    assert s.operation["kind"] == "edit" and s.operation["state"] == "completed"
    assert s.operation["id"] == s.edits[0]["operation"]["superseded_by"]
    # One new Task Planner turn, sent the new text, not "hey".
    runs = _planner_runs(journey, sid)
    assert len(runs) == len(runs_before) + 1 == 2, runs
    with open(runs[-1] / "audit.jsonl", encoding="utf-8") as fh:
        assert json.loads(fh.readline())["objective"] == NEW
    sent = _sent(runs[-1])
    assert "Pagination drops the last partial page" in sent
    assert "HUMAN (opening request): hey" not in sent
    # Its requests are counted in the same ledger, and nothing earlier was removed.
    after = _ledger(journey, sid)
    assert after[:len(ledger_before)] == ledger_before and len(after) > len(ledger_before)
    assert planning_requests.usage(state.tickets_root, sid)["used"] > 0


# The latest message already answered with a ready task (no run started from it): after the edit
# the old answer and the task are gone from the page at once and the edited message's turn shows
# its progress; the earlier question stays. The server withdrew the task (a run can no longer
# start from it) and the one new turn was sent the new text, not the old one or its answer.
def test_an_answered_message_with_a_ready_task_is_edited_and_its_answer_goes(journey, tmp_path):
    from tests.support.browser import Page

    state = journey["state"]
    page = Page(tmp_path / "chrome", *SIZES["desktop"])
    try:
        _signed_in(page, journey)
        page.js(TYPE.format(text=json.dumps(NEW)) + " document.getElementById('send').click();"
                " await until(() => location.hash.startsWith('#session/'), 20000);"
                " await until(() => document.querySelector('[data-part=message][data-who=agent]:not([data-state=working]) .txt'), 90000);"
                " await until(() => document.getElementById('send').dataset.mode === 'send', 30000); return 1")
        sid = page.js("return location.hash.split('/')[1]")
        _settled(journey, sid)
        page.js(TYPE.format(text="'No pages; raise ValueError.'") + " document.getElementById('send').click();"
                " await until(() => [...document.querySelectorAll('[data-part=message][data-who=agent] .txt')]"
                "   .some(x => x.textContent.includes('Ticket ready.')), 90000); return 1")
        _settled(journey, sid)
        ready = spec_session.load(state.tickets_root, sid)
        assert ready.status == "ready" and ready.ticket_path, ready.status
        task = ready.ticket_path
        runs_before = _planner_runs(journey, sid)
        page.js("await until(() => document.getElementById('edit-message'), 20000);"
                " document.getElementById('edit-message').click();"
                " await until(() => document.getElementById('edit-message-text'), 5000); return 1")
        journey["spec_hold"].write_text("hold")
        page.js("const t = document.getElementById('edit-message-text'); t.value = 'Empty lists: one page.';"
                " t.dispatchEvent(new Event('input')); document.getElementById('edit-save').click();"
                " await until(() => !document.getElementById('edit-message-text'), 30000);"
                " await until(() => document.querySelector('.working-turn'), 30000); return 1")
        during = page.js("return {agent: [...document.querySelectorAll('[data-part=message][data-who=agent]:not([data-state=working]) .txt')].map(x => x.textContent),"
                         " mine: [...document.querySelectorAll('[data-part=message][data-who=person] .txt')].map(x => x.textContent),"
                         " working: !!document.querySelector('.working-turn'), thread: document.getElementById('thread').innerText}")
        _shot(page, "edit-5-answered-task-superseded-desktop.png")
        journey["spec_hold"].unlink()
        page.js("await until(() => document.getElementById('send').dataset.mode === 'send', 90000); return 1")
        _settled(journey, sid)
        assert not page.errors, page.errors
    finally:
        page.close()
        journey["spec_hold"].unlink(missing_ok=True)
    assert during["mine"] == [NEW, "Empty lists: one page."] and during["working"] is True, during
    assert not any("Ticket ready." in a for a in during["agent"]), during
    assert len(during["agent"]) == 1 and "Two cases it leaves open" in during["agent"][0], during
    s = spec_session.load(state.tickets_root, sid)
    [edit] = s.edits
    assert edit["previous"]["text"] == "No pages; raise ValueError."
    assert [t["text"] for t in edit["superseded"]] == ["Ticket ready."]
    assert edit["withdrawn_task"]["path"] == task and s.ticket_versions[-1]["withdrawn"] == "message_edited"
    assert state.start_run(ticket_path=task)["kind"] == "task_superseded"
    runs = _planner_runs(journey, sid)
    assert len(runs) == len(runs_before) + 1, runs
    sent = _sent(runs[-1])
    assert "Empty lists: one page." in sent and "No pages; raise ValueError" not in sent
    assert "Ticket ready." not in sent


# Edit while the Task Planner is still answering, with its answer arriving after the edit (its
# process is not ended here, to make the answer late): the late answer never lands (the
# supervisor refuses to promote a superseded turn's transcript, and says so in that run's
# record), the edit's turn starts after it and answers the new text, once. Both turns' requests
# stay counted.
def test_a_late_answer_of_a_superseded_turn_never_lands(journey, monkeypatch):
    from harness.ui import server
    from tests.support.standin import FULL, TOKEN

    state = journey["state"]
    state.github_connect(TOKEN)
    assert state.github_select(FULL).get("ok"), "the stand-in repository could not be chosen"
    monkeypatch.setattr(server, "_end_process_tree", lambda proc, grace: None)
    journey["spec_hold"].write_text("hold")
    try:
        code, s = state.open_conversation("hey", "", "req-late-page-01")
        assert code == 202, s
        sid = s["session_id"]
        deadline = time.monotonic() + 90
        while not (state.session_view(spec_session.load(state.tickets_root, sid)).get("progress") or {}).get("steps"):
            assert time.monotonic() < deadline, "the first turn did not start reading"
            time.sleep(0.2)
        running = state.session_view(spec_session.load(state.tickets_root, sid))
        old_op = running["turn"]["id"]
        code, out = state.edit_message(sid, {"message_id": running["edit"]["message_id"],
                                             "revision": 1, "turn": old_op, "text": NEW,
                                             "attachments": []}, "req-late-page-02")
        assert code == 202, out
        new_op = out["turn"]["id"]
        time.sleep(1.0)
        assert len(_planner_runs(journey, sid)) == 1, "the edit's turn started beside the old one"
        journey["spec_hold"].unlink()
        deadline = time.monotonic() + 180
        while state.turn_running_here(sid):
            assert time.monotonic() < deadline, "the edit's turn did not end"
            time.sleep(0.2)
    finally:
        journey["spec_hold"].unlink(missing_ok=True)
    from harness.runtime import record_scope

    s = spec_session.load(state.tickets_root, sid)
    runs = _planner_runs(journey, sid)
    assert len(runs) == 2, runs
    assert [t.text for t in s.turns if t.who == "human"] == [NEW]
    assert sum(t.who == "spec" for t in s.turns) == 1, [t.to_json() for t in s.turns]
    assert s.operation["id"] == new_op and s.operation["state"] == "completed"
    assert s.edits[0]["operation"]["id"] == old_op
    assert s.edits[0]["operation"]["failure"] == "superseded"
    refused = record_scope.refusals(runs[0])
    assert any("superseded" in r["why"] for r in refused), refused
    assert "HUMAN (opening request): hey" not in _sent(runs[1])
    assert planning_requests.usage(state.tickets_root, sid)["used"] >= 2


# Two tabs: this page's editor is open while another tab saves an edit first. Saving here is
# refused in words, with the current message offered; nothing of this tab's text is saved and no
# second turn starts. A reload during a save shows the saved edit and its one turn.
def test_a_stale_tab_gets_a_conflict_and_a_reload_during_save_shows_the_one_edit(
        journey, tmp_path, monkeypatch):
    from tests.support.browser import Page

    state = journey["state"]
    page = Page(tmp_path / "chrome", *SIZES["desktop"])
    try:
        _signed_in(page, journey)
        sid = _stopped_hey(page, journey)
        journey["spec_hold"].unlink()
        view = state.session_view(spec_session.load(state.tickets_root, sid))
        page.js("await until(() => document.getElementById('edit-message'), 20000);"
                " document.getElementById('edit-message').click();"
                " await until(() => document.getElementById('edit-message-text'), 5000);"
                " const t = document.getElementById('edit-message-text'); t.value = 'from this tab';"
                " t.dispatchEvent(new Event('input')); return 1")
        # The other tab saves first.
        code, _ = state.edit_message(sid, {"message_id": view["edit"]["message_id"], "revision": 1,
                                           "turn": view["turn"]["id"], "text": "from the other tab",
                                           "attachments": []}, "req-other-tab-01")
        assert code == 202
        page.js("document.getElementById('edit-save').click();"
                " await until(() => document.querySelector('[data-part=edit-note] [data-kind=conflict]'), 15000); return 1")
        conflict = page.js("return {said: document.querySelector('[data-part=edit-note]').innerText,"
                           " current: document.querySelector('[data-part=edit-current]').textContent,"
                           " text: document.getElementById('edit-message-text').value}")
        _shot(page, "edit-4-conflict-desktop.png")
        page.js("document.getElementById('edit-use-current').click(); return 1")
        adopted = page.js("return {text: document.getElementById('edit-message-text').value,"
                          " save: document.getElementById('edit-save').disabled}")
        # Now this tab edits the current version, and reloads while the save is held at the server.
        calls, gate = _counted_edits(journey, monkeypatch, hold=True)
        page.js("await until(() => document.getElementById('send').dataset.mode === 'send', 90000);"
                " const t = document.getElementById('edit-message-text'); t.value = " + json.dumps(NEW)
                + "; t.dispatchEvent(new Event('input')); document.getElementById('edit-save').click(); return 1")
        deadline = time.monotonic() + 15
        while not calls:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        page.js("window.__before_reload = 1; return 1")
        page.call("Page.reload")
        gate.set()
        deadline = time.monotonic() + 30
        while True:
            try:
                if page.js("return !window.__before_reload && document.readyState === 'complete'"):
                    break
            except AssertionError:
                pass
            assert time.monotonic() < deadline, "the page did not load again"
            time.sleep(0.1)
        page.js("await until(() => document.querySelector('[data-part=message][data-who=agent]:not([data-state=working]) .txt'), 90000);"
                f" await until(() => [...document.querySelectorAll('[data-part=message][data-who=person] .txt')].map(x => x.textContent).join() === {json.dumps(NEW)}, 90000);"
                " await until(() => document.getElementById('send').dataset.mode === 'send', 90000); return 1")
        reloaded = page.js(SEEN)
        assert not page.errors, page.errors
        _settled(journey, sid)
    finally:
        page.close()
        journey["spec_hold"].unlink(missing_ok=True)
    assert "changed after you opened it" in conflict["said"] and "Your text is kept" in conflict["said"], conflict
    assert conflict["current"] == "from the other tab" and conflict["text"] == "from this tab", conflict
    assert adopted == {"text": "from the other tab", "save": True}, adopted
    assert reloaded["texts"] == [NEW] and reloaded["edited"] is True, reloaded
    s = spec_session.load(state.tickets_root, sid)
    assert [e["previous"]["text"] for e in s.edits] == ["hey", "from the other tab"]
    assert [t.text for t in s.turns if t.who == "human"] == [NEW] and s.turns[0].rev == 3
    assert len(calls) == 1
    # The stopped turn, the other tab's turn and this one: three Task Planner turns in all.
    assert len(_planner_runs(journey, sid)) == 3
