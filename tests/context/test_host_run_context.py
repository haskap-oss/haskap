# tests/context/test_host_run_context.py
# Purpose: Checks project context on today's runs: a host run's records (its audit events, its
#   workflow as run, its status, its checked change, this window's started.json and the reasons
#   typed with decisions) become project context items with their kinds, verification statuses
#   and sources; the run belongs to the conversation with Haskap whose plan started it; a later
#   run's task replaces the earlier one's; a background run, a run of a deleted conversation and
#   a loop engine's folder are not read; secrets are removed; the index finds the host runs and
#   the project's knowledge view shows them, linked to their conversation.
# Used by: pytest (scripts/run_tests.py collects it).
# Every run is a synthetic record (tests/support/host_records.py) in the test's own folders,
# except one real run of the LangGraph host on its stand-in entries (tests/host/host_world.py).

from __future__ import annotations

import json
from pathlib import Path

from harness.context import project_context, project_index
from harness.context import project_sources as ps
from harness.record import conversations as conv
from harness.record import events
from tests.support import host_records as hr

CID = "planner-0123456789abcdef"


# Returns: {locator: item} of items (the key's part after "r:<run id>:").
def _by_loc(items) -> dict:
    return {it.key.split(":", 2)[2]: it for it in items}


# A finished, approved and published run: its outcome, task, the person's decisions (with the
# reasons typed), checks, what its step made, its answers and notes, the change's tests and
# gate, and the published result.
def _finished_run(root: Path, rid: str = "host-20261201-100000-aaaaaa") -> Path:
    report = "# Export\nThe endpoint streams rows as CSV.\n"
    wf = hr.plan_workflow(done=("a header row", "one line per record"),
                          kill=("the export loses rows",))
    d = hr.write_run(root, rid, wf=wf, conversation=CID, files={
        "host/nodes/report-2/outputs/report.md": report}, decisions=(
        {"ts": "2026-12-01T10:05:00.000000Z", "decision": "revise",
         "note": "Use a semicolon as the separator."},
        {"ts": "2026-12-01T10:20:00.000000Z", "decision": "approve",
         "note": "Ship it; password=hunter22 stays private."}),
        evs=(
        events.HostStep(node="report", node_type="entry", visit=1, status="completed",
                        outcome="completed",
                        outputs=[{"kind": "report", "path": "host/nodes/report-1/outputs/report.md",
                                  "sha256": "0" * 64}]),
        events.HostStep(node="approve", node_type="person", visit=1, status="completed",
                        outcome="revise", detail="the person chose revise"),
        events.AdapterQuestion(ticket_id="t", state="report", entry_id="researcher",
                               question_id="q1", status="answered",
                               question="Which date format should the export use?",
                               answer="ISO dates, please, in UTC."),
        events.AdapterSteering(ticket_id="t", state="report", entry_id="researcher",
                               note_id="n1", text="Leave the totals row out of the export.",
                               by="person", via="proxy"),
        hr.finished("report", {"report": ("report", "host/nodes/report-2/outputs/report.md",
                                          report)},
                    detail="I wrote the report with the CSV endpoint's design and its limits."),
        events.HostStep(node="report", node_type="entry", visit=2, status="completed",
                        outcome="completed",
                        outputs=[{"kind": "report", "path": "host/nodes/report-2/outputs/report.md",
                                  "sha256": hr.sha(report)}]),
        events.HostResultCheck(node="check", visit=1, check="review", status="passed",
                               detail="The report answers the task.", model="openai/gpt-6-luna"),
        events.HostResultCheck(node="check", visit=1, check="quotes", status="failed",
                               detail="1 quotation was not found in its source",
                               items=[{"quote": "rows stream at 1 GB/s", "source": "a.md"}]),
        events.HostStep(node="check", node_type="check", visit=1, status="completed",
                        outcome="passed", detail="Haskap's checks of the report passed."),
        events.HostStep(node="approve", node_type="person", visit=2, status="completed",
                        outcome="accept", detail="the person chose approve; the change is on "
                                                 "branch haskap/csv of /src/app"),
        events.HostApplied(node="approve", repo="/src/app", branch="haskap/csv",
                           commit="c0ffee" * 6 + "abcd", tree="beef" * 10, base="aa" * 20,
                           by="owner"),
        events.HostEnded(kind="completed", detail="done", steps=5),
        events.HostPublished(action="open_pr", repo="me/app", branch="haskap/csv",
                             commit="c0ffee" * 6 + "abcd", number=7,
                             url="https://github.com/me/app/pull/7")),
        status={"status": "ended", "outcome": "completed"})
    cand = d / "host" / "candidates" / "c0ffeec0ffee"
    cand.mkdir(parents=True)
    (cand / "checks.json").write_text(json.dumps({
        "id": "c0ffeec0ffee", "commit": "c0ffee" * 6 + "abcd", "tree": "beef" * 10,
        "node": "check", "checked_at": 1, "files_changed": ["app/export.py"],
        "tests": {"passed": True, "command": "pytest -q", "summary": "3 passed"},
        "findings": [{"check": "protected_files", "passed": False,
                      "detail": "config/secrets.yaml changed"},
                     {"check": "human_approval", "passed": False, "detail": "awaiting"}]}), encoding="utf-8")
    return d


# A finished run's records become items with their kinds, statuses and sources; the person's
# reasons come from decisions.jsonl; a secret in them is removed.
def test_a_host_runs_records_become_project_context_items(tmp_path):
    d = _finished_run(tmp_path / "host-runs")
    items, state = ps.extract_run(d, CID)
    assert state == "ok"
    got = _by_loc(items)
    assert {it.conversation_id for it in items} == {CID}
    assert {it.run_id for it in items} == {d.name}
    s = got["summary"]
    assert (s.kind, s.status) == ("run_summary", "haskap_verified")
    assert "Outcome: finished" in s.text
    assert (got["tk:goal"].kind, got["tk:goal"].status) == ("goal", "user_confirmed")
    assert got["tk:goal"].text == hr.GOAL
    assert [got[f"tk:ac{i}"].text for i in (1, 2)] == ["a header row", "one line per record"]
    assert got["tk:c1"].kind == "constraint" and "the export loses rows" in got["tk:c1"].text
    assert got["tk:plan"].kind == "plan" and "Write the report (researcher)" in got["tk:plan"].text
    revise, approve = got["decision:approve:1"], got["decision:approve:2"]
    assert (revise.kind, revise.status) == ("user_feedback", "user_said")
    assert "semicolon as the separator" in revise.text
    assert (approve.kind, approve.status) == ("user_decision", "user_said")
    assert "You approved" in approve.text and "hunter22" not in approve.text
    result = got["result"]
    assert (result.kind, result.status) == ("completed_work", "published")
    assert result.artifact == "pr:https://github.com/me/app/pull/7"
    assert "branch haskap/csv" in result.text and "app/export.py" in result.text
    answer = got["answer:q1"]
    assert (answer.kind, answer.status) == ("user_decision", "user_said")
    assert "ISO dates" in answer.text and "date format" in answer.text
    assert got["note:n1"].kind == "user_instruction" and "totals row" in got["note:n1"].text
    review = got["rcheck:check:review"]
    assert (review.kind, review.status) == ("test_passed", "reviewer_claim")
    quotes = got["rcheck:check:quotes"]
    assert (quotes.kind, quotes.status) == ("test_failed", "failed")
    assert "1 GB/s" in quotes.text
    assert (got["check:check"].kind, got["check:check"].status) == ("test_passed",
                                                                    "haskap_verified")
    tests = got["tests:c0ffeec0ffee"]
    assert (tests.kind, tests.status) == ("test_passed", "haskap_verified")
    assert "command pytest -q" in tests.conditions
    gate = got["gate:c0ffeec0ffee"]
    assert gate.kind == "known_issue" and "protected_files" in gate.text
    assert "human_approval" not in gate.text
    step = got["step:report"]
    assert (step.kind, step.status) == ("artifact_ref", "unverified")
    assert "report.md (report)" in step.text
    assert step.artifact == f"host:{d.name}/host/nodes/report-2/outputs/report.md"
    account = got["account:report"]
    assert (account.kind, account.status) == ("model_suggestion", "model_claim")
    # Never anything of an output's content or of a review's packet.
    assert not any("streams rows" in it.text for it in items)


# A run waiting for the person, a failed step, a step moved to another model and a rejected run
# say so; a decision of the approval mode is not the person's.
def test_waiting_failed_moved_and_rejected_runs(tmp_path):
    root = tmp_path / "host-runs"
    waiting = hr.write_run(root, "host-20261201-110000-bbbbbb", conversation=CID, evs=(
        events.HostStep(node="report", node_type="entry", visit=1, status="completed",
                        outcome="completed"),
        events.HostPaused(node="approve", reason="person", question="Is this it?")),
        status={"status": "waiting", "node": "approve"})
    got = _by_loc(ps.extract_run(waiting, CID)[0])
    assert "Waiting for your decision at Your decision" in got["summary"].text
    assert (got["result"].kind, got["result"].status) == ("unapproved_candidate", "not_approved")

    failed = hr.write_run(root, "host-20261201-120000-cccccc", conversation=CID, evs=(
        events.HostStepMoved(node="report", visit=1, entry="researcher",
                             from_model="anthropic/claude-haiku-5-5", to_model="openai/gpt-6",
                             reason="it declined to write about lock picking"),
        events.HostStepMoved(node="report", visit=1, entry="researcher", from_model="openai/gpt-6",
                             to_model="glm-coding/glm-5.3", kind="", act="picked", how="person"),
        events.HostStepMoved(node="report", visit=2, entry="researcher", kind="limit", act="moved",
                             from_model="glm-coding/glm-5.3", to_model="openai/gpt-6",
                             words="Your GLM plan was at its usage limit, so GPT-6 took this step over."),
        events.HostStepMoved(node="report", visit=2, entry="researcher", kind="work", act="asked",
                             from_model="openai/gpt-6", to_model="",
                             words="GPT-6 said it cannot do this kind of work."),
        events.HostStep(node="report", node_type="entry", visit=1, status="failed",
                        outcome="failed", detail="the entry ran out of time"),
        events.HostEnded(kind="external_blocker", detail="A step could not finish.", steps=1)),
        status={"status": "ended", "outcome": "external_blocker"})
    got = _by_loc(ps.extract_run(failed, CID)[0])
    assert "Outcome: could not go on: A step could not finish." in got["summary"].text
    assert (got["step:report"].kind, got["step:report"].status) == ("failed_attempt", "failed")
    assert "ran out of time" in got["step:report"].text
    assert got["moved:1"].kind == "known_issue" and "openai/gpt-6" in got["moved:1"].text
    # Each says its own reason: a usage limit is never told as a refusal for safety.
    assert "usage limit" in got["moved:2"].text and "cannot do this kind" in got["moved:3"].text
    assert not any("safety" in got[f"moved:{n}"].text for n in (1, 2, 3))
    # (A model the person picked is no refusal of the one before it.)
    assert "moved:4" not in got

    rejected = hr.write_run(root, "host-20261201-130000-dddddd", conversation=CID, evs=(
        events.HostStep(node="approve", node_type="person", visit=1, status="completed",
                        outcome="reject", detail="the person chose reject"),
        events.HostEnded(kind="target_unmet", detail="You rejected it.", steps=3)),
        status={"status": "ended", "outcome": "target_unmet"})
    got = _by_loc(ps.extract_run(rejected, CID)[0])
    assert (got["result"].kind, got["result"].status) == ("failed_attempt", "not_approved")
    assert got["decision:approve:1"].kind == "user_decision"

    by_mode = hr.write_run(root, "host-20261201-140000-eeeeee", conversation=CID, evs=(
        events.HostStep(node="approve", node_type="person", visit=1, status="completed",
                        outcome="accept", detail="approved by the approval mode (auto)"),
        events.HostEnded(kind="completed", detail="done", steps=3)),
        status={"status": "ended", "outcome": "completed"})
    got = _by_loc(ps.extract_run(by_mode, CID)[0])
    assert not [k for k in got if k.startswith("decision:")]
    assert (got["result"].kind, got["result"].status) == ("completed_work", "approved")
    assert "approval mode" in got["result"].text


# A host run belongs to the conversation with Haskap whose record names it (else the one its
# started.json names); a background run, a run of none and a run of a deleted conversation
# belong to none.
def test_which_conversation_a_host_run_belongs_to(tmp_path):
    root = tmp_path / "host-runs"
    a = hr.write_run(root, "host-20261201-100000-000001", conversation="")
    b = hr.write_run(root, "host-20261201-100000-000002", conversation=CID)
    c = hr.write_run(root, "host-20261201-100000-000003", purpose="service")
    e = hr.write_run(root, "host-20261201-100000-000004", conversation="planner-00000000000000ff")
    hr.planner("planner-0000000000000aaa", runs=(a.name,))
    facts = {d.name: ps.run_facts(d) for d in (a, b, c, e)}
    assert all(f["start"] for f in facts.values())
    owners = ps.owners_of(facts, {"planner-00000000000000ff"}, ps.planner_runs())
    assert owners == {a.name: "planner-0000000000000aaa", b.name: CID}
    # A folder of the deleted loop engine is no host run: not read.
    loop = tmp_path / "runs" / "run-20261019-old1"
    loop.mkdir(parents=True)
    (loop / "audit.jsonl").write_text(json.dumps({"event": "run_start"}) + "\n", encoding="utf-8")
    assert ps.run_facts(loop) == {}
    assert ps.extract_run(loop, CID) == ([], "unsupported")


# The index finds the host runs of a project's conversations; a later run's task replaces the
# earlier run's; the knowledge view shows them with their conversation's link; a run of a
# conversation in another project is never shown.
def test_the_index_and_the_knowledge_view_read_host_runs(tmp_path, monkeypatch):
    tickets, root = tmp_path / "tickets", tmp_path / "host-runs"
    tickets.mkdir()
    first = hr.write_run(root, "host-20261201-090000-111111", conversation=CID,
                         wf=hr.plan_workflow(goal="Export the orders as CSV."),
                         goal="Export the orders as CSV.", started="2026-12-01T09:00:00+00:00")
    later = _finished_run(root)
    other = "planner-fedcba9876543210"
    hr.write_run(root, "host-20261201-100000-999999", conversation=other,
                 goal="Rename the import button.", wf=hr.plan_workflow(goal="Rename the import button."))
    hr.planner(CID, runs=(first.name, later.name))
    hr.planner(other)
    pid = conv.create_project(tickets, "Exports")["id"]
    pid2 = conv.create_project(tickets, "Buttons")["id"]
    conv.set_project(tickets, CID, pid, kind="planner")
    conv.set_project(tickets, other, pid2, kind="planner")
    ix = project_index.Index.open(tickets)
    try:
        out = ix.scan(tickets, [("host", root)], budget_s=60)
        assert out["pending"] == 0 and out["changed"] == 3, out
        assert ix.runs_of(CID) == [first.name, later.name]
        old_goal = ix.item(f"r:{first.name}:tk:goal")
        assert old_goal["superseded_by"] == f"r:{later.name}:tk:goal"
        view = project_context.knowledge(tickets, [], pid, index=ix)
        assert not view["problem"], view
        goals = view["groups"]["goals"]["items"]
        assert [g["text"] for g in goals] == [hr.GOAL]
        src = goals[0]["source"]
        assert src["conversation_id"] == CID and src["link"] == f"#planner/{CID}"
        assert src["conversation_kind"] == "planner" and src["title"] == hr.GOAL
        done = view["groups"]["completed_work"]["items"]
        assert done and done[0]["status"] == "published" and done[0]["tests_passed"] >= 2
        decisions = view["groups"]["confirmed_decisions"]["items"]
        assert any("You approved" in x["text"] for x in decisions)
        assert "Rename the import button" not in json.dumps(view)
        # Unchanged records are not read again.
        assert ix.scan(tickets, [("host", root)], budget_s=60)["changed"] == 0
    finally:
        ix.close()


# One real run of the LangGraph host (stand-in entries): its own records, as the host wrote
# them, give the step's output, the person's request for changes with its reason and the
# approval.
def test_a_real_host_runs_records(tmp_path, monkeypatch):
    from harness.host import graph
    from harness.memory import harvest
    from tests.host.host_world import World, act

    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": lambda n: act(outputs={"report": (
        "report", "report.md", f"# Findings {n}\nIt prints hello.\n")})}
    data = {"format": "haskap-host/1", "name": "Greeting", "description": "Find how it greets.",
            "start": "research",
            "nodes": [{"id": "research", "type": "entry", "entry": "researcher",
                       "entry_point": "report", "label": "Find out",
                       "task": "Find how it greets.\n\nA finished result shows: the greeting"},
                      {"id": "approve", "type": "person", "of": ["research"]},
                      {"id": "rejected", "type": "end", "outcome": "external_blocker"}],
            "edges": [{"from": "research", "to": "approve"},
                      {"from": "approve", "to": "end", "when": ["accept"]},
                      {"from": "approve", "to": "research", "when": ["revise"], "max": 1},
                      {"from": "approve", "to": "rejected"}]}
    graph.write_json(w.run_dir / "host" / "workflow.json", data)
    graph.write_json(w.run_dir / "host" / "run.json", {"goal": "Find how it greets."})
    ui = w.root / ".ui" / w.run_id
    graph.write_json(ui / "started.json", {"plan": {"conversation": CID}})
    w.audit.record(events.RunStart(objective="Find how it greets.", ticket_path="", config="",
                                   resumed_from=""))
    w.host(data).start()
    harvest.record_decision(ui / "decisions.jsonl", "revise", "Say which file greets.")
    w.host(data).resume({"decision": "revise", "note": "Say which file greets."})
    w.host(data).resume({"decision": "approve"})
    items, state = ps.extract_run(w.run_dir, CID)
    assert state == "ok", items
    got = _by_loc(items)
    assert "Outcome: finished" in got["summary"].text
    assert got["tk:ac1"].text == "the greeting"
    assert "report.md (report)" in got["step:research"].text
    assert "Say which file greets." in got["decision:approve:1"].text
    assert (got["result"].kind, got["result"].status) == ("completed_work", "approved")
