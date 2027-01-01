# tests/host/test_host_graph.py
# Purpose: Checks the LangGraph host (harness.host.graph) offline, with stand-in entries
#   (tests/host/host_world.py) and everything else real: a linear flow of an entry, a host
#   agent's turn and Haskap's check; a branch on a node's outcome; a bounded loop that ends
#   unmet when its edge is used up, and the run-wide step bound; a person's decision
#   (a LangGraph interrupt) answered by a resume in a new Host from the checkpoint file; an
#   owner's pause and a crash, both resumed without running finished nodes again (from
#   LangGraph's checkpoint, or the journal); budget refusals that pause the run before the
#   step (resumed once the allowance is raised: tests/host/test_host_checks.py); and strict
#   audit events throughout.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from harness.host import graph
from harness.host import workflow as hw
from harness.record import events
from harness.runtime import pause_request
from tests.host.host_world import FIXED, REVIEWER, TEST_COMMAND, TEST_ID, World, act


def _wf(nodes, edges, start=None, **kw) -> dict:
    return {"format": hw.FORMAT, "name": "test", "start": start or nodes[0]["id"],
            "nodes": nodes, "edges": edges, **kw}


RESEARCH = {"id": "research", "type": "entry", "entry": "researcher", "entry_point": "report",
            "task": "Find out how the app greets."}
CODE = {"id": "code", "type": "agent", "agent": "claude-code", "task": "Make it greet twice.",
        "inputs": ["research"]}
CHECK = {"id": "check", "type": "check", "of": ["research", "code"], "kinds": ["files"]}


def _report(_n):
    return act(outputs={"report": ("report", "report.md", "# Findings\nIt prints hello.\n")})


def _change(_n):
    return act(workspace={"app.py": "print('hello')\nprint('hello')\n"})


def test_a_linear_flow_runs_each_node_under_the_runs_controls(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"researcher": _report, "claude-code": lambda n: act(workspace={"app.py": FIXED})}
    data = _wf([RESEARCH, CODE, CHECK],
               [{"from": "research", "to": "code"}, {"from": "code", "to": "check"},
                {"from": "check", "to": "end", "when": ["passed"]},
                {"from": "check", "to": "stuck"}], )
    data["nodes"].append({"id": "stuck", "type": "end", "outcome": "external_blocker"})
    status = w.host(data, tests=TEST_COMMAND, reviewers=(REVIEWER,),
                    fail_to_pass=(TEST_ID,)).start()
    assert status["status"] == "ended" and status["outcome"] == "completed", status
    assert status["trail"] == ["research", "code", "check"]
    # The research ran in a folder of its own; the host agent in the run's working copy,
    # given the research's report in its task.
    research, code = w.calls[:2]
    assert research["workspace"] != w.workspace and code["workspace"] == w.workspace
    assert "It prints hello." in code["task"] and "Make it greet twice." in code["task"]
    # Each was a call admitted on the run's ledger, and settled.
    assert research["call_id"].startswith("entry-researcher-")
    assert not w.ledger.holds
    # Strict events: host_started, then per node its adapter events and host_step, then
    # host_ended; every one reads back.
    evs = w.events()
    names = [type(e).__name__ for e in evs]
    assert names[0] == "HostStarted" and names[-1] == "HostEnded"
    # (the third: the check's independent reviewer, a host-agent turn of its own)
    assert names.count("AdapterStarted") == 3 and names.count("AdapterFinished") == 3
    assert w.steps() == ["research", "code", "check"]
    check = next(e for e in evs if isinstance(e, events.HostStep) and e.node == "check")
    assert check.outcome == "passed" and "1 changed file" in check.detail
    assert "required_check:tests passed" in check.detail
    changes = json.loads((w.run_dir / "host" / graph.CHANGES).read_text(encoding="utf-8"))
    assert changes["changed"] == ["app.py"]
    assert (w.run_dir / "host" / graph.CHECKPOINT).is_file()


def test_a_branch_follows_the_nodes_outcome(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"claude-code": lambda n: act(status="failed", note="it gave up")}
    data = _wf([{**CODE, "inputs": []},
                {"id": "fix", "type": "entry", "entry": "coder", "entry_point": "solve"},
                {"id": "blocked", "type": "end", "outcome": "external_blocker",
                 "detail": "the coder failed too"}],
               [{"from": "code", "to": "end", "when": ["completed"]},
                {"from": "code", "to": "fix", "when": ["failed", "stopped"]},
                {"from": "fix", "to": "end", "when": ["completed"]},
                {"from": "fix", "to": "blocked"}])
    status = w.host(data).start()
    assert status["outcome"] == "completed" and status["trail"] == ["code", "fix"]
    w2 = World(tmp_path / "b", monkeypatch)
    w2.script = {"claude-code": lambda n: act(status="failed"),
                 "coder": lambda n: act(status="failed")}
    status = w2.host(data).start()
    assert status["outcome"] == "external_blocker"
    assert status["detail"] == "the coder failed too" and status["node"] == "blocked"


def _review_loop(max_back: int, verdicts: list[str]) -> tuple[dict, dict]:
    script = {"claude-code": lambda n: act(workspace={"app.py": f"print({n})\n"},
                                           verdict="" if n % 2 == 0 else verdicts[n // 2])}
    review = {"id": "review", "type": "agent", "agent": "claude-code",
              "task": "Review it.", "verdict_file": hw.VERDICT_FILE}
    data = _wf([{**CODE, "inputs": []}, review,
                {"id": "unmet", "type": "end", "outcome": "target_unmet"}],
               [{"from": "code", "to": "review"},
                {"from": "review", "to": "end", "when": ["accept"]},
                {"from": "review", "to": "code", "when": ["revise"], "max": max_back},
                {"from": "review", "to": "unmet"}])
    return data, script


def test_a_bounded_loop_goes_back_until_accepted(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    data, w.script = _review_loop(2, ["revise", "accept"])
    status = w.host(data).start()
    assert status["outcome"] == "completed"
    assert status["trail"] == ["code", "review", "code", "review"]
    # The verdict file is read and removed, never left in the change.
    assert not (w.workspace / hw.VERDICT_FILE).exists()


def test_a_used_up_loop_edge_ends_unmet_and_the_step_bound_holds(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    data, w.script = _review_loop(2, ["revise"] * 5)
    status = w.host(data).start()
    assert status["outcome"] == "target_unmet" and status["node"] == "unmet"
    assert w.ran("claude-code") == 6     # three turns of work, three reviews
    w2 = World(tmp_path / "b", monkeypatch)
    data, w2.script = _review_loop(10, ["revise"] * 10)
    data["max_steps"] = 5
    status = w2.host(data).start()
    assert status["outcome"] == "resources_exhausted"
    assert "bound of 5 node runs" in status["detail"]
    assert w2.ran("claude-code") == 5


def test_a_loop_without_a_bounded_edge_is_refused():
    data = _wf([{**CODE, "inputs": []}, {"id": "again", "type": "check", "of": ["code"]}],
               [{"from": "code", "to": "again"},
                {"from": "again", "to": "code", "when": ["failed"]},
                {"from": "again", "to": "end"}])
    with pytest.raises(hw.HostWorkflowError, match="no bounded edge"):
        hw.parse(data)
    data["edges"][1]["max"] = 2
    hw.parse(data)


def _approval() -> dict:
    return _wf([{**CODE, "inputs": []},
                {"id": "approve", "type": "person", "question": "Ship it?", "of": ["code"]},
                {"id": "rejected", "type": "end", "outcome": "external_blocker"}],
               [{"from": "code", "to": "approve"},
                {"from": "approve", "to": "end", "when": ["accept"]},
                {"from": "approve", "to": "code", "when": ["revise"], "max": 1},
                {"from": "approve", "to": "rejected"}])


def test_a_person_step_waits_and_a_new_host_resumes_it_from_the_checkpoint(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"claude-code": _change}
    status = w.host(_approval()).start()
    assert status["status"] == "waiting" and status["node"] == "approve"
    assert status["question"] == "Ship it?" and status["shown"][0]["node"] == "code"
    paused = [e for e in w.events() if isinstance(e, events.HostPaused)]
    assert paused[-1].reason == "person" and paused[-1].node == "approve"
    # A resume without a decision is refused; nothing runs.
    host = w.host(_approval())
    with pytest.raises(graph.HostError, match="decision"):
        host.resume(None)
    # Revise once: the work runs again, then waits again; approve ends it. Each resume is a
    # new Host reading the checkpoint file, as a new process would.
    status = w.host(_approval()).resume({"decision": "revise", "note": "twice, please"})
    assert status["status"] == "waiting" and w.ran("claude-code") == 2
    status = w.host(_approval()).resume({"decision": "approve"})
    assert status["outcome"] == "completed"
    assert status["trail"] == ["code", "approve", "code", "approve"]
    with pytest.raises(graph.HostError, match="ended"):
        w.host(_approval()).resume(None)


def test_an_unreadable_decision_never_counts_as_approval(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    host = w.host(_approval())
    host.start()
    # The graph is resumed directly with a decision the CLI would refuse.
    from langgraph.types import Command

    list(host.graph.stream(Command(resume={"decision": "yes!"}), host.config,
                           durability="sync"))
    res = host.results()["approve"]
    assert res["decision"] == "reject" and res["outcome"] == "reject"


def test_an_owner_pause_stops_between_nodes_and_resume_runs_only_whats_left(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report, "claude-code": _change}
    data = _wf([RESEARCH, CODE], [{"from": "research", "to": "code"},
                                  {"from": "code", "to": "end"}])
    pause_request.request_pause(w.run_dir)
    status = w.host(data).start()
    assert status["status"] == "paused" and status["node"] == "code"
    assert w.ran("researcher") == 1 and w.ran("claude-code") == 0
    assert (w.run_dir / "pause.json.taken").exists()
    status = w.host(data).resume()
    assert status["outcome"] == "completed"
    assert w.ran("researcher") == 1 and w.ran("claude-code") == 1
    assert [e.resumed for e in w.events() if isinstance(e, events.HostStarted)] == [False, True]


def test_a_crash_resumes_from_the_last_finished_node(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report, "claude-code": _change}
    data = _wf([RESEARCH, CODE], [{"from": "research", "to": "code"},
                                  {"from": "code", "to": "end"}])
    w.crash["claude-code"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        w.host(data).start()
    status = w.host(data).resume()
    assert status["outcome"] == "completed"
    assert w.ran("researcher") == 1 and w.ran("claude-code") == 1


def test_an_entry_that_finished_before_a_crash_is_taken_up_from_the_journal(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report, "claude-code": _change}
    data = _wf([RESEARCH, CODE], [{"from": "research", "to": "code"},
                                  {"from": "code", "to": "end"}])
    crashed = []

    # The process dies after the research entry finished, before LangGraph kept its writes.
    def record(e):
        if isinstance(e, events.HostStep) and e.node == "research" and not crashed:
            crashed.append(e)
            raise KeyboardInterrupt
        w.audit.record(e)

    with pytest.raises(KeyboardInterrupt):
        w.host(data, record=record).start()
    status = w.host(data).resume()
    assert status["outcome"] == "completed"
    assert w.ran("researcher") == 1, "a finished entry is never run again"
    steps = [e for e in w.events() if isinstance(e, events.HostStep)]
    assert steps[0].node == "research" and steps[0].taken_up is True


# A refused start that names where the run's project may have been says so in the step's record, apart from its words.
def test_a_refused_start_notes_where_its_project_was(tmp_path, monkeypatch):
    from harness.entries.refusals import EntryRefused

    for place in ("/was/app", ""):
        home = tmp_path / (place.strip("/").replace("/", "-") or "none")
        home.mkdir()
        w = World(home, monkeypatch)
        why = EntryRefused("Haskap has earlier runs on a project in {place}", place="/was/app")
        why.moved_from = place
        w.crash = {"researcher": why}
        w.host(_wf([RESEARCH, CODE], [{"from": "research", "to": "code"}, {"from": "code", "to": "end"}])).start()
        step = next(e for e in w.events() if isinstance(e, events.HostStep))
        assert step.moved_from == place and "/was/app" in step.detail


def test_a_budget_refusal_pauses_the_run_and_starts_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, ceiling=0.000001)
    w.script = {"researcher": _report}
    data = _wf([RESEARCH, CODE], [{"from": "research", "to": "code"},
                                  {"from": "code", "to": "end"}])
    status = w.host(data).start()
    assert status["status"] == "paused" and status["reason"] == "budget"
    assert status["node"] == "research" and "cannot start" in status["detail"]
    assert w.calls == [] and w.ledger.refusals


def test_spend_at_the_ceiling_pauses_before_the_next_entry(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, ceiling=1.0)
    w.script = {"researcher": _report, "claude-code": _change}
    w.cost = 1.0
    data = _wf([RESEARCH, CODE], [{"from": "research", "to": "code"},
                                  {"from": "code", "to": "end"}])
    status = w.host(data).start()
    assert status["status"] == "paused" and status["reason"] == "budget"
    assert status["node"] == "code"
    assert w.ran("researcher") == 1 and w.ran("claude-code") == 0
    assert json.loads((w.run_dir / "host" / "ledger.json").read_text(encoding="utf-8"))["usd"] == 1.0


def test_a_check_fails_an_output_changed_after_it_was_made(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": _report}
    data = _wf([RESEARCH, {"id": "check", "type": "check", "of": ["research"]},
                {"id": "bad", "type": "end", "outcome": "external_blocker"}],
               [{"from": "research", "to": "check"},
                {"from": "check", "to": "end", "when": ["passed"]},
                {"from": "check", "to": "bad"}])
    host = w.host(data)
    pause_request.request_pause(w.run_dir)
    host.start()
    out = host.results()["research"]["outputs"][0]
    (w.run_dir / out["path"]).write_text("changed", encoding="utf-8")
    status = w.host(data).resume()
    assert status["outcome"] == "external_blocker"
    assert "changed after it was made" in w.host(data).results()["check"]["detail"]


def test_a_host_agent_node_needs_a_host_agent(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    data = _wf([{"id": "code", "type": "agent", "agent": "coder"}],
               [{"from": "code", "to": "end", "when": ["completed"]}])
    status = w.host(data).start()
    assert status["outcome"] == "external_blocker" and w.calls == []
    assert "not a host agent" in w.host(data).results()["code"]["detail"]


def test_a_failed_step_the_flow_goes_on_from_unconditionally_ends_the_run_failed(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"claude-code": lambda n: act(status="failed", note="it gave up")}
    data = _wf([{**CODE, "inputs": []}], [{"from": "code", "to": "end"}])
    status = w.host(data).start()
    assert status["status"] == "ended" and status["outcome"] == "external_blocker", status
    assert status["node"] == "code" and "code failed" in status["detail"]
    # An edge that names the failure handles it: the run goes on as the workflow says.
    w2 = World(tmp_path / "b", monkeypatch)
    w2.script = {"claude-code": lambda n: act(status="failed")}
    data = _wf([{**CODE, "inputs": []}], [{"from": "code", "to": "end", "when": ["failed"]}])
    assert w2.host(data).start()["outcome"] == "completed"


# A step that says nothing hands its entry's summary on only where the entry needs a task: a
# program that reads its settings from the task (auto-editor) refused the summary as one.
def test_a_step_with_no_words_gives_no_summary_where_the_task_is_optional():
    from harness.entries import registry

    m = registry.get("auto-editor").manifest
    assert graph._said_for(m, m.entry_points[0]) == ""
    m = registry.get("claude-code").manifest
    assert graph._said_for(m, m.entry_points[0]) == m.summary


# An entry that tests its own attempts before it keeps one (Bernstein, Gas City) is given the run's
# test command; the others are not.
def test_a_step_that_tests_its_attempts_is_given_the_runs_test_command(tmp_path):
    run = SimpleNamespace(tests=TEST_COMMAND)
    tests = SimpleNamespace(name="tests", kind="task", required=False)
    task = SimpleNamespace(name="task", kind="task", required=True)
    got = graph._tests_input(run, SimpleNamespace(inputs=(task, tests)), tmp_path)
    assert got["tests"].read_text(encoding="utf-8").strip() == TEST_COMMAND
    assert graph._tests_input(run, SimpleNamespace(inputs=(task,)), tmp_path) == {}
    run.tests = ""
    assert graph._tests_input(run, SimpleNamespace(inputs=(tests,)), tmp_path) == {}


# A verdict is read, and removed, only where the reviewing turn's working copy really holds it: a link at the file or
# at a folder on the way leads neither to a file of the person's.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' jail makes no links")
def test_a_verdict_is_not_read_through_a_link(tmp_path):
    ws, away = tmp_path / "ws", tmp_path / "away"
    (ws / "own").mkdir(parents=True)
    away.mkdir()
    said = json.dumps({"verdict": "accept", "note": "private"})
    for at in (ws / "own" / "v.json", away / "v.json"):
        at.write_text(said, encoding="utf-8")
    (ws / "led").symlink_to(away)
    (ws / "v.json").symlink_to(away / "v.json")
    for name in ("led/v.json", "v.json", "../away/v.json", str(away / "v.json"), "none.json", "own"):
        assert graph._verdict(ws, name) == ("cannot_verify", f"it wrote no {name}")
    assert (away / "v.json").read_text(encoding="utf-8") == said
    assert graph._verdict(ws, "own/v.json") == ("accept", "private") and not (ws / "own" / "v.json").exists()
