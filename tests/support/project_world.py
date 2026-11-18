# tests/support/project_world.py
# Purpose: Synthetic project records for the project context tests: projects, earlier conversations (with an accepted task and the run started from it), runs with measurements, and a Task Planner stand-in on the Claude subscription that reads the PROJECT CONTEXT it is given and cites it.
# Used by: tests/journeys/test_project_context_journeys.py, tests/ui/test_project_context_ui.py.
# Every record is written into the test's own tickets and runs folders by the product's own
# writers (harness.decide.spec_session, harness.decide.ticket_doc, harness.decide.conversations,
# harness.record.events through tests/support/audit_fixture.py). The stand-in answers through
# tests/support/claude_standin.py (the pinned Claude Code against a local Anthropic stand-in), so
# the turn runs in the real sandboxed spec-turn child with its supervisor. No provider is reached.

from __future__ import annotations

import re
from pathlib import Path

from harness.decide import conversations as conv
from harness.decide import spec_session, ticket_doc
from harness.models import Ticket
from harness.record import events
from tests.support import audit_fixture as af
from tests.support.planner_world import SETUP, text_of

# A PROJECT CONTEXT line: "- [K1a2b3c] ..." (harness.context.project_context.render_block).
REF_LINE = re.compile(r"^- \[(K[0-9a-f]{6,})\](.*)$", re.MULTILINE)


# Returns: the id of a new project named name in the tickets folder root.
def project(root: Path, name: str) -> str:
    return conv.create_project(root, name)["id"]


# Saves an earlier conversation sid of the person's objective and the Task Planner's replies
# (each a string), in project pid when given; with ticket (a Ticket), the accepted task written
# beside it as the conversation's task.
# Returns: the task file's path, or None without a ticket.
def conversation(root: Path, sid: str, objective: str, *, pid: str = "", replies=(),
                 people=(), ticket: Ticket | None = None, repo: str = "") -> Path | None:
    s = spec_session.Session(session_id=sid, objective=objective, repo_path=repo)
    spec_session.append(s, "human", objective)
    for i, reply in enumerate(replies):
        spec_session.append(s, "spec", reply)
        if i < len(people):
            spec_session.append(s, "human", people[i])
    path = None
    if ticket is not None:
        path = ticket_doc.write(ticket, Path(root))
        s.ticket_path, s.status = str(path), "ready"
    spec_session.save(s, root)
    if pid:
        conv.set_project(root, sid, pid)
    return path


# Returns: a ready task T-<n> about problem with the acceptance criteria acs.
def task(n: int, problem: str, acs: tuple[str, ...], files=("src/export.py",)) -> Ticket:
    return Ticket(id=f"T-{n:03d}", problem=problem, expected_files=tuple(files),
                  definition_of_done=" ".join(f"{i}. {a}" for i, a in enumerate(acs, 1)),
                  acceptance_criteria=acs)


# Writes run run_id of conversation sid in runs_root, started from task file ticket_path (the
# person's acceptance of that task version), ended, with extra audit records.
# Returns: the run folder.
def run(runs_root: Path, run_id: str, sid: str, ticket_path: Path | None, *extra,
        objective: str = "o") -> Path:
    d = Path(runs_root) / run_id
    recs = [af.run_start(objective=objective, ticket_path=str(ticket_path or "")),
            events.SpecSessionLinked(ticket_path=str(ticket_path or ""), session_id=sid,
                                     file="spec_session.jsonl"),
            *extra, af.outcome("ready_for_pr"), af.run_end()]
    af.write(d, *recs)
    return d


# Returns: a Measurement record of metric name=value measured by Haskap for a candidate, with how
#   it was measured (command, commit, seed, environment).
def measurement(name: str, value: float, *, mid: str = "m-1", commit: str = "1a2b3c4d5e6f",
                command: str = "bench", seed: int = 7) -> events.Measurement:
    return events.Measurement(ticket_id="T-001", measurement_id=mid, purpose="candidate",
                              commit=commit, command_id=command, protected_sha256="0" * 64,
                              seed=seed, env_sha256="e" * 64, metrics={name: value},
                              exit_code=0, seconds=1.5, raw_ref=f"loop/measurements/{mid}/")


# The PROJECT CONTEXT lines of a request text: {ref: the rest of its line}.
def refs_in(text: str) -> dict[str, str]:
    block = text.split("PROJECT CONTEXT", 1)[-1] if "PROJECT CONTEXT" in text else ""
    return {m.group(1): m.group(2) for m in REF_LINE.finditer(block)}


# Scripts the Claude stand-in as a Task Planner that reads its PROJECT CONTEXT: decide(text,
# refs) returns its answer fields (harness.agents.schemas.SpecOut), or a tool call
# {"tool", "input"} the stand-in makes instead, where text is the whole request and refs its
# PROJECT CONTEXT lines. Every request text is appended to seen, and the names of the tools each
# request offered to tools when given.
def planner(plan, decide, seen: list, tools: list | None = None) -> None:
    from tests.support.claude_standin import answer_schema
    from tests.support.plan_standin import fill

    # Answers one request of the stand-in (n, the request number, unused).
    def answer(body, n):
        text = text_of(body)
        seen.append(text)
        if tools is not None:
            tools.append(sorted(str(t.get("name") or t.get("type") or "")
                                for t in body.get("tools") or []))
        got = decide(text, refs_in(text))
        if "tool" in got:
            return got
        fields = {"ready": False, "reply": "", "ticket": None, "setup": None, "notes": "",
                  "refusal": "", "context_used": [], **got}
        return {"structured": fill(fields, answer_schema(body))}

    plan.world.reply = answer


# Returns: ready answer fields for a task that cites the given refs for every role.
def ready(ticket: dict, *refs: str, reply: str = "Ticket ready.") -> dict:
    return {"ready": True, "reply": reply, "ticket": ticket, "setup": SETUP,
            "context_used": [{"ref": r, "roles": ["all"], "why": "relied on"} for r in refs]}
