# tests/ui/test_run_changes.py
# Purpose: Checks changes to a run's plan while it runs (harness.ui.run_changes) through the UI
#   server's routes (POST /api/entry-runs/<id>/propose and .../proposal, harness.ui.host_runs):
#   moving a step that has not run to another machine and giving it another model are proposed,
#   then applied only to the run's saved workflow, only while it is not running; a step that has
#   run cannot change (a second round is offered instead); Not now changes nothing; an applied
#   change is a decision in the plan's conversation's ledger. Also what the run's view now says
#   for the conversation's strip and question panel: the steps the person counts and where the
#   run is among them (flow, progress), each time they asked for changes (rounds), and who asks
#   a question and for which step (asking).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

from harness.ui import run_changes
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import ready  # noqa: F401 - the fixture

LEAKS = "gitleaks"
TASK = {"title": "Look for secrets", "goal": "No secret in the project", "done_when": [],
        "kill_criteria": []}


# Writes a run of two gitleaks steps whose first has run and which is paused before the second.
# Returns: its folder.
def _two_steps(root: Path, rid: str, status: str = "paused") -> Path:
    from harness.haskap_agents import planner

    plan = [{"n": 1, "entry": LEAKS, "entry_point": "scan", "does": "first scan"},
            {"n": 2, "entry": LEAKS, "entry_point": "scan", "does": "tests"}]
    wf = planner.plan_to_workflow(TASK, plan)
    d = root / rid
    (d / "host").mkdir(parents=True)
    (d / "host" / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    (d / "host" / "run.json").write_text(json.dumps({"run_id": rid, "model": "a/b", "max_usd": 2,
                                                     "started": "2026-11-21T10:00:00+00:00"}), encoding="utf-8")
    (d / "host" / "status.json").write_text(json.dumps({"status": status, "reason": "pause"}), encoding="utf-8")
    rows = [{"ts": "2026-11-21T10:00:00Z", "event": "host_started", "resumed": False},
            {"ts": "2026-11-21T10:00:01Z", "event": "adapter_started", "entry_id": LEAKS,
             "state": "s1-gitleaks", "entry_point": "scan"},
            {"ts": "2026-11-21T10:00:41Z", "event": "adapter_finished", "entry_id": LEAKS,
             "state": "s1-gitleaks", "status": "completed", "outputs": [], "problems": []}]
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return d


def _machines(monkeypatch):
    from harness.haskap_agents import hosting
    from harness.host import cli

    monkeypatch.setattr(cli, "machines", lambda: [{"id": "pc2", "label": "PC 2", "ready": True,
                                                    "why": ""}])
    monkeypatch.setattr(hosting, "offered_refs", lambda: ["claude-code/claude-opus-5-5",
                                                          "chatgpt/gpt-6-luna"])


# Moving a step that has not run, and giving it another model, are cards until applied; applied,
# the run's workflow names the machine and the model on that step; Not now changes nothing.
def test_a_step_moves_to_another_machine_and_model_only_when_applied(ui, ready,  # noqa: F811
                                                                     monkeypatch):
    state, _started = ready
    _machines(monkeypatch)
    d = _two_steps(state.host_runs_root, "host-20261121-100000-aaaaaa")
    rid = d.name
    status, out = call(ui, "POST", f"/api/entry-runs/{rid}/propose",
                       {"kind": "machine", "step": "tests", "machine": "PC 2"})
    assert status == 201, out
    move = out["proposal"]
    assert move["kind"] == "machine" and move["step"] == "s2-gitleaks"
    assert move["machine"] == "pc2" and move["machine_name"] == "PC 2" and move["status"] == "open"
    assert run_changes.title(move) == "Run “tests” on PC 2"
    wf = json.loads((d / "host" / "workflow.json").read_text(encoding="utf-8"))
    assert all(n.get("machine") is None for n in wf["nodes"]), "nothing changes until applied"
    status, out = call(ui, "POST", f"/api/entry-runs/{rid}/propose",
                       {"kind": "model", "step": "tests", "model": "chatgpt/gpt-6-luna"})
    assert status == 201, out
    model = out["proposal"]
    status, listed = call(ui, "GET", f"/api/entry-runs/{rid}/proposal")
    assert [p["id"] for p in listed["proposals"]] == [move["id"], model["id"]]
    status, out = call(ui, "POST", f"/api/entry-runs/{rid}/proposal",
                       {"id": move["id"], "decision": "approve"})
    assert status == 200 and out["proposal"]["status"] == "approved", out
    assert out["proposal"]["decided_at"]
    status, out = call(ui, "POST", f"/api/entry-runs/{rid}/proposal",
                       {"id": model["id"], "decision": "not_now"})
    assert status == 200 and out["proposal"]["status"] == "not_now"
    wf = json.loads((d / "host" / "workflow.json").read_text(encoding="utf-8"))
    node = next(n for n in wf["nodes"] if n["id"] == "s2-gitleaks")
    assert node["machine"] == "pc2" and not node.get("model")
    # What was applied is a new version of the run's plan; what was not is none. Each shows as it was.
    from harness.ui import host_runs

    seen = run_changes.versions(d, 2)
    assert [(v["n"], v["version"]) for v in seen] == [(0, "2"), (1, "2.1")]
    assert seen[0]["change"] is None and seen[1]["change"]["id"] == move["id"]
    assert all(n.get("machine") is None for n in run_changes.workflow_of(d, 0)["nodes"])
    assert run_changes.workflow_of(d, 1) == wf and run_changes.workflow_of(d, 2) is None
    assert host_runs.run_graph(state, rid, 0)[0] == 200 and host_runs.run_graph(state, rid, 2)[0] == 404
    # Answered once: a second answer is refused.
    assert call(ui, "POST", f"/api/entry-runs/{rid}/proposal",
                {"id": move["id"], "decision": "approve"})[0] == 400


# A step that has run cannot be changed (it can be done again in a second round); an unknown
# machine, model or step is said plainly; while the run runs, applying waits for a pause.
def test_what_cannot_change_is_said(ui, ready, monkeypatch):  # noqa: F811
    state, _started = ready
    _machines(monkeypatch)
    d = _two_steps(state.host_runs_root, "host-20261121-100000-bbbbbb")
    rid = d.name
    for body, words in (({"kind": "machine", "step": "first scan", "machine": "pc2"},
                         "second round"),
                        ({"kind": "machine", "step": "tests", "machine": "PC 9"},
                         "no machine"),
                        ({"kind": "model", "step": "tests", "model": "other/x"},
                         "not a model the person has connected"),
                        ({"kind": "model", "step": "nothing like it", "model": "chatgpt/gpt-6-luna"},
                         "no step"),
                        ({"kind": "cook"}, "adds an agent")):
        status, out = call(ui, "POST", f"/api/entry-runs/{rid}/propose", body)
        assert status in (400, 409) and words in out["error"], (body, out)
    rec = run_changes.propose(d, "model", step="tests", model="claude-code/claude-opus-5-5")
    from harness.host import runs

    monkeypatch.setattr(runs, "describe", lambda folder: {"state": "running", "status": {}})
    status, out = call(ui, "POST", f"/api/entry-runs/{rid}/proposal",
                       {"id": rec["id"], "decision": "approve"})
    assert status == 409 and "pause it first" in out["error"]
    assert run_changes.proposals(d)[-1]["status"] == "open"


# An applied change of a plan's run is the person's decision in its conversation's ledger.
def test_an_applied_change_is_in_the_ledger(ui, ready, monkeypatch, tmp_path):  # noqa: F811
    from harness.haskap_agents import conversation, ledger

    state, _started = ready
    _machines(monkeypatch)
    monkeypatch.setattr(conversation, "store", lambda root=None: tmp_path / "convs")
    d = _two_steps(state.host_runs_root, "host-20261121-100000-cccccc")
    cid = "planner-0123456789abcdef"
    ui_dir = state.host_runs_root / ".ui" / d.name
    ui_dir.mkdir(parents=True)
    (ui_dir / "started.json").write_text(json.dumps({"plan": {"conversation": cid}}), encoding="utf-8")
    rec = run_changes.propose(d, "machine", step="tests", machine="pc2")
    status, out = call(ui, "POST", f"/api/entry-runs/{d.name}/proposal",
                       {"id": rec["id"], "decision": "approve"})
    assert status == 200, out
    texts = [x["text"] for x in ledger.of(cid)["decisions"]]
    assert any("Run “tests” on PC 2" in t for t in texts), texts


# The run's view counts the steps the person sees (entries and their decision, not Haskap's own
# checks) in the order they run, says which one it is on, when they asked for changes, and who
# asks each waiting question and for which step.
def test_the_view_says_steps_rounds_and_who_asks(ui, ready):  # noqa: F811
    from harness.entries import ask_person

    state, _started = ready
    d = _two_steps(state.host_runs_root, "host-20261121-100000-dddddd")
    status, v = call(ui, "GET", f"/api/entry-runs/{d.name}")
    assert status == 200, v
    assert [(s["id"], s["type"]) for s in v["flow"]] == [("s1-gitleaks", "entry"),
                                                         ("s2-gitleaks", "entry"),
                                                         ("approve", "person")]
    assert v["flow"][0]["entry"] == "gitleaks" and v["progress"] == {"n": 2, "of": 3}
    assert v["rounds"] == []
    # Asking for changes starts the steps again: a new round, counted from its first step.
    with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": "2026-11-21T10:01:00Z", "event": "host_step", "node": "approve",
                             "node_type": "person", "outcome": "revise",
                             "detail": "add a test"}) + "\n")
        fh.write(json.dumps({"ts": "2026-11-21T10:01:05Z", "event": "adapter_started",
                             "entry_id": LEAKS, "state": "s1-gitleaks"}) + "\n")
    v = call(ui, "GET", f"/api/entry-runs/{d.name}")[1]
    assert v["progress"] == {"n": 1, "of": 3}
    assert v["rounds"] == [{"at": "2026-11-21T10:01:00Z", "note": "add a test"}]
    q = ask_person.ask(d, "Which folder?", ["src", "tests"], entry_id=LEAKS, step="s2-gitleaks")
    from harness.ui import host_runs

    got = host_runs.asking_of(d)
    assert [(x["id"], x["asker"], x["step_n"], x["step_name"]) for x in got] == [
        (q["id"], "gitleaks", 2, "tests")]


# A guest agent whose skill cannot be used here (its pinned source not fetched, say) makes its
# proposal a refusal with that reason (a ValueError, which answer() records), not an error that
# ends the request unanswered (the page then said only "Could not reach Haskap").
def test_a_guest_whose_skill_cannot_be_used_is_refused_with_why(tmp_path, monkeypatch):
    import pytest

    from harness.haskap_agents import groupchat
    from harness.haskap_agents.conversation import AgentError

    d = _two_steps(tmp_path, "host-20261121-100000-cccccc")

    def unusable(g):
        raise AgentError(f"the {g.name}'s skill cannot be used: its source is not fetched yet")

    monkeypatch.setattr(groupchat, "instructions", unusable)
    rec = {"id": "prop-0000abcd", "kind": "agent", "agent": "critic", "after": "s1-gitleaks"}
    with pytest.raises(ValueError, match="skill cannot be used: its source is not fetched yet"):
        run_changes._apply(d, rec)
