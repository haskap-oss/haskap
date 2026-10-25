# tests/ui/test_conversation_state.py
# Purpose: Checks that a conversation's state is the server's, and that a request is
#   acted on once.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every message a person sent is saved before the agent's turn starts; the turn runs in
# the background and is recorded as running, completed, failed or interrupted.
# A request that names itself (a resend after a dropped connection, a second tab, a
# double click) finds its work already done instead of doing it again.
# These go through `UIState`, the object the HTTP handlers call, with the sandboxed
# child replaced by a function.

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import spec_session
from harness.record import heartbeat, operations
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Stand-in for the spec-turn child: it answers the way `harness spec-turn` does,
# appending the agent's turn to the session file, and can be held or made to fail.
# State: `calls` records every call; `gate` holds a call while cleared (each call waits
# up to 10 s); `fail` is the error text returned with code 1 when set.
class Child:
    # Starts with the gate open, no calls and no failure; `reply` is the agent's answer.
    def __init__(self, state, reply="Which file?"):
        self.state, self.reply = state, reply
        self.calls: list[dict] = []
        self.gate = threading.Event()
        self.gate.set()
        self.fail = ""

    # Records the call, waits on the gate, then returns (1, fail) or appends a run id
    # and the reply to the saved session and returns (0, "").
    def __call__(self, sid, **recorded):
        self.calls.append({"sid": sid, **recorded})
        self.gate.wait(10)
        if self.fail:
            return 1, self.fail
        s = spec_session.load(self.state.tickets_root, sid)
        s.run_ids.append(f"run-{len(self.calls):04d}")
        spec_session.append(s, "spec", self.reply)
        spec_session.save(s, self.state.tickets_root)
        return 0, ""


# Autouse: every conversation here needs a saved model for the Task Planner (the
# planner_ready fixture).
@pytest.fixture(autouse=True)
def _planner(planner_ready):
    pass


# A UIState on the trial mode with a scratch runs folder, a chosen target repository and
# a Child as its spec-turn runner.
@pytest.fixture
def state(tmp_path):
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": tmp_path / "runs"})
    st = server.UIState(config, CONFIG, tmp_path / "tickets")
    (tmp_path / "repo").mkdir()
    st.target_override = tmp_path / "repo"
    st.run_spec_turn = Child(st)
    return st


# Waits up to `timeout` seconds for the conversation's turn to stop running here and
# returns its session view.
# Errors: AssertionError when the turn does not settle in time.
def settle(state, sid, timeout=10.0):
    deadline = time.monotonic() + timeout
    while state.turn_running_here(sid):
        assert time.monotonic() < deadline, "the turn did not settle"
        time.sleep(0.01)
    return state.session_view(spec_session.load(state.tickets_root, sid))


# ------------------------------------------------------------- one request, once

# A resent start with the same request id returns the conversation already opened, as a
# duplicate, without a second conversation or a second turn.
def test_a_resent_start_finds_the_conversation_it_opened(state):
    code, first = state.open_conversation("fix the paginator", "trial", "req-aaaaaaaa")
    again_code, again = state.open_conversation("fix the paginator", "trial", "req-aaaaaaaa")
    settle(state, first["session_id"])
    assert code == 202 and again_code == 200 and again["duplicate"] is True
    assert again["session_id"] == first["session_id"]
    assert len(spec_session.listing(state.tickets_root)) == 1, "a second conversation was opened"
    assert len(state.run_spec_turn.calls) == 1, "a second paid turn was started"


# A resent answer with the same request id is saved and answered once.
def test_a_resent_answer_is_saved_once_and_answered_once(state):
    _, s = state.open_conversation("fix it", "", "req-bbbbbbbb")
    sid = s["session_id"]
    settle(state, sid)
    one = state.answer(sid, "src/a.py", "req-cccccccc")
    two = state.answer(sid, "src/a.py", "req-cccccccc")
    view = settle(state, sid)
    assert one[0] == 202 and two[0] == 200 and two[1]["duplicate"] is True
    assert [t["text"] for t in view["turns"] if t["who"] == "human"] == ["fix it", "src/a.py"]
    assert len(state.run_spec_turn.calls) == 2


# A message sent while the agent's turn is running is refused as busy (409), kept in the
# box, and not saved.
def test_a_message_while_the_agent_is_working_is_refused_and_not_saved(state):
    state.run_spec_turn.gate.clear()
    _, s = state.open_conversation("fix it", "", "req-dddddddd")
    sid = s["session_id"]
    assert s["in_flight"] is True and s["turn"]["kind"] == "first"
    code, busy = state.answer(sid, "more detail", "req-eeeeeeee")
    state.run_spec_turn.gate.set()
    view = settle(state, sid)
    assert code == 409 and busy["kind"] == "busy" and "kept in the box" in busy["recovery"]
    assert "more detail" not in [t["text"] for t in view["turns"]]


# A message to a conversation whose ticket is ready is refused as finished (409) and not
# saved.
def test_a_finished_conversation_refuses_a_message_and_says_so(state):
    _, s = state.open_conversation("fix it", "", "req-ffffffff")
    sid = s["session_id"]
    settle(state, sid)
    done = spec_session.load(state.tickets_root, sid)
    done.status = "ready"
    spec_session.save(done, state.tickets_root)
    code, out = state.answer(sid, "one more thing", "req-gggggggg")
    assert code == 409 and out["kind"] == "finished" and out["session"]["status"] == "ready"
    assert "one more thing" not in [t.text for t in spec_session.load(state.tickets_root, sid).turns]


# ------------------------------------------------------- failures you can act on

# A failed turn keeps the message, reports a 503 as the provider unavailable without
# blaming a provider, and a resent retry runs once; with nothing failed there is nothing
# to retry.
def test_a_failed_turn_keeps_the_message_says_why_and_is_retried_once(state):
    state.run_spec_turn.fail = ("openhands.sdk.conversation.exceptions.ConversationRunError: "
                                "Conversation run failed for id=x: 503")
    _, s = state.open_conversation("fix it", "", "req-hhhhhhhh")
    sid = s["session_id"]
    view = settle(state, sid)
    assert view["turn"]["state"] == "failed" and view["needs_agent"] is True
    # A 503 is the provider not answering: said so, and not as a key problem.
    assert view["turn"]["failure"] == "provider_unavailable"
    # No provider is named in the error, so none is blamed (and no key help).
    assert view["turn"]["provider"] == "" and "credential_help" not in view
    assert "retry this saved message" in view["turn"]["recovery"].lower()
    assert [t["text"] for t in view["turns"]] == ["fix it"], "the message was lost"

    state.run_spec_turn.fail = ""
    first = state.retry_turn(sid, "req-iiiiiiii")
    second = state.retry_turn(sid, "req-iiiiiiii")
    view = settle(state, sid)
    assert first[0] == 202 and second[1].get("duplicate") is True
    assert len(state.run_spec_turn.calls) == 2, "the retry ran twice"
    assert view["turn"]["state"] == "completed" and view["awaiting_human"] is True
    code, nothing = state.retry_turn(sid, "req-jjjjjjjj")
    assert code == 409 and nothing["kind"] == "nothing_to_retry"


# A spend ceiling failure names the conversation's API spending limit in its mode.
def test_a_spend_ceiling_reads_as_the_conversation_s_allowance(state):
    state.run_spec_turn.fail = "spend ceiling reached: stage spec at $1.01 of $1.00"
    _, s = state.open_conversation("fix it", "trial", "req-kkkkkkkk")
    view = settle(state, s["session_id"])
    assert "API spending limit ($1.00 in trial mode)" in view["turn"]["error"]


# --------------------------------------------------------- mode, allowance, repo

# The mode a conversation asks for is recorded, passed to the turn and shown with that
# mode's spec allowance, not the UI's mode's.
def test_the_conversation_s_mode_is_recorded_used_and_shown_with_its_allowance(state):
    # The UI here is on trial (the fixture); the conversation asks for
    # balanced, whose spec allowance is not trial's.
    _, s = state.open_conversation("fix it", "balanced", "req-llllllll")
    view = settle(state, s["session_id"])
    assert view["mode"] == "balanced" and view["mode_recorded"] is True
    assert state.run_spec_turn.calls[0]["mode"] == "balanced"
    balanced = load_config(CONFIG, mode="balanced").budget.stage_usd["spec"]
    assert balanced != load_config(CONFIG, mode="trial").budget.stage_usd["spec"]
    assert view["allowance_usd"] == balanced


# A later turn runs in the conversation's own repository after the UI's target changes.
def test_a_turn_works_where_the_conversation_is_whatever_the_ui_targets_now(state, tmp_path):
    _, s = state.open_conversation("fix it", "", "req-mmmmmmmm")
    sid = s["session_id"]
    settle(state, sid)
    (tmp_path / "other").mkdir()
    state.target_override = tmp_path / "other"
    state.answer(sid, "and this", "req-nnnnnnnn")
    settle(state, sid)
    assert state.run_spec_turn.calls[1]["repo"] == str((tmp_path / "repo").resolve())


# A UIState with no chosen target has none and refuses to open a conversation (409,
# no_target) without writing a session.
def test_nothing_is_targeted_until_someone_chooses(tmp_path):
    st = server.UIState(load_config(CONFIG), CONFIG, tmp_path / "tickets")
    assert st.target_chosen() is False and st.target_path() is None
    code, out = st.open_conversation("fix it", "", "req-oooooooo")
    assert code == 409 and out["kind"] == "no_target"
    assert not (tmp_path / "tickets" / "sessions").exists()


# A format-2 conversation (an unsupported development version's) is not converted: it is not
# listed, it cannot be opened or answered, and its file stays byte for byte.
def test_a_format_2_conversation_is_not_listed_opened_or_answered(state):
    import pytest

    root = state.tickets_root / "sessions"
    root.mkdir(parents=True)
    head = {"v": 2, "session_id": "spec-old000000000", "objective": "fix it",
            "status": "awaiting_human", "ticket_path": "", "repo_path": str(state.target_override),
            "refusals": [], "problems": [], "spend_usd": 0.34, "run_ids": ["run-x"],
            "created": "2026-09-27T03:05:40+00:00", "updated": "2026-09-27T03:07:35+00:00",
            "awaiting_human": True, "needs_agent": False}
    turns = [{"who": "human", "text": "fix it", "ts": "t1"},
             {"who": "spec", "text": "Which file?", "ts": "t3"}]
    path = root / "spec-old000000000.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in [head, *turns]) + "\n")
    before = path.read_bytes()
    assert all(r["session_id"] != "spec-old000000000" for r in spec_session.listing(state.tickets_root))
    with pytest.raises(spec_session.UnsupportedSession, match="unsupported development version"):
        spec_session.load(state.tickets_root, "spec-old000000000")
    with pytest.raises(spec_session.UnsupportedSession):
        spec_session.header(state.tickets_root, "spec-old000000000")
    try:
        state.answer("spec-old000000000", "src/a.py", "req-pppppppp")
    except spec_session.SessionError:
        pass
    assert path.read_bytes() == before


# ------------------------------------------------------- after the UI restarts

# Records a running reply operation (request req-qqqqqqqq) on the saved conversation,
# optionally with its start time, and adds run-late to its runs.
# Returns: the run-late directory under the runs folder (not created).
def _running_op(state, sid, *, started=None):
    s = spec_session.load(state.tickets_root, sid)
    spec_session.begin_operation(s, op_id="turn-x", request_id="req-qqqqqqqq", kind="reply")
    if started:
        s.operation["started"] = started
    s.run_ids.append("run-late")
    spec_session.save(s, state.tickets_root)
    return state.runs_root / "run-late"


# A turn left running by a previous UI is in flight while its heartbeat is fresh,
# interrupted once it ends without an answer, and completed when its audit records the
# answer.
def test_a_turn_a_previous_ui_started_is_judged_by_its_own_record(state):
    _, s = state.open_conversation("fix it", "", "req-rrrrrrrr")
    sid = s["session_id"]
    settle(state, sid)
    run = _running_op(state, sid)
    run.mkdir(parents=True)
    # Its heartbeat is fresh: still running, though no thread here runs it.
    beat = heartbeat.Heartbeat(run, "run-late").start()
    try:
        assert state.session_view(spec_session.load(state.tickets_root, sid))["in_flight"] is True
    finally:
        beat.stop()
    # Ended without recording an answer: interrupted, and said so.
    view = state.session_view(spec_session.load(state.tickets_root, sid))
    assert view["in_flight"] is False and view["turn"]["state"] == "interrupted"
    # It recorded its answer before the UI noticed: completed.
    (run / "audit.jsonl").write_text(json.dumps({"ts": "t", "run_id": "run-late",
                                                  "event": "spec_paused"}) + "\n")
    assert state.session_view(spec_session.load(state.tickets_root, sid))["turn"]["state"] == "completed"


# ------------------------------------------------------------- runs, once

# Stand-in subprocess with pid 7 whose poll() returns `code` (None while running).
class _Proc:
    pid = 7

    # Keeps the exit code poll() returns.
    def __init__(self, code=None):
        self.code = code

    # Returns the stand-in exit code, None while running.
    def poll(self):
        return self.code


# A resent start returns the run already started, and a second resume of an interrupted
# run returns the first resume's run, each spawning one process.
def test_a_resent_start_or_resume_returns_the_run_already_started(state):
    spawned = []
    state.spawn = lambda argv, **kw: spawned.append(argv) or _Proc()
    first = state.start_run(objective="x", request_id="req-ssssssss")
    again = state.start_run(objective="x", request_id="req-ssssssss")
    assert again["run_id"] == first["run_id"] and again["duplicate"] and len(spawned) == 1
    # An interrupted run as the harness writes one (a whole record of this version).
    from harness.record import events
    from tests.support import trouble_world as tw

    log, _run = tw.start(state.runs_root, "run-1")
    log.record(events.RunInterrupted())
    r1 = state.resume_run("run-1", "req-tttttttt")
    r2 = state.resume_run("run-1", "req-uuuuuuuu")      # a second tab, its own request
    assert r2["run_id"] == r1["run_id"] and r2["duplicate"] and len(spawned) == 2


# A run started from a conversation's ticket targets the conversation's repository, not
# the UI's current target.
def test_a_run_from_a_conversation_goes_where_the_conversation_was(state, tmp_path):
    _, s = state.open_conversation("fix it", "", "req-vvvvvvvv")
    settle(state, s["session_id"])
    done = spec_session.load(state.tickets_root, s["session_id"])
    ticket = state.tickets_root / "0001-T-1.md"
    ticket.write_text("# T-1: x\n")
    done.status, done.ticket_path = "ready", str(ticket)
    spec_session.save(done, state.tickets_root)
    (tmp_path / "elsewhere").mkdir()
    state.target_override = tmp_path / "elsewhere"
    argv = []
    state.spawn = lambda a, **kw: argv.extend(a) or _Proc()
    state.start_run(ticket_path=ticket.name)
    assert argv[argv.index("--repo") + 1] == str((tmp_path / "repo").resolve())


# A started run whose process exited reads as interrupted with its exit code; a running
# publisher reads as publishing, and a failed one with no authorization recorded offers a new
# approval.
def test_an_exited_process_and_a_publisher_are_reconciled(state):
    state.started["run-a"] = server.StartedRun("run-a", _Proc(code=-9))
    live = state.reconcile("run-a", {"running": True, "publication": {"state": "none"},
                                     "phase": {"phase": "working"}})
    assert live["state"] == operations.INTERRUPTED and live["running"] is False
    assert "exited (code -9)" in live["phase"]["next"]
    state.publishing["run-b"] = _Proc()
    live = state.reconcile("run-b", {"running": False, "publication": {"state": "none"}})
    assert live["publication"]["state"] == "in_progress", "approval fell back to the button"
    state.publishing["run-b"] = _Proc(code=1)
    live = state.reconcile("run-b", {"running": False, "publication": {"state": "none"}})
    assert live["publication"]["state"] == "failed" and live["phase"]["action"] == "approve_again"


# ----------------------------------------------------- signed-in browsers

# The signed-in session is kept by the access module, not the server: a new server (a
# restart) accepts it and refuses anything else.
def test_a_signed_in_browser_stays_signed_in_across_a_restart(tmp_path):
    from tests.support import signin

    a = server.UIState(load_config(CONFIG), CONFIG, tmp_path / "t")
    sid = signin.owner_session()
    assert a.authorised(sid)
    b = server.UIState(load_config(CONFIG), CONFIG, tmp_path / "t")
    assert b.authorised(sid) and not b.authorised("someone-else")


# The folder holding the token file is one of the sandbox's secret paths.
def test_the_settings_folder_is_where_the_sandbox_cannot_see(monkeypatch, tmp_path):
    from harness.paths import token_path
    from harness.runtime.sandbox import secret_paths

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert token_path().parent in secret_paths()


# ------------------------------------------------------- the heartbeat itself

# The heartbeat ticks from its own thread during a blocking step and records its end and
# process id when stopped.
def test_a_heartbeat_ticks_while_the_loop_is_blocked_and_says_goodbye(tmp_path):
    beat = heartbeat.Heartbeat(tmp_path, "run-h", every=0.05).start()
    first = heartbeat.read(tmp_path)["ts"]
    time.sleep(0.3)           # a blocking step: no event loop runs here
    assert heartbeat.read(tmp_path)["ts"] != first
    beat.stop()
    last = heartbeat.read(tmp_path)
    assert last["ended"] is True and last["pid"] == os.getpid()


# operations.liveness reads live, quiet and lost from the heartbeat's age, its end, the
# process's exit and a fallback age.
def test_liveness_separates_quiet_from_lost():
    L = operations.liveness
    assert L(heartbeat_age=5) == "live"
    assert L(heartbeat_age=operations.QUIET_AFTER_SECONDS + 1) == "quiet"
    assert L(heartbeat_age=operations.LOST_AFTER_SECONDS + 1) == "lost"
    assert L(heartbeat_age=operations.LOST_AFTER_SECONDS + 1, exited=False) == "quiet"
    assert L(heartbeat_age=1, heartbeat_ended=True) == "lost"
    assert L(heartbeat_age=None, fallback_age=10_000) == "quiet", "no heartbeat can only be quiet"
    assert L(heartbeat_age=1, exited=True) == "lost"


# A turn whose answer is saved is done at once, though its process lingers, and that
# process's late ending does not overwrite the next turn a person started meanwhile.
def test_an_answered_turn_is_done_and_its_late_ending_does_not_touch_the_next(state):
    child = state.run_spec_turn
    finish = threading.Event()
    real = child.__call__

    # Stand-in turn that saves the answer and then, on the first call only, lingers
    # until `finish` is set.
    def slow_to_finish(sid, **recorded):
        out = real(sid, **recorded)       # the answer is saved here
        if len(child.calls) == 1:
            finish.wait(10)                # ...and the process lingers
        return out

    state.run_spec_turn = slow_to_finish
    _, s = state.open_conversation("fix it", "", "req-wwwwwwww")
    sid = s["session_id"]
    deadline = time.monotonic() + 5
    while not spec_session.load(state.tickets_root, sid).awaiting_human:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    view = state.session_view(spec_session.load(state.tickets_root, sid))
    assert view["in_flight"] is False and view["turn"]["state"] == "completed"
    child.gate.clear()                     # the next turn will be running
    first = state._turns[sid]              # the first turn's thread, still lingering
    code, _ = state.answer(sid, "src/a.py", "req-xxxxxxxx")
    assert code == 202
    finish.set()                           # the first turn's process ends now
    first.join(10)                         # ...and its ending has been recorded, or not
    assert not first.is_alive()
    op = spec_session.load(state.tickets_root, sid).operation
    assert op["request_id"] == "req-xxxxxxxx" and op["state"] == "running", op
    child.gate.set()
    assert settle(state, sid)["turn"]["state"] == "completed"
