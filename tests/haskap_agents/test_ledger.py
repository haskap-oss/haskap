# tests/haskap_agents/test_ledger.py
# Purpose: Checks a conversation's ledger (harness.haskap_agents.ledger) offline: each kind of
#   event updates it as its record says (the task, decisions and standing requests with when
#   they were said, the plan with each step's agent, model, connection, machine and why, run
#   events with each step's state, spend, requests and time, deliverables, approvals, the pull
#   request, open questions, who is in the chat), an event applied
#   twice changes nothing, it is kept beside the conversation (0600), every save of a
#   conversation brings it up to the record, a run's own records bring it up to the run (read
#   again only when they change), and its text keeps under its size cap by saying the oldest
#   finished details in a line first and never dropping the task or a standing request.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from harness.haskap_agents import ledger, planner, recall

CID = "planner-0123456789abcdef"
CLAUDE = "claude-code/claude-haiku-5-5"
STEPS = [{"n": 1, "entry": "superpowers", "entry_point": "plan-and-build",
          "does": "plan and build the fix"},
         {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "check for secrets",
          "machine": "lab-box", "machine_label": "Lab box", "needs_words": "a GPU",
          "asked": [{"id": "r1", "text": "always scan on the lab box", "said": "2026-11-17"}]}]


def test_each_kind_of_event_updates_the_ledger(tmp_path):
    def up(ev):
        return ledger.update(CID, ev, root=tmp_path)

    led = up({"kind": "task", "task": {"version": 1, "title": "Fix login", "goal": "Users log in",
                                        "done_when": ["tests pass"], "kill_criteria": ["schema"]}})
    assert led["task"]["title"] == "Fix login" and led["events"] == 1
    # A decision, with when it was said; the same key again changes nothing.
    led = up({"kind": "decision", "key": "survey:1:2", "text": "Which model? Claude",
              "sets": "model", "at": 1_795_000_000.0})
    assert led["decisions"][0] == {"id": "d1", "key": "survey:1:2", "text": "Which model? Claude",
                                   "by": "person", "source": "", "sets": "model",
                                   "said": ledger.said(1_795_000_000.0), "at": 1_795_000_000.0}
    assert up({"kind": "decision", "key": "survey:1:2", "text": "again"})["events"] == 2
    # A standing request, its date the message's; the same words again are the same request.
    led = up({"kind": "standing", "text": "Always run tests on PC 2", "said": "2026-11-17",
              "said_at": 1_795_000_000.0})
    assert led["last"] == "r1" and led["standing"][0]["said"] == "2026-11-17"
    assert up({"kind": "standing", "text": "always run tests on pc 2."})["last"] == "r1"
    assert [r["id"] for r in ledger.standing(CID, root=tmp_path)] == ["r1"]
    # Proposed ones (the classifier's), cleared after Haskap's turn.
    assert up({"kind": "proposed", "items": [{"text": "Never use paid models"}]})["proposed"]
    assert up({"kind": "proposed_clear"})["proposed"] == []
    # The plan: each step's agent, model, connection, machine, and why each was chosen.
    led = up({"kind": "plan", "task_version": 1, "steps": STEPS, "connection": CLAUDE,
              "setup": {"model": CLAUDE, "words": {"model": "Claude Haiku on your plan"}}})
    s1, s2 = led["plan"]["steps"]
    assert (s1["agent"], s1["model"], s1["connection"], s1["machine"]) == (
        "superpowers", CLAUDE, "claude-code", "This PC")
    assert s1["why"] == {"model": f"you chose “Claude Haiku on your plan” on "
                                  f"{ledger.said(1_795_000_000.0)}",
                         "machine": "this PC, the default"}
    assert s2["machine"] == "Lab box"
    assert s2["why"]["machine"] == "you asked on 2026-11-17: “always scan on the lab box”"
    # A question open, then answered.
    up({"kind": "question", "key": "survey:2:1", "text": "Which repo?", "state": "open"})
    led = up({"kind": "question", "key": "survey:2:1", "text": "Which repo?",
              "state": "answered", "answer": "web"})
    assert led["questions"] == [{"key": "survey:2:1", "text": "Which repo?",
                                 "state": "answered", "answer": "web",
                                 "at": led["questions"][0]["at"]}]
    # A run: each plan step takes its state, spend, requests and time; its deliverables, the
    # person's decision on it and its pull request come with it.
    led = up({"kind": "run", "run_id": "run-1", "state": "ended", "outcome": "completed",
              "model": CLAUDE, "spent_usd": 0.42, "max_usd": 5.0,
              "steps": [{"node": "s1-superpowers", "entry": "superpowers", "state": "completed",
                         "requests": 7, "usd": 0.3, "started": "2026-11-20T10:00:00+00:00",
                         "ended": "2026-11-20T10:12:30+00:00"}],
              "deliverables": [{"id": "s1-superpowers:report", "name": "report",
                                "entry": "superpowers", "kind": "Report", "version": 1,
                                "check": "Checks passed", "where": "run run-1: outputs/r.md"}],
              "decisions": [{"key": "run-1:0", "what": "Your decision on run run-1",
                             "decision": "accept", "note": ""}],
              "pull_request": {"repo": "me/web", "number": 12, "url": "https://x/12",
                               "state": "open", "draft": True, "branch": "haskap/fix",
                               "checks": ["Pushed"]}})
    p1 = led["plan"]["steps"][0]
    assert (p1["state"], p1["spend_usd"], p1["requests"], p1["minutes"]) == (
        "completed", 0.3, 7, 12.5)
    assert led["deliverables"][0]["where"] == "run run-1: outputs/r.md"
    assert led["approvals"][0]["decision"] == "accept"
    assert led["decisions"][-1]["text"] == "Your decision on run run-1: accept"
    assert led["pull_request"]["number"] == 12 and led["pull_request"]["draft"] is True
    n = led["events"]
    assert up({"kind": "run", "run_id": "run-1", "state": "ended", "outcome": "completed",
               "model": CLAUDE, "spent_usd": 0.42, "max_usd": 5.0})["events"] == n
    # A deliverable, an approval and a pull request on their own.
    up({"kind": "deliverable", "id": "s2:findings", "run_id": "run-1", "name": "findings",
        "version": 2, "check": "Checks did not pass", "where": "run run-1: outputs/f.sarif"})
    up({"kind": "approval", "key": "budget:1", "what": "The larger budget", "decision": "approved"})
    led = up({"kind": "pull_request", "run_id": "run-1", "number": 12, "state": "merged"})
    assert led["pull_request"]["state"] == "merged" and len(led["approvals"]) == 2
    # Who is in the chat: joining, leaving and the roster (Workstream 6).
    up({"kind": "agent_joined", "id": "haskap", "name": "Haskap", "model": CLAUDE})
    led = up({"kind": "agent_joined", "id": "critic", "name": "Critic", "model": "chatgpt/gpt-6"})
    critic = next(a for a in led["chat"] if a["id"] == "critic")
    assert critic["left"] is None and "claim" not in critic
    led = up({"kind": "agent_left", "id": "critic"})
    assert next(a for a in led["chat"] if a["id"] == "critic")["left"]
    led = up({"kind": "roster", "agents": [{"id": "haskap", "name": "Haskap", "model": CLAUDE},
                                           {"id": "explainer", "name": "Explainer"}]})
    assert sorted(a["id"] for a in led["chat"] if not a["left"]) == ["explainer", "haskap"]
    # Forgetting a standing request keeps it, marked; an id that is not one is None.
    assert ledger.forget(CID, "r1", root=tmp_path)["status"] == "forgotten"
    assert ledger.forget(CID, "r1", root=tmp_path) is None and not ledger.standing(
        CID, root=tmp_path)
    # Kept beside the conversation, readable only by its owner.
    path = tmp_path / f"{CID}.memory" / "ledger.json"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["cid"] == CID == ledger.of(CID, root=tmp_path)["cid"]


def test_an_event_that_is_not_one_and_an_id_that_is_not_a_conversation_are_refused(tmp_path):
    import pytest

    with pytest.raises(ValueError):
        ledger.update(CID, {"kind": "nonsense"}, root=tmp_path)
    with pytest.raises(ValueError):
        ledger.update("../escape", {"kind": "task", "task": None}, root=tmp_path)


def _big(n_runs: int) -> dict:
    led = ledger.blank(CID)
    for ev in ([{"kind": "task", "task": {"version": 3, "title": "Ship it", "goal": "Done"}},
                {"kind": "standing", "text": "Always run the tests on PC 2", "said": "2026-11-17"}]
               + [{"kind": "decision", "text": f"Decision number {k} about the layout"}
                  for k in range(30)]
               + [{"kind": "run", "run_id": f"run-{k:02d}", "state": "ended",
                   "outcome": "completed", "at": 1000.0 + k, "spent_usd": 0.1,
                   "steps": [{"node": "a", "entry": "superpowers", "state": "completed",
                              "requests": 3}],
                   "deliverables": [{"id": f"d{k}", "name": f"report {k}", "kind": "Report",
                                     "version": 1, "where": f"run run-{k:02d}: outputs/r.md"}]}
                  for k in range(n_runs)]):
        ledger._LEDGER.apply(led, [ev])
    led["runs"].append({"run_id": "run-live", "state": "running", "outcome": "", "model": "",
                        "spent_usd": None, "max_usd": None, "started": "", "at": 99999.0,
                        "sig": "", "steps": [{"node": "b", "entry": "gitleaks",
                                              "state": "running"}]})
    return led


def test_the_text_keeps_under_its_cap_summarising_the_oldest_finished_details_first():
    assert ledger.render(ledger.blank(CID)) == ""        # nothing worth saying yet
    led = _big(40)
    full = ledger.render(led, cap=100_000)
    assert "run-00: ended (completed)" in full and "report 0 (Report)" in full
    cut = ledger.render(led, cap=2500)
    assert len(cut) <= 2500
    # The task, the standing request and the running run are always kept.
    assert "Task (version 3): Ship it" in cut and "r1 “Always run the tests on PC 2”" in cut
    assert "run-live: running" in cut and "gitleaks: running" in cut
    # The oldest finished details went first: run-00 is said in a line or left out, while the
    # newest finished run keeps more.
    assert "report 0 (Report)" not in cut
    assert "older finished items are left out" in cut or "run-00: ended" in cut
    tiny = ledger.render(led, cap=700)
    assert len(tiny) <= 700 and "Always run the tests on PC 2" in tiny
    assert "earlier decisions; search_memory finds them" in tiny or "cut here" in tiny


def test_every_save_brings_the_ledger_up_to_the_conversation(tmp_path):
    conv = planner.create("Fix my login bug", CLAUDE, root=tmp_path)
    with conv.mu:
        conv.doc["task"] = {"version": 1, "title": "Fix login", "goal": "Users log in",
                            "kill_criteria": ["schema"]}
        conv.doc["plan"] = STEPS[:1]
        conv.doc["surveys"] = [{"n": 1, "questions": [
            {"n": 1, "question": "Which model?", "sets": "model", "options": []},
            {"n": 2, "question": "Where?", "sets": "machine", "options": []}],
            "answers": [{"label": "Claude", "value": CLAUDE}, {"label": "This PC"}],
            "rejected": False},
            {"n": 2, "questions": [{"n": 1, "question": "Which repo?", "sets": "other"}],
             "answers": None, "rejected": False}]
        conv.doc["setup"] = {"model": CLAUDE, "words": {"model": "Claude"}}
        conv.doc["guests"] = [{"id": "critic", "name": "Critic",
                               "connection": "chatgpt/gpt-6-luna"}]
    conv.save()
    led = ledger.of(conv.id, root=tmp_path)
    assert led["task"]["title"] == "Fix login"
    assert [d["text"] for d in led["decisions"]] == ["Which model? Claude", "Where? This PC"]
    assert [q["text"] for q in led["questions"] if q["state"] == "open"] == ["Which repo?"]
    assert led["plan"]["steps"][0]["why"]["model"].startswith("you chose “Claude” on ")
    assert {(a["id"], a["model"]) for a in led["chat"]} == {
        ("haskap", CLAUDE), ("critic", "chatgpt/gpt-6-luna")}
    with conv.mu:
        conv.doc["guests"] = []
    conv.set_model("chatgpt/gpt-6-luna")
    led = ledger.of(conv.id, root=tmp_path)
    assert next(a for a in led["chat"] if a["id"] == "critic")["left"]
    assert led["decisions"][-1]["text"] == "Haskap's model changed to chatgpt/gpt-6-luna"
    assert "Which repo?" in ledger.text(conv.id, root=tmp_path)


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")


# A host run's folder as `harness host` leaves it: its settings, status, workflow, spend and
# audit records (a step started and finished with a deliverable, the person's decision).
def _run_folder(root: Path, run_id: str) -> Path:
    d = root / run_id
    _write(d / "host" / "run.json", {"goal": "Fix login", "model": CLAUDE, "max_usd": 5.0,
                                     "started": "2026-11-20T10:00:00+00:00"})
    _write(d / "host" / "status.json", {"status": "ended", "outcome": "completed"})
    _write(d / "host" / "workflow.json", {"name": "Fix login", "nodes": [
        {"id": "s1-superpowers", "type": "entry", "entry": "superpowers",
         "entry_point": "plan-and-build"}], "edges": []})
    _write(d / "host" / "ledger.json", {"usd": 0.37})
    recs = [{"event": "adapter_started", "state": "s1-superpowers", "entry_id": "superpowers",
             "entry_point": "plan-and-build", "ts": "2026-11-20T10:00:00+00:00"},
            {"event": "adapter_finished", "state": "s1-superpowers", "entry_id": "superpowers",
             "status": "completed", "detail": "done", "ts": "2026-11-20T10:05:00+00:00",
             "outputs": [{"name": "plan", "kind": "plan", "path": "outputs/plan.md",
                          "sha256": "x"}]},
            {"event": "host_step", "node": "approve", "node_type": "person",
             "outcome": "accept", "detail": "looks right"}]
    _write(d / "audit.jsonl", "".join(json.dumps(r) + "\n" for r in recs))
    return d


def test_a_runs_own_records_bring_the_ledger_up_to_it_and_are_archived(tmp_path, monkeypatch):
    conv = planner.create("Fix my login bug", CLAUDE, root=tmp_path / "c")
    with conv.mu:
        conv.doc["task"] = {"version": 1, "title": "Fix login", "goal": "Users log in"}
        conv.doc["plan"] = STEPS[:1]
    conv.save()
    planner.record_run(conv.id, {"run_id": "run-a1", "at": 1.0, "task_version": 1,
                                 "connection": CLAUDE, "max_usd": 5.0}, root=tmp_path / "c")
    led = ledger.of(conv.id, root=tmp_path / "c")
    assert led["runs"][0]["state"] == "starting"
    assert led["decisions"][-1]["text"].startswith("Started the plan (task version 1) as run "
                                                   "run-a1")
    folder = _run_folder(tmp_path / "runs", "run-a1")
    ledger.sync_runs(planner._load(planner.Planner, conv.id, tmp_path / "c"),
                     runs_root=tmp_path / "runs")
    led = ledger.of(conv.id, root=tmp_path / "c")
    run = led["runs"][0]
    assert (run["state"], run["outcome"], run["spent_usd"]) == ("ended", "completed", 0.37)
    step = led["plan"]["steps"][0]
    assert step["state"] == "completed" and step["minutes"] == 5.0
    plan = next(d for d in led["deliverables"] if d["name"] == "plan")
    assert plan["version"] == 1 and "outputs/plan.md" in plan["where"]
    assert led["approvals"][0]["decision"] == "accept"
    # Unchanged records are not read again; the run page's view brings it up to date too.
    assert ledger.sync_run(conv.id, folder, root=tmp_path / "c") is False
    from harness.ui import host_runs

    host_runs._note_ledger({"conversation": "not a conversation"}, folder)   # never fails
    # (Nor is anything written for a line of the record that is not the ledger's, however often it is asked.)
    at, kept = ledger._path(conv.id, tmp_path / "c"), ledger._write
    was, wrote = at.read_bytes(), []
    monkeypatch.setattr(ledger, "_write", lambda *a: wrote.append(1) or kept(*a))
    with open(folder / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": "adapter_signal", "node": "plan", "signal": "log", "text": "at work"}) + "\n")
    assert [ledger.sync_run(conv.id, folder, root=tmp_path / "c") for _ in range(3)] == [False] * 3
    assert not wrote and at.read_bytes() == was
    # What was written to the ledger meanwhile does not hide what the run records next.
    ledger.update(conv.id, {"kind": "decision", "text": "Use argon2"}, root=tmp_path / "c")
    with open(folder / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": "host_step", "node": "approve", "node_type": "person", "outcome": "revise", "detail": "again"}) + "\n")
    assert ledger.sync_run(conv.id, folder, root=tmp_path / "c") is True and len(wrote) == 2
    assert ledger.of(conv.id, root=tmp_path / "c")["approvals"][-1]["decision"] == "revise"
    # The run's record is in the archive, found by its words.
    hits = recall.search(conv.id, "run completed superpowers", root=tmp_path / "c")
    assert any(h["kind"] == "run" and "run-a1" in h["text"] for h in hits)
    text = ledger.text(conv.id, root=tmp_path / "c")
    assert "run-a1: ended (completed), spent $0.37 of $5.00" in text
    assert "plan (Plan), version 1" in text or "plan (" in text
