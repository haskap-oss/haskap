# tests/support/project_index_world.py
# Purpose: Synthetic records for the project context tests: runs (audit logs, their task and the person's change requests) written by the real writers in an isolated runs root, and their place in a project.
# Used by: tests/context/test_project_sources.py, tests/context/test_project_index.py,
#   tests/context/test_project_index_scale.py, tests/context/test_project_retrieval.py.
# Everything is made under the test's own temporary folders: a tickets root (the conversations
# store, harness.record.conversations) and a runs root. Every run is its own conversation entry
# (harness.context.project_sources.owners_of). Audit lines are the declared event classes' own
# records (harness.record.events, AuditEvent.to_record), so a fixture that drifts from the
# schema fails where it is built; a change request is a revision journal line as
# harness.record.revision writes it. Lines are written in one write without fsync, so a large
# world is quick to make. No model, provider, network or git is used.

from __future__ import annotations

import json
from pathlib import Path

from harness.decide import ticket_doc
from harness.models import Ticket
from harness.record import conversations as conv
from harness.record import events

# A run_start with this build's defaults (tools confined, role instructions given).
_START = {"ticket_path": "", "config": "c", "resumed_from": "",
          "tool_confinement": events.MIN_CONFINEMENT, "role_instructions": events.ROLE_INSTRUCTIONS}


# Writes a ticket file under <tickets_root>/tickets.
# Returns: its path.
def ticket(tickets_root: Path, *, tid: str = "T-1", problem: str = "Do the thing.",
           acs=(), constraints=(), dod: str = "It works.", protected=(), limitations=(),
           evaluator=None) -> Path:
    t = Ticket(id=tid, problem=problem, definition_of_done=dod,
               acceptance_criteria=tuple(acs), constraints=tuple(constraints),
               protected_files=tuple(protected), limitations=tuple(limitations),
               evaluator=evaluator)
    return ticket_doc.create_file(ticket_doc.render(t), Path(tickets_root) / "tickets", tid)


# Writes a run's audit log: run_start (objective, ticket_path), then each event of evs
#   (harness.record.events instances), one write.
# Returns: the run folder.
def run(runs_root: Path, run_id: str, *, objective: str = "o", ticket_path: str = "", evs=(),
        start: dict | None = None) -> Path:
    d = Path(runs_root) / run_id
    d.mkdir(parents=True, exist_ok=True)
    recs = [events.RunStart(**{**_START, "objective": objective,
                               "ticket_path": str(ticket_path), **(start or {})})]
    recs += list(evs)
    more(d, *recs)
    return d


# The plan event of a run's task: its problem, criteria and constraints (what a run started
#   from a terminal is given; the person who started it confirmed them).
def plan(problem: str, acs=(), constraints=(), tid: str = "T-1") -> events.Plan:
    return events.Plan(tickets=[{"id": tid, "problem": problem,
                                 "acceptance_criteria": list(acs),
                                 "constraints": list(constraints)}], ticket_path="")


# Writes a run whose task is problem (run_start with objective, then plan and evs).
# Returns: the run folder.
def task_run(runs_root: Path, run_id: str, problem: str, *, acs=(), constraints=(),
             objective: str = "", evs=()) -> Path:
    return run(runs_root, run_id, objective=objective or problem,
               evs=[plan(problem, acs, constraints), *evs])


# Appends the person's change request (a revision_requested line, revision n) to a run's
# revision journal.
def feedback(run_dir: Path, text: str, *, n: int = 2, request_id: str = "",
             ts: str = "2026-11-01T10:00:00+00:00") -> None:
    row = {"event": "revision_requested", "request_id": request_id or f"rq-{n}",
           "revision": n, "feedback": text, "candidate": "", "session_id": "", "ts": ts}
    with open(Path(run_dir) / "revision.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


# Places run run_id (its own conversation entry) in project pid.
def place(tickets_root: Path, run_id: str, pid: str) -> None:
    conv.set_project(tickets_root, run_id, pid, kind="run")


# Appends events to a run's audit log.
def more(run_dir: Path, *evs) -> None:
    with open(Path(run_dir) / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(r.to_record(Path(run_dir).name)) + "\n" for r in evs))


# A gate event judging branch at round 1 (passed unless failures).
def gate(branch: str = "b1", failures=(), ticket_id: str = "T-1") -> events.Gate:
    return events.Gate(ticket_id=ticket_id, round=1, branch=branch, passed=not failures,
                       failures=list(failures), findings=[])


# A completeness event for candidate with criteria rows [{"id", "text", "status", "basis",
#   "state"?}].
def completeness(candidate: str, rows, *, branch: str = "b1", test_run=None) -> events.Completeness:
    rows = [{"evidence": [], "notes": "", **r} for r in rows]
    covered = sum(1 for r in rows if r["status"] == "covered")
    return events.Completeness(ticket_id="T-1", round=1, branch=branch, candidate_id=candidate,
                               criteria_source="listed", criteria=rows, covered=covered,
                               total=len(rows),
                               incomplete=[r["id"] for r in rows if r["status"] != "covered"],
                               complete=covered == len(rows), tests_ran=True,
                               test_run=dict(test_run or {}))


# A ticket_outcome event.
def outcome(status: str = "ready_for_pr") -> events.TicketOutcome:
    return events.TicketOutcome(ticket_id="T-1", status=status, rounds_used=1)
