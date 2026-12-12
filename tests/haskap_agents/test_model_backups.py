# tests/haskap_agents/test_model_backups.py
# Purpose: Checks that an agent whose model fails moves to the next model on its list
#   (harness.haskap_agents.groupchat.on_backups, spread.backup): it answers from that model, the
#   failure is only a step of its turn ("Moved to another model", done, never a line in the
#   chat), its chip then shows the model that answered, and with no model left it says it could
#   not answer, as before.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import activity, conversation, groupchat, hosting, spread
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, opener
from tests.haskap_agents.test_spread import ROW, _conv, _hostable  # noqa: F401 - the fixture


def _steps(tmp_path, cid, who):
    return [a for t in activity.view(cid, tmp_path)["turns"] if t["who"] == who
            for a in t["actions"]]


def test_an_agent_whose_model_fails_answers_from_the_next_on_its_list(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    spread.save_roster("critic", [ROW["chatgpt"], ROW["claude"]])
    cid = _conv(tmp_path)
    groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    op, made = opener([[("fail", "Selected model is at capacity. Please try a different model.")]],
                      [[("call", "give_verdict", {"verdict": "agree", "summary": "Sound."}),
                        ("text", "Looks sound.")]])
    v = groupchat.mention(cid, "@critic is it sound?", root=tmp_path, opener=op)
    assert [s.kw["provider"] for s in made] == ["openai", "claude-code"]
    card = v["cards"][-1]
    assert not card.get("failed") and card["verdict"] == "agree" and card["connection"] == CLAUDE
    assert [m["text"] for m in v["messages"] if m["who"] == "guest"] == ["Looks sound."]
    assert not any("capacity" in m["text"] for m in v["messages"])
    [moved] = [a for a in _steps(tmp_path, cid, "critic") if a["kind"] == "model_switch"]
    assert moved["state"] == "done" and "capacity" in moved["target"]
    assert moved["target"].startswith(f"{spread.name_of(CHATGPT)} → {spread.name_of(CLAUDE)}")
    assert v["guests"][0]["connection"] == CLAUDE


def test_with_no_model_left_it_says_it_could_not_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE])
    cid = _conv(tmp_path)
    groupchat.invite(cid, "critic", available=[CLAUDE], root=tmp_path)
    op, made = opener([[("fail", "overloaded")]])
    v = groupchat.mention(cid, "@critic is it sound?", root=tmp_path, opener=op)
    assert len(made) == 1 and v["cards"][-1]["failed"] and "overloaded" in v["cards"][-1]["summary"]
    assert not [a for a in _steps(tmp_path, cid, "critic") if a["kind"] == "model_switch"]


# GPT Researcher's quick answer: a run that fails runs again on the Researcher's next model,
# said as a step of its turn; when every try fails the last failure is said.
def test_gpt_researchers_run_moves_to_the_next_model(tmp_path, monkeypatch):
    from harness.haskap_agents import researcher
    from harness.haskap_agents.conversation import load
    from harness.haskap_agents.planner import Planner

    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    spread.save_roster("researcher", [ROW["chatgpt"], ROW["claude"]])
    conv = load(Planner, _conv(tmp_path), tmp_path)
    ran = []

    def run(conn):
        ran.append(conn)
        if conn == CHATGPT:
            raise researcher.ResearchError("its run failed")
        return {"answer": "42"}

    with activity.turn(conv.id, tmp_path, "researcher", "Researcher"):
        assert researcher.engine_on_backups(conv, run, CHATGPT) == {"answer": "42"}
    assert ran == [CHATGPT, CLAUDE]
    [moved] = [a for a in _steps(tmp_path, conv.id, "researcher") if a["kind"] == "model_switch"]
    assert moved["state"] == "done" and "its run failed" in moved["target"]

    def never(conn):
        ran.append(conn)
        raise researcher.ResearchError(f"failed on {conn}")

    ran.clear()
    try:
        researcher.engine_on_backups(conv, never, CHATGPT)
    except researcher.ResearchError as exc:
        assert str(exc) == f"failed on {CLAUDE}"
    assert ran == [CHATGPT, CLAUDE]


# Haskap's own turn: its model fails, so the turn runs on the next model of its list (a new
# session given the conversation so far), said only as a step of its turn; a turn that already
# did something is not run again (it would do it twice); a plan at its limit is passed before
# anything is sent.
def test_haskaps_own_turn_moves_to_the_next_model(tmp_path, monkeypatch):
    from harness.haskap_agents import planner

    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    op, made = opener([[("fail", "Selected model is at capacity.")]],
                      [[("text", "Hello.")],
                       [("call", "list_entries", {"query": "x"}), ("fail", "overloaded")]])
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    assert [s.kw["provider"] for s in made] == ["claude-code", "openai"]
    assert (v["messages"][-1]["who"], v["messages"][-1]["text"]) == ("planner", "Hello.")
    assert not v.get("stop") and v["connection"] == CHATGPT
    [moved] = [a for a in _steps(tmp_path, v["id"], "haskap") if a["kind"] == "model_switch"]
    assert moved["state"] == "done" and "capacity" in moved["target"]
    # It did something, then failed: said as before, not run again.
    with pytest.raises(conversation.AgentError, match="overloaded"):
        planner.say(v["id"], "again", root=tmp_path, opener=op)
    assert len(made) == 2


def test_haskap_passes_a_plan_at_its_limit_before_sending(tmp_path, monkeypatch):
    from harness.haskap_agents import planner

    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [CLAUDE, CHATGPT])
    limited = {"route": "claude-code", "route_name": "Claude plan",
               "limit": {"limited": True, "reset_at": 1_900_000_000.0, "unknown_reset": False}}
    monkeypatch.setattr(hosting, "limit_now", lambda ref: limited if ref == CLAUDE else None)
    op, made = opener([[("text", "Hi from the backup.")]])
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    assert [s.kw["provider"] for s in made] == ["openai"]
    assert v["messages"][-1]["text"] == "Hi from the backup." and v["connection"] == CHATGPT
