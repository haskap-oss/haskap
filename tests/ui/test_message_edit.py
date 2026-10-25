# tests/ui/test_message_edit.py
# Purpose: Checks Edit on the person's latest message: the saved revisions, the one new Task Planner
#   turn, and every refusal and race, as the server records them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Through `UIState`, the object the HTTP handlers call (POST /api/session/<id>/edit is
# UIState.edit_message), on a scratch tickets folder, with the sandboxed spec-turn child replaced
# by a scripted Task Planner (Planner below) that records each call: the turn it was started for and
# the transcript the real planner would be sent (harness.agents.spec.transcript). What is checked
# is the backend state: the session's turns, message ids and revisions, its edits record, the
# operation ids, the planner's call count and what it was given. The late-answer guards of the real
# child (spec-turn --operation, the supervisor's promotion) are checked here directly; the browser
# and the real sandboxed child are tests/ui/test_message_edit_page.py.

from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.config import load_config
from harness.decide import attachments, spec_session
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# The scripted Task Planner: answers each turn with `reply` (or fails with `fail`, or with the next
# of `outcomes` while there are any), after waiting at `gate` (up to 20 s) while it is cleared.
# State: calls holds {"sid", "op" (the session's turn when the call began), "turn_op" (the turn
#   the server named for the child, run_spec_turn's --operation), "transcript"} per call.
class Planner:
    # Starts with the gate open, no calls, no failure and the default reply.
    def __init__(self, state, reply="Which file?"):
        self.state, self.reply, self.fail = state, reply, ""
        self.outcomes: list[str] = []
        self.calls: list[dict] = []
        self.gate = threading.Event()
        self.gate.set()

    # Records the call, waits at the gate, then fails or appends the reply to the saved session.
    def __call__(self, sid, **_recorded):
        s = spec_session.load(self.state.tickets_root, sid)
        self.calls.append({"sid": sid, "op": (s.operation or {}).get("id"),
                           "turn_op": getattr(self.state._spawn_local, "turn_op", ""),
                           "transcript": spec_mod.transcript(s)})
        self.gate.wait(20)
        failure = self.outcomes.pop(0) if self.outcomes else self.fail
        if failure:
            return 1, failure
        s = spec_session.load(self.state.tickets_root, sid)
        s.run_ids.append(f"run-{len(self.calls):04d}")
        spec_session.append(s, "spec", self.reply if isinstance(self.reply, str) else self.reply(s))
        spec_session.save(s, self.state.tickets_root)
        return 0, ""


# Autouse: every conversation here needs a saved Task Planner model (planner_ready).
@pytest.fixture(autouse=True)
def _planner(planner_ready):
    pass


# A UIState on the trial mode with scratch runs and tickets folders, a chosen target and the
# scripted Task Planner.
def _state(tmp_path):
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": tmp_path / "runs"})
    st = server.UIState(config, CONFIG, tmp_path / "tickets")
    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
    st.target_override = tmp_path / "repo"
    st.run_spec_turn = Planner(st)
    return st


@pytest.fixture
def state(tmp_path):
    return _state(tmp_path)


# Waits until the conversation's turn stops running here; returns its view.
def settle(state, sid, timeout=30.0):
    deadline = time.monotonic() + timeout
    while state.turn_running_here(sid):
        assert time.monotonic() < deadline, "the turn did not settle"
        time.sleep(0.01)
    return state.session_view(spec_session.load(state.tickets_root, sid))


# Returns the conversation's view as the page reads it.
def view_of(state, sid):
    return state.session_view(spec_session.load(state.tickets_root, sid))


# The edit body the page sends for the view's editable message.
def body(view, text, **over):
    return {"message_id": view["edit"]["message_id"], "revision": view["edit"]["revision"],
            "turn": (view["turn"] or {}).get("id", ""), "text": text, "attachments": [], **over}


# Opens a conversation with `text` whose first turn is stopped by its owner before it answers (the
# product's own ending for Stop: the turn's process ends and _take_turn records it as stopped).
def stopped_conversation(state, text):
    planner = state.run_spec_turn
    planner.gate.clear()
    _, s = state.open_conversation(text, "", "req-open-0001")
    sid = s["session_id"]
    with state._lock:
        state._turn_stops.add(sid)
    planner.fail = "terminated"
    planner.gate.set()
    view = settle(state, sid)
    planner.fail = ""
    assert (view["turn"]["state"], view["turn"]["failure"]) == ("interrupted", "stopped"), view["turn"]
    return sid, view


# ------------------------------------------------------------------ editing and resending

# The interrupted "hey": edited and resent in the same conversation, it is one message (the same
# message id, revision 2), answered by exactly one new planner call made for the edit's own turn;
# the stopped turn is kept in the edit's record, the failure is no longer current (the page's
# error card goes), and the opening request is the new text.
def test_a_stopped_message_is_edited_and_answered_by_one_new_turn(state):
    sid, before = stopped_conversation(state, "hey")
    assert before["editable"] is True and before["edit_blocked"] == ""
    mid = before["turns"][0]["message_id"]
    assert before["edit"] == {"message_id": mid, "revision": 1}
    stopped_op = before["turn"]["id"]
    code, out = state.edit_message(sid, body(before, "Pagination drops the last partial page."),
                                   "req-edit-0001")
    assert code == 202, out
    assert out["edited"] == {"message_id": mid, "revision": 2}
    assert out["in_flight"] is True and out["turn"]["kind"] == "edit"
    view = settle(state, sid)
    planner = state.run_spec_turn
    assert len(planner.calls) == 2, planner.calls
    new_op = view["turn"]["id"]
    assert new_op != stopped_op and planner.calls[1]["op"] == planner.calls[1]["turn_op"] == new_op
    assert view["turn"]["state"] == "completed" and view["turn"]["kind"] == "edit"
    people = [t for t in view["turns"] if t["who"] == "human"]
    assert [(t["text"], t["message_id"], t["revision"]) for t in people] == \
        [("Pagination drops the last partial page.", mid, 2)]
    assert [t["who"] for t in view["turns"]] == ["human", "spec"]
    s = spec_session.load(state.tickets_root, sid)
    assert s.objective == "Pagination drops the last partial page."
    [edit] = s.edits
    assert edit["previous"]["text"] == "hey" and edit["revision"] == 2 and edit["message_id"] == mid
    assert edit["objective"] == "hey" and edit["request_id"] == "req-edit-0001"
    assert edit["operation"]["id"] == stopped_op and edit["operation"]["failure"] == "stopped"
    assert edit["operation"]["superseded_by"] == new_op
    transcript = planner.calls[1]["transcript"]
    assert "Pagination drops the last partial page." in transcript
    assert "hey" not in transcript.split("HUMAN (opening request):", 1)[1]


# Earlier messages are kept and given to the planner with the new text; the replaced text and the
# answer it got are not (they stay in the edit's record, out of the transcript).
def test_the_new_turn_gets_the_earlier_context_and_not_the_replaced_text(state):
    planner = state.run_spec_turn
    planner.reply = lambda s: f"REPLY-{sum(t.who == 'human' for t in s.turns)}"
    _, s = state.open_conversation("OPENING-alpha request", "", "req-ctx-0001")
    sid = s["session_id"]
    settle(state, sid)
    state.answer(sid, "OLDTEXT-beta", "req-ctx-0002")
    before = settle(state, sid)
    assert [t["text"] for t in before["turns"]] == ["OPENING-alpha request", "REPLY-1",
                                                    "OLDTEXT-beta", "REPLY-2"]
    assert before["edit"]["message_id"] == "req-ctx-0002"
    code, _out = state.edit_message(sid, body(before, "NEWTEXT-gamma"), "req-ctx-0003")
    view = settle(state, sid)
    assert code == 202 and len(planner.calls) == 3
    sent = planner.calls[2]["transcript"]
    assert "OPENING-alpha request" in sent and "REPLY-1" in sent and "NEWTEXT-gamma" in sent
    assert "OLDTEXT-beta" not in sent and "REPLY-2" not in sent
    assert [t["text"] for t in view["turns"]] == ["OPENING-alpha request", "REPLY-1",
                                                  "NEWTEXT-gamma", "REPLY-2"]
    s = spec_session.load(state.tickets_root, sid)
    assert s.objective == "OPENING-alpha request"
    assert [t["text"] for t in s.edits[0]["superseded"]] == ["REPLY-2"]
    assert s.edits[0]["objective"] == ""


# The latest message already answered by the planner, with a question (the conversation stays
# open) or with a ready task no run started from: the edit supersedes that answer (out of the
# transcript, kept in the edit's record), withdraws the task (a run can no longer start from it),
# and starts exactly one new turn with the earlier context; neither the replaced text nor the
# superseded answer reaches the planner again.
@pytest.mark.parametrize("answered", ["question", "task"])
def test_an_answered_message_is_edited_and_its_answer_superseded(state, answered):
    planner = state.run_spec_turn
    planner.reply = lambda s: ("FIRST-REPLY" if sum(t.who == "human" for t in s.turns) == 1
                               else "OLD-ANSWER to the old text")
    _, s = state.open_conversation("OPENING-alpha request", "", "req-ans-00001")
    sid = s["session_id"]
    settle(state, sid)
    state.answer(sid, "OLDTEXT-beta", "req-ans-00002")
    settle(state, sid)
    task = None
    if answered == "task":
        task = state.tickets_root / "0001-T-1.md"
        task.write_text("# T-1: Fix the paginator\n\n## Problem\n\nx\n")
        s = spec_session.load(state.tickets_root, sid)
        s.status, s.ticket_path = "ready", str(task)
        spec_session.save(s, state.tickets_root)
    before = view_of(state, sid)
    assert before["editable"] is True and before["turns"][-1]["text"] == "OLD-ANSWER to the old text"
    assert before["status"] == ("ready" if task else "awaiting_human")
    planner.reply = "NEW-ANSWER"
    code, out = state.edit_message(sid, body(before, "NEWTEXT-gamma"), "req-ans-00003")
    assert code == 202, out
    # At once: the old answer is gone from what the page draws, and the new turn is working.
    assert "OLD-ANSWER to the old text" not in [t["text"] for t in out["turns"]]
    assert out["in_flight"] is True and out["turn"]["kind"] == "edit"
    assert out["status"] == "awaiting_human" and out["ticket_path"] == ""
    view = settle(state, sid)
    assert len(planner.calls) == 3, planner.calls
    sent = planner.calls[2]["transcript"]
    assert "OPENING-alpha request" in sent and "FIRST-REPLY" in sent and "NEWTEXT-gamma" in sent
    assert "OLDTEXT-beta" not in sent and "OLD-ANSWER" not in sent
    assert [t["text"] for t in view["turns"]] == ["OPENING-alpha request", "FIRST-REPLY",
                                                  "NEWTEXT-gamma", "NEW-ANSWER"]
    s = spec_session.load(state.tickets_root, sid)
    [edit] = s.edits
    assert edit["previous"]["text"] == "OLDTEXT-beta"
    assert [t["text"] for t in edit["superseded"]] == ["OLD-ANSWER to the old text"]
    assert edit["operation"]["state"] == "completed" and edit["operation"]["superseded_by"] == s.operation["id"]
    if task is None:
        assert edit["withdrawn_task"] is None and s.ticket_versions == []
    else:
        assert edit["withdrawn_task"]["path"] == str(task)
        assert s.ticket_versions[-1]["withdrawn"] == "message_edited" and s.ticket_path == ""
        refused = state.start_run(ticket_path=str(task))
        assert refused["kind"] == "task_superseded" and "withdrawn" in refused["error"], refused


# Only the latest message may be edited: an earlier one is refused with the reason, and nothing
# is saved or sent.
def test_an_earlier_message_is_not_editable(state):
    _, s = state.open_conversation("first message", "", "req-early-001")
    sid = s["session_id"]
    settle(state, sid)
    state.answer(sid, "second message", "req-early-002")
    view = settle(state, sid)
    first = view["turns"][0]
    assert "revision" in first and view["edit"]["message_id"] != first["message_id"]
    before = spec_session.path_for(state.tickets_root, sid).read_bytes()
    code, out = state.edit_message(sid, body(view, "changed", message_id=first["message_id"],
                                             revision=1), "req-early-003")
    assert code == 409 and out["kind"] == "not_editable" and out["why"] == "not_latest", out
    assert out["error"] == "Only your latest message can be edited."
    assert spec_session.path_for(state.tickets_root, sid).read_bytes() == before
    assert len(state.run_spec_turn.calls) == 2


# The same text with the same files is not an edit (Retry sends a message again unchanged), and
# an empty one is refused; neither saves anything.
def test_an_unchanged_or_empty_edit_is_refused(state):
    sid, view = stopped_conversation(state, "same words")
    assert state.edit_message(sid, body(view, "same words"), "req-same-0001")[1]["kind"] == "unchanged"
    assert state.edit_message(sid, body(view, "   "), "req-same-0002")[0] == 400
    assert spec_session.load(state.tickets_root, sid).edits == []
    assert len(state.run_spec_turn.calls) == 1


# ------------------------------------------------------------------ in flight, late answers

# Edit while the planner is still answering: the running turn is ended for the edit, its result
# never lands (its thread finds another turn current), and the edit's turn starts only after it
# ended: one new call, for the new turn, with the new text.
def test_an_edit_while_a_turn_runs_supersedes_it_and_its_late_result_is_ignored(state):
    planner = state.run_spec_turn
    planner.gate.clear()
    _, s = state.open_conversation("OLD request text", "", "req-fly-00001")
    sid = s["session_id"]
    deadline = time.monotonic() + 10
    while not planner.calls:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    running = view_of(state, sid)
    assert running["in_flight"] is True and running["editable"] is True
    old_op = running["turn"]["id"]
    code, out = state.edit_message(sid, body(running, "NEW request text"), "req-fly-00002")
    assert code == 202 and out["in_flight"] is True and out["turn"]["id"] != old_op, out
    new_op = out["turn"]["id"]
    time.sleep(0.5)
    # The edit's turn waits for the superseded one: no second call while it runs.
    assert len(planner.calls) == 1
    # The old turn's process ends late, with a failure of its own: it is not recorded.
    planner.outcomes = ["terminated"]
    planner.gate.set()
    view = settle(state, sid)
    assert len(planner.calls) == 2, planner.calls
    assert planner.calls[1]["op"] == planner.calls[1]["turn_op"] == new_op
    assert "NEW request text" in planner.calls[1]["transcript"]
    assert "OLD request text" not in planner.calls[1]["transcript"]
    assert view["turn"]["id"] == new_op and view["turn"]["state"] == "completed"
    assert [t["text"] for t in view["turns"]] == ["NEW request text", "Which file?"]
    rec = spec_session.load(state.tickets_root, sid).edits[0]["operation"]
    assert (rec["id"], rec["state"], rec["failure"], rec["superseded_by"]) == \
        (old_op, "interrupted", "superseded", new_op)


# Stop pressed while the edit's turn still waits for the superseded one: nothing is sent for the
# edit and its turn is recorded as stopped by its owner. A Stop of the superseded turn pressed
# before the edit does not stop the edit's turn.
def test_stop_while_the_edit_waits_sends_nothing(state):
    planner = state.run_spec_turn
    planner.gate.clear()
    _, s = state.open_conversation("OLD words", "", "req-wait-00001")
    sid = s["session_id"]
    deadline = time.monotonic() + 10
    while not planner.calls:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    with state._lock:
        state._turn_stops.add(sid)          # the person stopped the old turn first
    running = view_of(state, sid)
    assert state.edit_message(sid, body(running, "NEW words"), "req-wait-00002")[0] == 202
    with state._lock:
        assert sid not in state._turn_stops
        state._turn_stops.add(sid)          # Stop (stop_turn) while the edit's turn waits
    planner.outcomes = ["terminated"]
    planner.gate.set()
    view = settle(state, sid)
    assert len(planner.calls) == 1, planner.calls
    assert (view["turn"]["kind"], view["turn"]["state"], view["turn"]["failure"]) == \
        ("edit", "interrupted", "stopped"), view["turn"]
    assert "Nothing was sent for the edited message" in view["turn"]["recovery"]


# The real spec-turn child answers only the turn it was started for: named a turn an edit
# superseded, it exits before any model call (code 4) and changes nothing.
def test_the_spec_turn_child_refuses_a_superseded_turn(state, capsys):
    from harness import cli

    sid, view = stopped_conversation(state, "hey")
    state.edit_message(sid, body(view, "hello"), "req-child-0001")
    settle(state, sid)
    before = spec_session.path_for(state.tickets_root, sid).read_bytes()
    ns = argparse.Namespace(session_id=sid, max_turns=1, tickets_root=str(state.tickets_root),
                            config=str(CONFIG), _config=state.config, operation=view["turn"]["id"])
    assert cli.cmd_spec_turn(ns) == 4
    assert "was superseded" in capsys.readouterr().err
    assert spec_session.path_for(state.tickets_root, sid).read_bytes() == before


# The supervisor does not promote a sandboxed turn's transcript once the conversation runs another
# turn (an edit superseded it): the late answer never replaces the edited conversation, and the
# refusal is recorded. The current turn's transcript is promoted as usual.
def test_a_superseded_turn_s_transcript_is_not_promoted(tmp_path, capsys):
    from harness.runtime import record_scope

    root = tmp_path / "tickets"
    s = spec_session.Session(session_id="spec-late0000001", objective="hey")
    spec_session.append(s, "human", "hey", request_id="req-late-0001")
    spec_session.begin_operation(s, op_id="turn-old000000001", request_id="req-late-0001", kind="first")
    spec_session.save(s, root)
    scope = record_scope.build("spec-turn", tickets_root=root, runs_root=tmp_path / "runs",
                               session_id=s.session_id, writable=True)
    view = record_scope.View(scope)
    staged = view.stage / "sessions" / f"{s.session_id}.jsonl"
    staged.parent.mkdir(parents=True, exist_ok=True)
    late = spec_session.load(root, s.session_id)
    spec_session.append(late, "spec", "LATE answer to hey")
    # Meanwhile the person edited the message: the edit's own turn is current.
    edited = spec_session.load(root, s.session_id)
    spec_session.record_edit(edited, text="hello", request_id="req-late-0002",
                             operation=edited.operation)
    spec_session.begin_operation(edited, op_id="turn-new000000001", request_id="req-late-0002",
                                 kind="edit")
    spec_session.save(edited, root)
    staged.write_text(json.dumps({"v": spec_session.FORMAT_VERSION, **{
        k: v for k, v in late.to_json().items() if k != "turns"}}) + "\n"
        + "\n".join(json.dumps(t.to_json()) for t in late.turns) + "\n")
    assert view.promote() == []
    now = spec_session.load(root, s.session_id)
    assert [t.text for t in now.turns] == ["hello"] and now.operation["id"] == "turn-new000000001"
    assert "was superseded by turn turn-new000000001" in capsys.readouterr().err
    # The current turn's answer is promoted.
    current = spec_session.load(root, s.session_id)
    spec_session.append(current, "spec", "answer to hello")
    staged.write_text(json.dumps({"v": spec_session.FORMAT_VERSION, **{
        k: v for k, v in current.to_json().items() if k != "turns"}}) + "\n"
        + "\n".join(json.dumps(t.to_json()) for t in current.turns) + "\n")
    assert view.promote() == [s.session_id]
    assert [t.text for t in spec_session.load(root, s.session_id).turns] == ["hello", "answer to hello"]


# ------------------------------------------------------------------ requests and races

# A double click or a resend after a dropped connection is the same request: one edit, one turn,
# one planner call, whether the two arrive one after the other or at once.
def test_one_request_id_is_one_edit_and_one_dispatch(state):
    sid, view = stopped_conversation(state, "hey")
    planner = state.run_spec_turn
    planner.gate.clear()
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(
        state.edit_message(sid, body(view, "hello there"), "req-twice-0001"))) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    again = state.edit_message(sid, body(view, "hello there"), "req-twice-0001")
    planner.gate.set()
    settle(state, sid)
    assert sorted(code for code, _ in answers) == [200, 202] and again[0] == 200
    assert again[1]["duplicate"] is True
    assert len(spec_session.load(state.tickets_root, sid).edits) == 1
    assert len(planner.calls) == 2


# Two tabs: the second, still showing revision 1, is refused as a conflict with the message as it
# is now; nothing of it is saved.
def test_a_second_tab_s_stale_edit_is_a_conflict_with_the_current_message(state):
    sid, view = stopped_conversation(state, "hey")
    assert state.edit_message(sid, body(view, "from tab A"), "req-tabs-0001")[0] == 202
    settle(state, sid)
    code, out = state.edit_message(sid, body(view, "from tab B"), "req-tabs-0002")
    assert code == 409 and out["kind"] == "conflict", out
    assert out["current"]["text"] == "from tab A" and out["current"]["revision"] == 2
    assert "changed after you opened it" in out["error"]
    # The revision alone decides it too, for a client that names no turn.
    stale = {k: v for k, v in body(view, "from tab C").items() if k != "turn"}
    code, out = state.edit_message(sid, stale, "req-tabs-0003")
    assert code == 409 and out["kind"] == "conflict", out
    s = spec_session.load(state.tickets_root, sid)
    assert [t.text for t in s.turns if t.who == "human"] == ["from tab A"] and len(s.edits) == 1
    assert len(state.run_spec_turn.calls) == 2


# Retry and Edit at once: whichever is first wins. Retry first: the edit, made from the stopped
# turn the page showed, is a conflict. Edit first: Retry is refused as busy. One new call each way.
def test_retry_and_edit_together_one_wins(state, tmp_path):
    sid, view = stopped_conversation(state, "hey")
    planner = state.run_spec_turn
    planner.gate.clear()
    assert state.retry_turn(sid, "req-race-0001")[0] == 202
    code, out = state.edit_message(sid, body(view, "hello"), "req-race-0002")
    assert code == 409 and out["kind"] == "conflict", out
    planner.gate.set()
    settle(state, sid)
    assert len(planner.calls) == 2 and spec_session.load(state.tickets_root, sid).edits == []

    other = _state(tmp_path / "second")
    sid2, view2 = stopped_conversation(other, "hey")
    other.run_spec_turn.gate.clear()
    assert other.edit_message(sid2, body(view2, "hello"), "req-race-0003")[0] == 202
    code, out = other.retry_turn(sid2, "req-race-0004")
    assert code == 409 and out["kind"] == "busy", out
    other.run_spec_turn.gate.set()
    settle(other, sid2)
    assert len(other.run_spec_turn.calls) == 2


# A resend of the original message's request, after it was replaced, is not saved again.
def test_a_resent_replaced_message_is_not_a_second_message(state):
    sid, view = stopped_conversation(state, "hey")
    state.edit_message(sid, body(view, "hello"), "req-resend-001")
    settle(state, sid)
    code, out = state.answer(sid, "hey", "req-open-0001")
    assert code == 200 and out["duplicate"] is True
    assert [t.text for t in spec_session.load(state.tickets_root, sid).turns
            if t.who == "human"] == ["hello"]


# A restart while the edited message is being answered: the new window starts nothing by itself;
# the turn is reconciled like any interrupted one and answered again only by Retry, once, with the
# edited text.
def test_a_restart_during_the_edit_s_turn_does_not_run_it_twice(state, tmp_path):
    sid, view = stopped_conversation(state, "hey")
    state.run_spec_turn.gate.clear()
    assert state.edit_message(sid, body(view, "hello after restart"), "req-restart-01")[0] == 202
    deadline = time.monotonic() + 10
    while len(state.run_spec_turn.calls) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    # The window ends (its turn with it); a new one opens the same records.
    after = server.UIState(state.config, CONFIG, state.tickets_root)
    after.target_override = state.target_override
    after.run_spec_turn = Planner(after)
    s = spec_session.load(after.tickets_root, sid)
    s.operation["started"] = "2026-01-01T00:00:00+00:00"
    spec_session.save(s, after.tickets_root)
    seen = view_of(after, sid)
    assert seen["turn"]["kind"] == "edit" and seen["turn"]["state"] == "interrupted", seen["turn"]
    assert after.run_spec_turn.calls == [] and not after.turn_running_here(sid)
    assert after.retry_turn(sid, "req-restart-02")[0] == 202
    settle(after, sid)
    state.run_spec_turn.fail = "terminated"
    state.run_spec_turn.gate.set()
    settle(state, sid)
    assert len(after.run_spec_turn.calls) == 1
    assert "hello after restart" in after.run_spec_turn.calls[0]["transcript"]
    final = spec_session.load(after.tickets_root, sid)
    assert final.operation["kind"] == "retry" and final.operation["state"] == "completed"
    assert [t.text for t in final.turns] == ["hello after restart", "Which file?"]


# ------------------------------------------------------------------ what locks a message

# A task the message led to that a run started from (and so any candidate, approval or
# publication of it) locks the message: not editable, and an edit is refused.
def test_a_run_from_the_task_locks_the_message(state):
    sid, task, view = _ready_task(state)
    run = state.runs_root / "run-20261019-000000-aaaaaa"
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text(
        json.dumps({"event": "run_start", "ts": "2026-10-19T00:00:00+00:00", "objective": "",
                    "ticket_path": str(task)}) + "\n"
        + json.dumps({"event": "spec_session_linked", "session_id": sid, "ticket_path": str(task),
                      "file": "spec_session.jsonl"}) + "\n"
        + json.dumps({"event": "git_approved", "ts": "2026-10-19T00:10:00+00:00"}) + "\n")
    locked = view_of(state, sid)
    assert locked["editable"] is False and locked["edit_blocked"] == "run_started"
    before = spec_session.path_for(state.tickets_root, sid).read_bytes()
    code, out = state.edit_message(sid, body(view, "something else"), "req-lock-0001")
    assert code == 409 and out["why"] == "run_started" and "run started" in out["error"], out
    assert spec_session.path_for(state.tickets_root, sid).read_bytes() == before


# A ready task no run started from is withdrawn by the edit: kept as an earlier version marked as
# withdrawn, never carried forward, and a run can no longer start from it.
def test_a_ready_task_with_no_run_is_withdrawn_by_the_edit(state):
    sid, task, view = _ready_task(state)
    assert view["editable"] is True
    code, out = state.edit_message(sid, body(view, "a different request"), "req-wd-000001")
    assert code == 202, out
    s = spec_session.load(state.tickets_root, sid)
    assert s.ticket_versions[-1]["path"] == str(task)
    assert s.ticket_versions[-1]["withdrawn"] == "message_edited"
    assert s.edits[0]["withdrawn_task"]["path"] == str(task) and s.edits[0]["withdrawn_task"]["sha256"]
    settle(state, sid)
    refused = state.start_run(ticket_path=str(task))
    assert refused["kind"] == "task_superseded" and "withdrawn" in refused["error"], refused


# Messages of a clarification conversation, a conversation planning a revision after Request
# changes, and a finished (refused) one are not editable.
@pytest.mark.parametrize("why", ["clarification", "revision", "finished"])
def test_clarification_revision_and_finished_conversations_are_not_editable(state, why):
    sid, view = stopped_conversation(state, "hey")
    s = spec_session.load(state.tickets_root, sid)
    if why == "clarification":
        s.clarification = {"run_id": "run-x", "state": "open"}
    elif why == "revision":
        s.revision = {"run_id": "run-x", "state": "planned"}
    else:
        s.status = "refused"
    spec_session.save(s, state.tickets_root)
    now = view_of(state, sid)
    assert now["editable"] is False and now["edit_blocked"] == why
    code, out = state.edit_message(sid, body(view, "hello"), "req-not-00001")
    assert code == 409 and out["why"] == why


# ------------------------------------------------------------------ attachments

# A file sent with the message stays with its edited version unless it is removed there; a
# removed one stays in the conversation's record (the replaced version names it).
def test_attachments_are_kept_unless_removed(state):
    limits = state.config.attachments.limits()
    ids = []
    for name in ("notes.txt", "more.txt"):
        rec = attachments.create(state.tickets_root, name, b"empty lists return 0\n", limits)
        rec.update(state="ready", chars=21, read_pages=1)
        attachments._save(state.tickets_root, rec)
        ids.append(rec["id"])
    _, s = state.open_conversation("see the notes", "", "req-att-00001", attachments=tuple(ids))
    sid = s["session_id"]
    view = settle(state, sid)
    code, _ = state.edit_message(sid, body(view, "see the notes, please", attachments=ids),
                                 "req-att-00002")
    view = settle(state, sid)
    assert code == 202 and view["turns"][0]["attachments"] == ids
    code, _ = state.edit_message(sid, body(view, "see the first note", attachments=ids[:1]),
                                 "req-att-00003")
    settle(state, sid)
    s = spec_session.load(state.tickets_root, sid)
    assert code == 202 and list(s.turns[0].attachments) == ids[:1]
    assert s.edits[-1]["previous"]["attachments"] == ids
    assert all(attachments.load(state.tickets_root, i)["session_id"] == sid for i in ids)


# Writes a ready task for a new conversation (its first turn answered).
# Returns: (session id, task path, the view).
def _ready_task(state):
    _, s = state.open_conversation("fix the paginator", "", "req-ready-0001")
    sid = s["session_id"]
    settle(state, sid)
    task = state.tickets_root / "0001-T-1.md"
    task.write_text("# T-1: Fix the paginator\n\n## Problem\n\nx\n")
    s = spec_session.load(state.tickets_root, sid)
    s.status, s.ticket_path = "ready", str(task)
    spec_session.save(s, state.tickets_root)
    return sid, task, view_of(state, sid)
