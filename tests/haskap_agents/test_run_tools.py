# tests/haskap_agents/test_run_tools.py
# Purpose: Checks Haskap during a run that lives in its conversation (harness.haskap_agents.
#   run_tools, planner), offline with the fake host sessions of test_haskap_agents: a progress
#   question is answered from the ledger given at the top of the turn (the run's state and its
#   steps); show_deliverable puts the run's deliverable on Haskap's reply (drawn in its viewer by
#   the page); propose_change makes a card the person applies (nothing in the run changes until
#   then) and refuses a step that has run, so Haskap offers a second round; tell_step gives the
#   person's note to the step; with no run, each says so.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.haskap_agents import planner
from harness.ui import run_changes
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.ui.test_entry_start import _waiting
from tests.ui.test_run_changes import _two_steps


def _started(tmp_path, folder, *turns):
    op, made = opener([[("text", "Hello")], *turns])
    view = planner.start("Check for secrets", CLAUDE, root=tmp_path, opener=op)
    planner.record_run(view["id"], {"run_id": folder.name, "at": 1.0, "task_version": 1,
                                    "folder": str(folder), "connection": CLAUDE},
                       root=tmp_path)
    return view["id"], op, made


# "How's it going?" during a run: the turn starts with the ledger, which holds the run's state
# and its steps, so Haskap answers from it.
def test_a_progress_question_is_answered_from_the_ledger(tmp_path):
    run = _waiting(tmp_path / "host-runs", "host-20261121-100000-111111")
    cid, op, made = _started(tmp_path, run, [("text", ("Well: 1 of 1 steps done, waiting for "
                                                       "you."))])
    v = planner.say(cid, "How's it going?", root=tmp_path, opener=op)
    prompt = made[0].texts[-1]
    assert "[Ledger:" in prompt and "Runs:" in prompt, prompt
    assert f"{run.name}: waiting" in prompt and "gitleaks" in prompt, prompt
    assert prompt.rstrip().endswith("How's it going?")
    assert v["messages"][-1]["text"].startswith("Well: 1 of 1 steps done")


# Show me the report: it is put on Haskap's reply (the page draws it in its viewer, with Open in
# Deliverables); a deliverable it does not have is refused.
def test_a_deliverable_is_shown_on_haskaps_reply(tmp_path):
    run = _waiting(tmp_path / "host-runs", "host-20261121-100000-222222")
    cid, op, made = _started(tmp_path, run, [("call", "show_deliverable", {"deliverable": "report"}),
                                             ("call", "show_deliverable", {"deliverable": "nothing"}),
                                             ("text", "Here it is: no secrets found.")])
    v = planner.say(cid, "Show me gitleaks' report.", root=tmp_path, opener=op)
    ok, bad = made[0].results[-2:]
    assert not ok["isError"] and "Shown beneath your reply: report" in ok["content"][0]["text"]
    assert bad["isError"]
    last = v["messages"][-1]
    assert last["who"] == "planner" and last["text"] == "Here it is: no secrets found."
    assert [(s["run_id"], s["name"], s["entry"]) for s in last["shows"]] == [
        (run.name, "report", "gitleaks")]


# Run the tests step on PC 2: a card the person applies, nothing changed until then; a step that
# has run is refused (Haskap offers a second round); a note goes to the step.
def test_a_change_is_a_card_and_a_finished_step_is_refused(tmp_path, monkeypatch):
    from harness.host import cli

    monkeypatch.setattr(cli, "machines", lambda: [{"id": "pc2", "label": "PC 2", "ready": True,
                                                    "why": ""}])
    run = _two_steps(tmp_path / "host-runs", "host-20261121-100000-333333")
    cid, op, made = _started(tmp_path, run, [
        ("call", "propose_change", {"kind": "machine", "step": "tests", "machine": "PC 2",
                                    "why": "you asked"}),
        ("call", "propose_change", {"kind": "machine", "step": "first scan", "machine": "PC 2"}),
        ("text", "“tests” hasn't started yet, so I can move it.")])
    v = planner.say(cid, "Run the tests step on PC 2 instead.", root=tmp_path, opener=op)
    good, late = made[0].results[-2:]
    assert not good["isError"], good
    assert late["isError"] and "second round" in late["content"][0]["text"]
    props = run_changes.proposals(run)
    assert [(p["kind"], p["step_name"], p["machine_name"], p["status"], p["by"]) for p in props] \
        == [("machine", "tests", "PC 2", "open", "haskap")]
    assert v["messages"][-1]["proposals"] == [{"run_id": run.name, "id": props[0]["id"]}]
    wf = json.loads((run / "host" / "workflow.json").read_text(encoding="utf-8"))
    assert all(n.get("machine") is None for n in wf["nodes"])


# With no run in the conversation, each run tool says so.
def test_without_a_run_the_tools_say_so(tmp_path):
    op, made = opener([[("call", "show_deliverable", {"deliverable": "report"}),
                        ("call", "propose_change", {"kind": "model", "step": "x", "model": "a/b"}),
                        ("call", "tell_step", {"text": "look at tests"}),
                        ("text", "No run yet.")]])
    planner.start("Hello", CLAUDE, root=tmp_path, opener=op)
    for r in made[0].results[-3:]:
        assert r["isError"] and "no run" in r["content"][0]["text"], r
