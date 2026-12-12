# tests/haskap_agents/test_acting.py
# Purpose: Checks each agent's Acts on its own pill (harness.haskap_agents.acting): off by default,
#   an agent something landed in the area of asks the person first ("Critic has something to
#   add") instead of joining in, and speaks only on Let it speak; Haskap asks before it replies to
#   the agents' points; an agent the person @mentions always answers; Not now leaves it; an
#   answered question cannot be answered again; the pills and the button for all are saved.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import acting, conversation, groupchat, planner
from tests.haskap_agents.test_group_floor import (
    BOTH,
    _claim,
    _haskap,
    _said,
    _world,
    claim,
    quiet,  # noqa: F401 - the fixture
    verdict,
)


def _asks(tmp_path, cid):
    return [m["asks"] for m in planner.get(cid, root=tmp_path)["messages"] if m.get("asks")]


def test_off_an_agent_asks_first_and_haskap_too(tmp_path):
    cid, op, made = _world(tmp_path, [[claim("the API"), verdict(), ("text", "Signature is fine.")]],
                           [[verdict("concerns", "Two callers seek."), ("text", "Callers seek.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    _claim(tmp_path, cid, "critic", "Critic", "failure modes")
    groupchat.post(cid, "@reviewer is streaming safe, or are there failure modes?",
                   root=tmp_path, opener=op)
    said = [t for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    # The Reviewer was asked by name, so it answered; the Critic asked first; Haskap did not
    # reply to the Reviewer before the person let it.
    assert said[-1] == "Signature is fine." and "Callers seek." not in said
    critic, haskap = _asks(tmp_path, cid)
    assert (critic["kind"], critic["agent"], critic["answer"]) == ("guest", "critic", None)
    assert (haskap["kind"], haskap["names"], haskap["answer"]) == ("haskap", ["Reviewer"], None)
    # Let it speak: the Critic answers the message it asked about; then Haskap asks again before
    # replying to its concerns.
    groupchat.allow(cid, critic["id"], True, root=tmp_path, opener=op)
    said = [t for w, t in _said(tmp_path, cid) if w == "guest"]
    assert said[-1] == "Callers seek."
    asks = _asks(tmp_path, cid)
    assert asks[0]["answer"] == "yes" and asks[-1]["kind"] == "haskap" and asks[-1]["names"] == ["Critic"]
    with pytest.raises(conversation.AgentError, match="answered already"):
        groupchat.allow(cid, critic["id"], True, root=tmp_path, opener=op)
    # Not now: Haskap does not reply; Let Haskap reply: it does.
    groupchat.allow(cid, asks[1]["id"], False, root=tmp_path, opener=op)
    _haskap(made, "Noted the Critic's point.")
    groupchat.allow(cid, asks[-1]["id"], True, root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-1] == ("planner", "Noted the Critic's point.")
    assert [a["answer"] for a in _asks(tmp_path, cid)] == ["yes", "no", "yes"]


def test_the_levels_are_saved_and_ask_first_by_default():
    assert acting.level("critic") == "ask" and acting.level("haskap") == "ask"
    acting.set_level("critic", "team")
    assert acting.team("critic") and acting.on("critic") and not acting.on("reviewer")
    for bad in (("nobody-here", "join"), ("critic", "loud"), ("haskap", "team")):
        with pytest.raises(ValueError):
            acting.set_level(*bad)
    got = acting.set_all("team")["agents"]
    assert got["haskap"] == "join" and got["critic"] == "team"
    assert set(acting.set_all("ask")["agents"].values()) == {"ask"}


# Works with others: an agent that @mentions another has it answer (past the cap of replies, as
# it was asked by name), and its @you reaches the person as a "needs you" notification.
def test_working_with_others_an_agent_asks_another_and_you(tmp_path):
    from harness.runtime import notifications

    cid, op, made = _world(
        tmp_path,
        [[claim("failure modes"), verdict("concerns", "Streams may drop."),
          ("text", "@reviewer, check whether the API retries. @you decide on retries.")]],
        [[claim("the API"), verdict(), ("text", "It retries twice.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    acting.set_level("critic", "team")
    acting.set_level("haskap", "join")
    _haskap(made, "Noted.")
    groupchat.post(cid, "@critic what can go wrong?", root=tmp_path, opener=op)
    said = [(w, t) for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-3:] == [("guest", "@reviewer, check whether the API retries. @you decide on retries."),
                         ("guest", "It retries twice."), ("planner", "Noted.")]
    [need] = [i for i in notifications.view()["items"] if i["title"] == "Critic needs you"]
    assert need["kind"] == "needs" and need["open"] == {"kind": "planner", "id": cid}
    assert "decide on retries" in need["words"] and "@you" not in need["words"]


# Works with others: two agents go back and forth, each asking the other by name, and one asked
# again answers again (it spoke already), up to groupchat.TEAM_ASKS in the round.
def test_working_with_others_agents_go_back_and_forth(tmp_path):
    cid, op, made = _world(
        tmp_path,
        [[verdict("concerns", "Streams may drop."), ("text", "@reviewer, does the API retry?")]],
        [[verdict(), ("text", "Twice. @critic, is twice enough?")]],
        [[verdict(), ("text", "Twice is enough.")]])
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    acting.set_all("team")
    _haskap(made, "Noted.")
    groupchat.post(cid, "@critic what can go wrong?", root=tmp_path, opener=op)
    said = [t for w, t in _said(tmp_path, cid) if w in ("guest", "planner")]
    assert said[-4:] == ["@reviewer, does the API retry?", "Twice. @critic, is twice enough?",
                         "Twice is enough.", "Noted."]


# Agents named together write at once (groupchat.PARALLEL as shipped): neither waits for the
# other, each reply lands as soon as it is done (the faster first, though named second), and
# Haskap replies once both are in.
@pytest.mark.agents_at_once
def test_agents_named_together_write_at_once_and_land_as_each_is_done(tmp_path):
    import threading
    import time

    cid, op, made = _world(tmp_path)
    groupchat.invite(cid, "critic", available=BOTH, root=tmp_path)
    groupchat.invite(cid, "reviewer", available=BOTH, root=tmp_path)
    acting.set_level("haskap", "join")
    _haskap(made, "Noted both.")
    together = threading.Barrier(2, timeout=10)
    opened: list = []

    class Session:
        def __init__(self, kw):
            self.kw, self.n = kw, len(opened)
            opened.append(self)

        def turn(self, **kw):
            together.wait()             # each waits for the other: they write at once
            if self.n == 0:
                time.sleep(0.3)         # the first one opened is the slower
            return {"status": "completed", "text": "slow" if self.n == 0 else "fast",
                    "requests": 1}

        def close(self):
            pass

    def guests(**kw):
        if "# Haskap" in kw["instructions"]:
            return op(**kw)
        return Session(kw), {}

    groupchat.post(cid, "@critic @reviewer what do you both think?", root=tmp_path,
                   opener=guests)
    msgs = planner.get(cid, root=tmp_path)["messages"]
    said = [(m["who"], m["text"], m.get("guest")) for m in msgs if m["who"] in ("guest", "planner")]
    assert [(w, t) for w, t, _ in said[-3:]] == [("guest", "fast"), ("guest", "slow"),
                                                 ("planner", "Noted both.")]
    assert {g for _, _, g in said[-3:-1]} == {"critic", "reviewer"}
    assert len(opened) == 2
