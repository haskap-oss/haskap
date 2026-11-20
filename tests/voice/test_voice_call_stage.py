# tests/voice/test_voice_call_stage.py
# Purpose: Checks sharing on a voice call's stage (harness.voice.call): a member raises its hand to share; Haskap approves by default; with "Ask me" the person approves from the tile or says "go ahead", or declines ("not now"); one raised hand per member and one share at a time, later ones in order; the person can always stop or take over the stage; every request, answer and share is a line of the chat; and a share never bypasses approval.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The same stand-ins as tests/voice/test_voice_call.py (its fixture and helpers): no model
# loads; the members' turns are the real planner and groupchat on fake host sessions.

from __future__ import annotations

import pytest

from harness.voice import call, speech
from tests.haskap_agents.test_haskap_agents import _error
from tests.voice.test_voice_call import (  # noqa: F401 - quick is the fixture
    _conversation,
    _messages,
    _post,
    _start,
    quick,
)

PLAN = {"kind": "plan", "title": "the plan"}
OPTIONS = {"kind": "options", "title": "the options"}


def _lines(tmp_path, cid):
    return [m["text"] for m in _messages(tmp_path, cid) if m["who"] == "system"]


def test_a_member_raises_its_hand_to_share(tmp_path):
    speech.set_share_policy("ask")
    cid, op, made = _conversation(tmp_path, [[
        ("call", "share_on_stage", {"what": "plan"}),
        ("call", "share_on_stage", {"what": "options"}),
        ("text", "I would like to show the plan.")]], [[("text", "Ok.")]])
    c = _start(tmp_path, cid, op)
    assert c.policy == "ask"
    c.invite("critic")
    c.route("Critic, what do you think?", spoken=True)
    critic = made[1]
    assert _error(critic.results[0]) == (
        False, "Your hand is raised to show the plan; the person decides.")
    # One raised hand per member.
    assert _error(critic.results[1]) == (
        True, "Critic already has a hand raised; wait for the answer.")
    v = c.view()["call"]
    assert v["stage"] is None
    assert [(h["member"], h["name"], h["title"]) for h in v["hands"]] == [
        ("critic", "Critic", "the plan")]
    assert "Critic raised a hand: wants to show the plan" in _lines(tmp_path, cid)
    assert [e["hand"]["member"] for e in c.events if e["type"] == "hand"] == ["critic"]


def test_haskap_approves_a_members_share_by_default(tmp_path):
    cid, op, _made = _conversation(tmp_path, [[("text", "Hi.")]])
    c = _start(tmp_path, cid, op)
    assert c.policy == "haskap"
    c.invite("critic")
    assert c.offer(PLAN, "critic", "Critic")[0] == "shown"
    assert c.view()["call"]["hands"] == []
    st = c.view()["call"]["stage"]
    assert (st["kind"], st["by"], st["member"]) == ("plan", "Critic", "critic")
    lines = _lines(tmp_path, cid)
    i = lines.index("Critic raised a hand: wants to show the plan")
    assert lines[i + 1:i + 3] == ["Haskap let Critic show the plan", "Critic shared the plan"]
    # Haskap's own shares need no approval: no hand, no answer.
    before = len(_lines(tmp_path, cid))
    c.stop_share()
    assert c.offer(OPTIONS, "haskap", "Haskap")[0] == "shown"
    assert _lines(tmp_path, cid)[before:] == ["You stopped Critic's share",
                                              "Haskap shared the options"]


def test_ask_me_approval_from_the_tile_and_by_voice_and_decline(tmp_path):
    cid, op, made = _conversation(tmp_path, [[("text", "Hi.")]])
    c = _start(tmp_path, cid, op)
    status, _v = _post("/api/voice/call", {"op": "share_policy", "c": cid, "policy": "ask"})
    assert status == 200 and c.policy == "ask" and speech.share_policy() == "ask"
    assert _post("/api/voice/call", {"op": "share_policy", "c": cid, "policy": "x"})[0] == 400
    c.invite("critic")
    c.invite("reviewer")
    # From the tile: Approve.
    got, req = c.offer(PLAN, "critic", "Critic")
    assert got == "raised" and c.view()["call"]["stage"] is None
    assert _post("/api/voice/call", {"op": "hand", "c": cid, "hand": req["id"],
                                     "approve": True})[0] == 200
    assert c.view()["call"]["stage"]["member"] == "critic"
    assert "You let Critic show the plan" in _lines(tmp_path, cid)
    assert _post("/api/voice/call", {"op": "hand", "c": cid, "hand": req["id"],
                                     "approve": True})[0] == 409
    # By voice: "not now" declines the oldest raised hand, and is no message to anyone else.
    c.offer(OPTIONS, "reviewer", "Reviewer")
    sessions = len(made)
    c.route("Not now.", spoken=True)
    assert c.view()["call"]["hands"] == [] and len(made) == sessions
    assert c.view()["call"]["stage"]["member"] == "critic"
    assert "You said not now: Reviewer does not show the options" in _lines(tmp_path, cid)
    # "Go ahead": approved; it waits for the stage (the Critic's share is on it).
    c.offer(OPTIONS, "reviewer", "Reviewer")
    c.route("Go ahead.", spoken=True)
    assert "You let Reviewer show the options" in _lines(tmp_path, cid)
    assert [q["member"] for q in c.view()["call"]["queue"]] == ["reviewer"]
    # Only a short answer counts as one.
    assert call.Call.hand_answer("Go ahead and tell me about the whole plan in detail") is None
    assert call.Call.hand_answer("Sure, show it") is True


def test_shares_wait_their_turn_in_order(tmp_path):
    speech.set_share_policy("anyone")
    cid, op, _made = _conversation(tmp_path, [[("text", "Hi.")]])
    c = _start(tmp_path, cid, op)
    for g in ("critic", "reviewer", "explainer"):
        c.invite(g)
    assert c.offer(PLAN, "haskap", "Haskap")[0] == "shown"
    assert c.offer(OPTIONS, "critic", "Critic")[0] == "queued"
    assert c.offer(PLAN, "reviewer", "Reviewer")[0] == "queued"
    assert c.offer(OPTIONS, "explainer", "Explainer")[0] == "queued"
    assert "Critic may show the options: anyone can share on this call" in _lines(tmp_path, cid)
    # A member's new share replaces its own on the stage at once.
    assert c.offer(OPTIONS, "haskap", "Haskap")[0] == "shown"
    order = []
    for _ in range(3):
        c.stop_share()
        order.append(c.view()["call"]["stage"]["member"])
    assert order == ["critic", "reviewer", "explainer"]
    # The person can always take the stage over; a member who leaves takes its waiting shares.
    c.offer(PLAN, "critic", "Critic")
    c.take_over({"kind": "plan", "title": "the plan"})
    assert c.view()["call"]["stage"]["member"] == "you"
    assert "You took over the stage from Explainer" in _lines(tmp_path, cid)
    assert [q["member"] for q in c.view()["call"]["queue"]] == ["critic"]
    c.remove("critic")
    assert c.view()["call"]["queue"] == []
    c.stop_share()
    assert c.view()["call"]["stage"] is None


def test_a_share_never_bypasses_approval(tmp_path, monkeypatch):
    from harness.ui import host_runs, plan_runs

    monkeypatch.setattr(plan_runs, "start", lambda *a: pytest.fail("a share started a run"))
    monkeypatch.setattr(host_runs, "pause", lambda *a: pytest.fail("a share paused a run"))
    speech.set_share_policy("anyone")
    cid, op, made = _conversation(tmp_path, [[
        ("call", "share_on_stage", {"what": "plan", "point_at": "1"}),
        ("call", "share_on_stage", {"what": "plan", "start_run": True}),
        ("text", "Here it is.")]])
    c = _start(tmp_path, cid, op)
    c.route("Show me.", spoken=True)
    st = c.view()["call"]["stage"]
    # What is shown is something to look at, as the chat shows it, and nothing to do.
    assert st["kind"] == "plan" and not {"action", "start_run", "run", "command"} & set(st)
    assert not _error(made[1].results[0])[0]
    c.invite("critic")
    c.offer(PLAN, "critic", "Critic")
    c.stop_share()
    c.take_over({"kind": "plan", "title": "the plan"})
    # Nothing was asked of the person and nothing started: a run still needs ask_person and
    # the person's Approve (tests/voice/test_voice_call.py).
    assert c.view()["call"]["requests"] == []
    from harness.voice import call_tools

    spec = next(s for s in call_tools.specs(c.agents.conv(cid), "Haskap")
                if s.name == "share_on_stage")
    assert "a run still starts only when the person approves it" in spec.description
