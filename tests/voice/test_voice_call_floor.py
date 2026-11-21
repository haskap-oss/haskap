# tests/voice/test_voice_call_floor.py
# Purpose: Checks the group's floor on a voice call (harness.voice.call with
#   harness.haskap_agents.floor) offline: a guest whose claimed topic the person's words are about
#   raises a hand instead of speaking (its tile's state is "hand") and waits while Haskap answers,
#   then speaks when Haskap gives it the floor; the person's voice cuts off a guest still writing
#   its reply (nothing of it is said or kept) as well as one speaking, and a raised hand keeps
#   waiting while the person talks.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: tests/voice/test_voice_call's
#   speech engine and tests.haskap_agents' fake host sessions; no model loads.

from __future__ import annotations

import threading
import time

from harness.haskap_agents import floor
from tests.voice.test_voice_call import (  # noqa: F401
    FakeEngine,
    _conversation,
    _messages,
    _start,
    quick,
)


def _claim(c, gid, name, topic):
    conv = c.agents.conv(c.cid)
    told, refused = floor.claim(conv, gid, name, topic)
    assert not refused, told


def _until(cond, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_a_raised_hand_waits_for_haskap_then_gets_the_floor(tmp_path):
    cid, op, made = _conversation(
        tmp_path,
        [[("text", "Haskap here: two callers read the whole file.")]],
        [[("call", "give_verdict", {"verdict": "agree", "summary": "Two seek."}),
          ("text", "Critic: both of them seek, so keep a buffered path.")]])
    eng = FakeEngine()
    eng.gate = threading.Semaphore(0)
    c = _start(tmp_path, cid, op, eng)
    assert c.invite("critic")
    _claim(c, "critic", "Critic", "failure modes")
    t = threading.Thread(target=c.route, args=("What failure modes could streaming have?", True))
    t.start()
    # Haskap speaks first; the Critic's hand is up and it has not been asked yet.
    assert eng.started.wait(10)
    assert c.member("critic").state == "hand" and c.hands == ["critic"]
    assert len(made) == 2                       # Haskap's call session only
    rows = {m["id"]: m for m in c.view()["call"]["members"]}
    assert rows["critic"]["state"] == "hand"
    for _ in range(20):
        eng.gate.release()
    t.join(15)
    assert not t.is_alive()
    # Then it was given the floor, after Haskap, and its hand is down.
    assert [e["name"] for e in c.events if e["type"] == "clip"] == ["Haskap", "Critic"]
    assert c.hands == [] and c.member("critic").state == "waiting"
    guest = next(m for m in _messages(tmp_path, cid) if m["who"] == "guest")
    assert guest["joined_in"] is True and guest["spoken"] is True
    assert "You were not asked by name" in made[2].texts[0]
    states = [e["members"] for e in c.events if e["type"] == "members"]
    assert any(any(m["id"] == "critic" and m["state"] == "hand" for m in s) for s in states)


def test_the_persons_voice_cuts_an_agent_off_and_a_raised_hand_keeps_waiting(tmp_path):
    cid, op, made = _conversation(
        tmp_path,
        [[("wait",)]],                                     # the Critic's reply, being written
        [[("call", "give_verdict", {"verdict": "agree", "summary": "Fine."}),
          ("text", "One. Two. Three. Four.")]])            # the Critic again, speaking
    eng = FakeEngine()
    c = _start(tmp_path, cid, op, eng)
    assert c.invite("critic") and c.invite("reviewer")
    _claim(c, "reviewer", "Reviewer", "the API")
    t = threading.Thread(target=c.route, args=("Critic, what could break the API?", True))
    t.start()
    fl = floor.of(cid)
    assert _until(lambda: fl.speaker == "critic")
    assert c.member("reviewer").state == "hand"
    # The person talks while the Critic is still writing: it stops, nothing of it is kept.
    got = c.hear(b"SPEECH" + b"\0" * 64)
    assert got == {"speech": True, "barge": True}
    t.join(10)
    assert not t.is_alive()
    barge = [e for e in c.events if e["type"] == "barge"]
    assert barge[-1]["text"] == "You started talking, so Critic stopped"
    assert not [m for m in _messages(tmp_path, cid) if m["who"] in ("guest", "card")]
    # The Reviewer's hand stayed up: the person spoke, so it waits (it was not asked).
    assert c.hands == ["reviewer"] and c.member("reviewer").state == "hand"
    assert len(made) == 2                       # Haskap's session and the Critic's stopped one
    # The Critic speaking is cut off too.
    eng.gate = threading.Semaphore(0)
    t = threading.Thread(target=c.guest_turn, args=("critic", "Go on."))
    t.start()
    assert eng.started.wait(10)
    eng.gate.release()
    assert _until(lambda: any(e["type"] == "clip" and e["name"] == "Critic" for e in c.events))
    assert c.hear(b"SPEECH" + b"\0" * 64)["barge"] is True
    t.join(10)
    assert barge[-1]["name"] == "Critic"
    assert [e for e in c.events if e["type"] == "barge"][-1]["name"] == "Critic"
    assert len(eng.said) == 1                   # nothing more of its words was made
