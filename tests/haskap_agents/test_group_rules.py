# tests/haskap_agents/test_group_rules.py
# Purpose: The group chat's own rules (harness/platform/shared/native/src/haskap_agents/group_round.rs, group_said.rs): who
#   writes at once, what landed after a turn of Haskap's, whom Haskap asked, what an agent's turn is kept as, and that
#   text no model may have (half an emoji, no text at all) is read as any other.
# Used by: pytest.

from __future__ import annotations

import json

from harness.haskap_agents import groupchat
from harness.platform import native

ROUND = native.part("group_round")
SAID = native.part("group_said")
HALF = "\ud83d"


def test_a_wave_has_each_agent_once_and_keeps_to_the_cap():
    queue = [("a", ""), ("b", "msg:1"), ("a", "msg:2"), ("c", "msg:1"), ("d", "agent:1:d")]
    assert ROUND.wave(queue, 0, 2, False) == ([("a", ""), ("b", "msg:1"), ("d", "agent:1:d")], [("a", "msg:2")])
    assert [a for a, _ in ROUND.wave(queue, 2, 2, False)[0]] == ["d"]
    assert [a for a, _ in ROUND.wave(queue, 2, 2, True)[0]] == ["a", "b", "c", "d"]


def test_what_landed_is_the_message_the_reply_and_the_steps_that_changed():
    doc = {"task": {"version": 1}, "plan": [{"n": 1, "entry": "a", "does": "build"}, {"n": 2, "entry": "b", "does": "check"}],
           "messages": [{"who": "person", "text": "go", "at": 5.0}, {"who": "planner", "text": "Done " + HALF, "at": 6.5}]}
    before = ROUND.plan_before(doc)
    doc["task"]["version"], doc["plan"][1] = 2, {"n": 2, "entry": "b", "does": "review"}
    got = ROUND.landed(doc, "go", 5.0, before)
    assert [(k, w, mine) for k, _, w, _, mine in got] == [
        ("msg:5.0", "go", True), ("msg:6.5", "Haskap said: Done " + HALF, False),
        ("plan:v2", "Haskap changed the plan: step 2 (b): review", False)]
    # Nothing of Haskap's since, and no newer plan: the message alone.
    assert [k for k, *_ in ROUND.landed(doc, "go", 7.0, ROUND.plan_before(doc))] == ["msg:7.0"]


def test_haskap_asks_those_it_invited_and_named_once():
    doc = {"guests": [{"id": "critic", "name": "Critic"}, {"id": "reviewer", "name": "Reviewer"}],
           "invites": [{"guest": "critic", "why": "Check it."}],
           "messages": [{"who": "person", "text": "x"}, {"who": "planner", "text": "@reviewer and @critic, is it enough?"}]}
    assert ROUND.haskap_asked(doc) == [("critic", "Check it."), ("reviewer", "@reviewer and @critic, is it enough?")]
    assert doc["invites"] == [] and ROUND.haskap_asked(doc) == []


def test_the_card_of_a_turn_that_ended():
    def card(r, verdict=None, own=False, may_pass=False):
        return SAID.card_of({"task": {"version": 3}}, ("critic", "Critic", own), r, {"connection": "codex/x", "family": "f"},
                            verdict or {}, may_pass, ("id1", 1.5, "well?"))

    out, said = card({"status": "completed", "text": " Fine. "}, {"verdict": "agree", "summary": "S", "points": ["p"]})
    assert said == "Fine." and out == {"guest": "critic", "name": "Critic", "at": 1.5, "verdict": "agree", "summary": "S",
                                       "points": ["p"], "id": "id1", "connection": "codex/x", "family": "f",
                                       "cross_family": False, "task_version": 3, "asked": "well?"}
    # One that wrote nothing after its verdict says its card's words.
    assert card({"status": "completed", "text": ""}, {"verdict": "agree", "summary": "S", "points": ["p"]})[1] == "S\n- p"
    # One that may stay quiet, and does; asked by name, the same word is its answer.
    assert card({"status": "completed", "text": "*PASS*."}, may_pass=True)[0] is None
    assert card({"status": "completed", "text": "PASS"}, own=True)[0]["summary"] == "PASS"
    # What a session answers when it broke, of any kind, is said and never fails the chat.
    for r, why in ((None, "no detail"), ("odd", "no detail"), ({"status": "failed", "failure": "down " + HALF}, "down " + HALF),
                   ({"status": "failed", "failure": {"message": "m"}}, "m")):
        out, _ = card(r)
        assert out["failed"] and out["summary"] == f"The Critic could not answer: {why}", out


def test_a_reply_that_is_pass_is_never_shown_as_it_is_written():
    shown = []
    w = groupchat._Unpassed(shown.append)
    for text in ("", "P", "pas", "PASS", "PASS.", "Past", "Past " + HALF):
        w(text)
    assert shown == ["Past", "Past " + HALF]


# A step of a run is told once, whatever else its record holds; a record that is broken tells none and fails nothing.
def test_the_steps_of_a_run_that_finished(tmp_path):
    run = tmp_path / "run-1"
    run.mkdir()
    rows = [{"event": "adapter_finished", "state": "s2-superpowers", "entry_id": "superpowers", "status": "ok"},
            {"event": "adapter_started", "state": "s3-x"}, {"event": "adapter_finished", "node": "check", "status": None}]
    log = run / "audit.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"event": "adapter_finished", "state": "s4')
    doc = {"plan": [{"n": 2, "does": "build it"}], "floor": {"steps_seen": ["step:run-1:check"]}}
    assert ROUND.new_steps(doc, run, lambda e: e.title()) == [
        ("step:run-1:s2-superpowers", "Superpowers finished step 2 (ok): build it")]
    assert [s["node"] for s in groupchat.finished_steps(str(run))] == ["s2-superpowers", "check"]
    log.write_text(json.dumps(rows[0]) + "\nnot a row\n")
    assert groupchat.finished_steps(run) == [] == groupchat.finished_steps(tmp_path / "none")
