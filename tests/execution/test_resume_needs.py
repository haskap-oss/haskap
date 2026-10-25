# tests/execution/test_resume_needs.py
# Purpose: Checks which agents a resume needs a usable connection for
#   (harness.record.resume_needs), on synthetic records with no run, model or provider.
# Used by: pytest (scripts/run_tests.py collects it).
# An agent is not needed only when its role runs once before the rounds, every call it
# finished is taken up (resume-preview's verdicts), none of its calls is asked again or
# continued, and, for the test engineer, no later round can ask it to correct its tests.
# Anything that cannot be told needs its connection. The end-to-end behaviour is in
# tests/execution/test_resume_settled_agents_run.py.

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.record import resume_needs
from harness.workflow.definition import Problem

PARAMS = {"max_rounds": 2, "agents": {
    "research": {"profile": "lead-researcher", "parent": None,
                 "chain": [{"route": "chatgpt", "model": "openai/gpt-6.1-sol"}]},
    "research--helper": {"profile": "research-helper", "parent": "research",
                         "chain": [{"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}]},
    "test-engineer": {"profile": "test-engineer", "parent": None,
                      "chain": [{"route": "chatgpt", "model": "openai/gpt-6.1-sol"}]},
    "builder-a": {"profile": "builder", "parent": None,
                  "chain": [{"route": "claude-code", "model": "anthropic/claude-sonnet-5-5"}]}}}
ROLES = {"research": "rnd_compare", "test-engineer": "test_engineer", "builder-a": "builder"}


# Autouse: makes v4.slots_of return one slot per ROLES entry (id, role, title-cased label).
@pytest.fixture(autouse=True)
def _slots(monkeypatch):
    from harness.workflow import v4

    monkeypatch.setattr(v4, "slots_of", lambda params: [SimpleNamespace(id=k, role=v, label=k.title())
                                                        for k, v in ROLES.items()])


# Writes tmp_path/run-x/audit.jsonl with the research and test engineer plan calls, a builder
# call in each round up to last_round, and with `repaired` an acceptance_tests_repaired.
# Returns: the run directory.
def _run(tmp_path: Path, last_round: int, *, repaired: bool = False) -> Path:
    run = tmp_path / "run-x"
    run.mkdir(parents=True)
    rows = [{"event": "plan_call", "conversation_id": "c-r", "agent_id": "research", "role": "rnd_compare"},
            {"event": "plan_call", "conversation_id": "c-t", "agent_id": "test-engineer",
             "role": "test_engineer"}]
    for r in range(1, last_round + 1):
        rows += [{"event": "round_start", "round": r},
                 {"event": "plan_call", "conversation_id": f"c-b{r}", "agent_id": "builder-a",
                  "role": "builder", "round": r}]
    if repaired:
        rows.append({"event": "acceptance_tests_repaired", "round": 2})
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    return run


# Builds a resume-preview report whose finished calls (research, test engineer, round 1
# builder) are all take_up; `finished` and `calls` replace those parts.
def _report(**over) -> dict:
    finished = [{"role": "rnd_compare", "round": None, "conversation_id": "c-r", "verdict": "take_up"},
                {"role": "test_engineer", "round": None, "conversation_id": "c-t", "verdict": "take_up"},
                {"role": "builder", "round": 1, "conversation_id": "c-b1", "verdict": "take_up"}]
    return {"finished": over.get("finished", finished), "calls": over.get("calls", [])}


# Agents that work before the rounds with every call taken up are settled; the builder, working
# in the rounds, is needed, and a helper is not listed on its own.
def test_agents_whose_calls_are_all_taken_up_need_no_connection(tmp_path):
    needs = resume_needs.of_report(_run(tmp_path, 2), _report(), PARAMS)
    assert set(needs["settled"]) == {"research", "test-engineer"}
    # The builder works in the rounds; a helper is its lead's.
    assert set(needs["needed"]) == {"builder-a"}


# A test engineer is needed while a later round may still ask it to correct its tests, unless
# it already made that correction.
def test_a_test_engineer_a_later_round_may_ask_to_correct_its_tests_is_needed(tmp_path):
    needs = resume_needs.of_report(_run(tmp_path / "a", 1), _report(), PARAMS)
    assert "test-engineer" in needs["needed"] and "research" in needs["settled"]
    # Unless it already made that one correction.
    needs = resume_needs.of_report(_run(tmp_path / "b", 1, repaired=True), _report(), PARAMS)
    assert "test-engineer" in needs["settled"]


# An agent with a call asked again, continued after take-up, left unfinished, or never
# finished is needed.
@pytest.mark.parametrize("change", ["asked_again", "continued", "unfinished", "none_finished"])
def test_an_agent_that_may_make_a_request_is_needed(tmp_path, change):
    rep = _report()
    if change == "asked_again":
        rep["finished"][1]["verdict"] = "ask_again"
    elif change == "continued":
        rep["calls"] = [{"role": "rnd_compare", "conversation_id": "c-r",
                         "action": "take_up_then_continue"}]
    elif change == "unfinished":
        rep["calls"] = [{"role": "test_engineer", "conversation_id": "c-t2", "action": "ask_again"}]
    else:
        rep["finished"] = [r for r in rep["finished"] if r["role"] != "test_engineer"]
    needs = resume_needs.of_report(_run(tmp_path, 2), rep, PARAMS)
    who = "research" if change == "continued" else "test-engineer"
    assert who in needs["needed"] and who not in needs["settled"]


# A preview that failed or lacks the finished calls' verdicts settles no agent.
def test_what_cannot_be_told_needs_every_connection(tmp_path):
    needs = resume_needs.of_report(_run(tmp_path, 2), {"error": "no"}, PARAMS)
    assert needs["settled"] == {}
    # A preview without the finished calls' verdicts.
    needs = resume_needs.of_report(_run(tmp_path / "b", 2), {"calls": []}, PARAMS)
    assert needs["settled"] == {}


# without_settled drops only the settled agents' chain problems, and with_helpers adds a lead's
# helpers.
def test_only_the_settled_agents_problems_are_set_aside():
    ps = [Problem("parameters.agents.test-engineer.chain", "Test engineer cannot start: limit"),
          Problem("parameters.agents.builder-a.chain", "Builder cannot start: limit"),
          Problem("parameters.allowance_approved", "Set the API spending limit")]
    left = resume_needs.without_settled(ps, {"test-engineer": "taken up"})
    assert [p.path for p in left] == ["parameters.agents.builder-a.chain",
                                      "parameters.allowance_approved"]
    assert resume_needs.without_settled(ps, {}) == ps
    assert resume_needs.with_helpers(PARAMS, {"research"}) == {"research", "research--helper"}
