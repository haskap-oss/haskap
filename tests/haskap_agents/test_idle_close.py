# tests/haskap_agents/test_idle_close.py
# Purpose: Checks that a conversation's session left idle is closed (harness.haskap_agents
#   conversation: IDLE_SECONDS, close_idle, Reaper) and that nothing the person sees changes:
#   after IDLE_SECONDS with no turn the session is closed, no message is added, and the next
#   turn opens a new session given the conversation so far and answers; a running turn, a held
#   lock, a Stop waiting for a turn, and a guest's turn are never closed under; a turn racing
#   the reaper waits for the close and opens a new session (never a closed one, never told
#   someone is speaking); the reaper goes on past a close that raises, stops when told, and the
#   UI server runs one and stops it with itself. (A live voice call: tests/voice/
#   test_voice_call.py; a real runtime's process tree ending on an idle close:
#   tests/haskap_agents/test_gateway_codex.py.)
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only (tests.haskap_agents'
#   fake host sessions); idle time is a fake clock, never waited for.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.haskap_agents import conversation, floor, groupchat, planner
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, opener

IDLE = conversation.IDLE_SECONDS
ROOT = Path(__file__).resolve().parents[2]


# A fake clock for idle time: ``clock[0]`` is now; tests move it on. The plan's entries count
# as installed (nothing is installed in a test).
@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    now = [100_000.0]
    monkeypatch.setattr(conversation, "_clock", lambda: now[0])
    yield now
    for conv in list(conversation._LIVE.values()):
        conv.close()


# Returns: (conversation id, opener, sessions made): Haskap proposed the task in a first turn.
def _started(tmp_path, *more):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]], *more)
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    return v["id"], op, made


# Returns: (an opener as ``op`` whose sessions note a turn given to them once closed; those
#   sessions).
def _checked(op):
    used_closed: list = []

    def open_(**kw):
        s, extra = op(**kw)
        real = s.turn

        def turn(**k):
            if s.closed:
                used_closed.append(s)
            return real(**k)

        s.turn = turn
        return s, extra

    return open_, used_closed


def _until(cond, seconds=10.0):
    end = time.monotonic() + seconds
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    return cond()


def test_an_idle_session_is_closed_and_the_next_turn_is_handed_the_conversation(tmp_path, clock):
    cid, op, made = _started(tmp_path, [[("text", "Still here.")]])
    before = planner.get(cid, root=tmp_path)["messages"]
    assert planner.get(cid, root=tmp_path)["live"]
    # Not yet idle long enough: kept.
    clock[0] += IDLE - 1
    assert conversation.close_idle() == [] and not made[0].closed
    clock[0] += 1
    assert conversation.close_idle() == [cid]
    assert made[0].closed and cid not in conversation._LIVE
    # Nothing the person sees changed: no message, the record as it was.
    v = planner.get(cid, root=tmp_path)
    assert v["messages"] == before and not v["live"] and v["stop"] is None
    # The next turn opens a new session, given the conversation so far, and answers.
    v = planner.say(cid, "Any change?", root=tmp_path, opener=op)
    assert len(made) == 2 and made[0].texts == [made[0].texts[0]]
    told = made[1].texts[0]
    assert "This conversation was started earlier" in told
    assert "[Person] Fix my login bug" in told and "[You] Proposed." in told
    assert '"title": "Fix the login bug"' in told and told.endswith("Any change?")
    assert (v["messages"][-1]["who"], v["messages"][-1]["text"]) == ("planner", "Still here.")
    # The turn's end is the session's last activity: idle again from there.
    clock[0] += IDLE - 1
    assert conversation.close_idle() == [] and not made[1].closed
    clock[0] += 1
    assert conversation.close_idle() == [cid] and made[1].closed


def test_a_running_turn_a_held_lock_and_a_waiting_stop_are_never_closed_under(tmp_path, clock):
    cid, op, made = _started(tmp_path)
    made[0].turns.append([("wait",)])
    done: list = []
    t = threading.Thread(target=lambda: done.append(
        planner.say(cid, "Think about it", root=tmp_path, opener=op)))
    t.start()
    assert _until(lambda: len(made[0].texts) == 2), "the turn never reached its session"
    clock[0] += 10 * IDLE
    assert conversation.close_idle() == [] and not made[0].closed
    t.join(15)
    # The turn ran on its session to the end (the stand-in's wait ends uncancelled).
    assert done and done[0]["messages"][-1]["text"] == "not cancelled" and len(made) == 1
    # The conversation's lock held (an edit, a guest's turn): never closed under it.
    clock[0] += 10 * IDLE
    with conversation._lock(cid):
        assert conversation.close_idle() == [] and not made[0].closed
    # Letting go of it is activity: idle from then.
    assert conversation.close_idle() == []
    # A Stop asked for a turn about to start: kept for that turn.
    clock[0] += IDLE
    assert conversation.request_stop(cid, starting=True)
    assert conversation.close_idle() == [] and not made[0].closed
    conversation.drop_stop(cid)
    assert conversation.close_idle() == [cid] and made[0].closed


def test_a_guests_turn_is_never_closed_under(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(floor, "STOP_WAIT", 5.0)
    floor.reset()
    try:
        cid, op, made = _started(tmp_path, [[("wait",)]])
        groupchat.invite(cid, "Critic", available=[CLAUDE, CHATGPT], root=tmp_path)
        t = threading.Thread(target=lambda: groupchat.post(
            cid, "@Critic what could kill this?", root=tmp_path, opener=op))
        t.start()
        assert _until(lambda: len(made) == 2 and made[1].texts), "the guest never spoke"
        clock[0] += 10 * IDLE
        assert conversation.close_idle() == [] and not made[0].closed
        t.join(20)
        assert not t.is_alive()
        # Haskap's own session stayed the one it had; the guest's own closed with its turn.
        assert made[1].closed and not made[0].closed and conversation._LIVE[cid].session._session is made[0]
    finally:
        floor.reset()


def test_a_turn_racing_the_reaper_waits_and_opens_a_new_session(tmp_path, clock):
    op, used_closed = _checked(opener([[("call", "propose_task", TASK), ("text", "Proposed.")]],
                                      [[("text", "Fresh.")]])[0])
    made: list = []

    def tracking(**kw):
        s, extra = op(**kw)
        made.append(s)
        return s, extra

    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=tracking)["id"]
    # The old session's close takes a while (a runtime ending its tree).
    closing, go = threading.Event(), threading.Event()
    real_close = made[0].close

    def slow_close():
        closing.set()
        go.wait(10)
        real_close()

    made[0].close = slow_close
    clock[0] += IDLE
    reaped: list = []
    reaper = threading.Thread(target=lambda: reaped.extend(conversation.close_idle()))
    reaper.start()
    assert closing.wait(10)
    # Meanwhile no one is speaking: a Stop finds no turn, and the page shows none.
    assert conversation.request_stop(cid) is False and not planner.get(cid, root=tmp_path)[
        "speaking"]
    got: list = []
    turn = threading.Thread(target=lambda: got.append(
        planner.say(cid, "Still there?", root=tmp_path, opener=tracking)))
    turn.start()
    time.sleep(0.3)
    assert turn.is_alive() and len(made) == 1, "the turn did not wait for the close"
    go.set()
    reaper.join(10)
    turn.join(10)
    assert reaped == [cid] and got and got[0]["messages"][-1]["text"] == "Fresh."
    assert len(made) == 2 and made[0].texts == [made[0].texts[0]] and used_closed == []
    assert "This conversation was started earlier" in made[1].texts[0]


def test_many_turns_racing_the_reaper_never_use_a_closed_session(tmp_path, clock):
    op, used_closed = _checked(opener()[0])
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    busy: list = []
    for i in range(25):
        clock[0] += IDLE

        def say(i=i):
            try:
                planner.say(cid, f"Message {i}", root=tmp_path, opener=op)
            except conversation.Busy as exc:
                busy.append(exc)

        a = threading.Thread(target=conversation.close_idle)
        b = threading.Thread(target=say)
        (a.start(), b.start()) if i % 2 else (b.start(), a.start())
        a.join(10)
        b.join(10)
    assert used_closed == [] and busy == []
    texts = [m["text"] for m in planner.get(cid, root=tmp_path)["messages"]
             if m["who"] == "person"]
    assert texts[-1] == "Message 24" and len(texts) == 26


def test_the_reaper_goes_on_past_a_close_that_raises_and_stops_when_told(
        tmp_path, clock, monkeypatch):
    a, _op, made_a = _started(tmp_path / "a")
    b, _op, made_b = _started(tmp_path / "b")
    real = planner.Planner.close

    def close(self):
        if self.id == a:
            raise RuntimeError("the tool server would not close")
        real(self)

    monkeypatch.setattr(planner.Planner, "close", close)
    clock[0] += IDLE
    reaper = conversation.Reaper(every=0.02)
    reaper.start()
    try:
        assert _until(lambda: made_b[0].closed), "the other conversation was not closed"
        assert reaper.alive()
        # It keeps trying the one that raised, and goes on once it closes.
        monkeypatch.setattr(planner.Planner, "close", real)
        assert _until(lambda: made_a[0].closed) and reaper.alive()
    finally:
        reaper.stop(wait=5)
    assert not reaper.alive()
    # Nothing it did is in either conversation.
    for cid, root in ((a, tmp_path / "a"), (b, tmp_path / "b")):
        assert [m["text"] for m in planner.get(cid, root=root)["messages"]] == [
            "Fix my login bug", "Proposed."]


def test_the_ui_server_runs_the_reaper_and_stops_it_with_itself(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    try:
        reaper = srv.RequestHandlerClass.state.idle_sessions
        assert isinstance(reaper, conversation.Reaper) and reaper.alive()
        assert reaper._thread.daemon            # never keeps the process alive
    finally:
        srv.server_close()
    reaper._thread.join(5)
    assert not reaper.alive()
