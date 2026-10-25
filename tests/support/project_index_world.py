# tests/support/project_index_world.py
# Purpose: Synthetic records for the project context index tests: conversations (session files), ticket versions and runs (audit logs) written by the real writers in an isolated tickets root.
# Used by: tests/context/test_project_sources.py, tests/context/test_project_index.py,
#   tests/context/test_project_index_scale.py.
# Everything is made under the test's own temporary folders: a tickets root and a runs root.
# Sessions are harness.decide.spec_session records, tickets are rendered by
# harness.decide.ticket_doc, and audit lines are the declared event classes' own records
# (harness.record.events, AuditEvent.to_record), so a fixture that drifts from the schema fails
# where it is built. Lines are written in one write without fsync, so a large world is quick to
# make. No model, provider, network or git is used.

from __future__ import annotations

import json
from pathlib import Path

from harness.decide import spec_session, ticket_doc
from harness.models import Ticket
from harness.record import events

# A run_start with this build's defaults (tools confined, role instructions given).
_START = {"ticket_path": "", "config": "c", "resumed_from": "",
          "tool_confinement": events.MIN_CONFINEMENT, "role_instructions": events.ROLE_INSTRUCTIONS}


# Saves a conversation: the opening request (a human turn) then turns [(who, text)].
# Returns: the Session as saved.
def session(tickets_root: Path, objective: str, turns=(), *, sid: str = "", ticket_path="",
            versions=(), **kw) -> spec_session.Session:
    s = spec_session.Session(session_id=sid or spec_session.new_session_id(),
                             objective=objective, ticket_path=str(ticket_path or ""),
                             ticket_versions=[dict(v) for v in versions], **kw)
    spec_session.append(s, "human", objective, request_id="r-open-" + s.session_id)
    for n, (who, text) in enumerate(turns):
        spec_session.append(s, who, text,
                            request_id=f"r{n}-{s.session_id}" if who == "human" else "")
    spec_session.save(s, tickets_root)
    return s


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


# Writes a run's audit log: run_start (objective, ticket_path), the session link when sid is
#   given, then each event of evs (harness.record.events instances), one write.
# Returns: the run folder.
def run(runs_root: Path, run_id: str, *, sid: str = "", objective: str = "o",
        ticket_path: str = "", evs=(), start: dict | None = None) -> Path:
    d = Path(runs_root) / run_id
    d.mkdir(parents=True, exist_ok=True)
    recs = [events.RunStart(**{**_START, "objective": objective,
                               "ticket_path": str(ticket_path), **(start or {})})]
    if sid:
        recs.append(events.SpecSessionLinked(ticket_path=str(ticket_path), session_id=sid,
                                             file="spec_session.jsonl"))
    recs += list(evs)
    more(d, *recs)
    return d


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
