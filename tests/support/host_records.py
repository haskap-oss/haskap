# tests/support/host_records.py
# Purpose: Writes a host run's records as the LangGraph host and the UI write them, for tests
#   that read a run's folder (project context, the Library, whether a run is going, Trash):
#   its audit log (strict events, harness.record.events), host/run.json, host/workflow.json,
#   host/status.json, host/live.json, this window's started.json and decisions.jsonl beside
#   the runs (<root>/.ui/<run id>/), output files, and a conversation with Haskap's record
#   naming the runs its plan started.
# Used by: tests/context/test_host_run_context.py, tests/record/test_run_dirs.py,
#   tests/record/test_unified_library.py, tests/ui/test_conversation_trash.py,
#   tests/ui/test_project_context_ui.py.

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from harness.record import events

# A plan's workflow as harness.haskap_agents.planner.plan_to_workflow writes it (one step, then
# Haskap's checks, then the person's decision), for the task given.
GOAL = "Add a CSV export endpoint to the service."


# Returns: The workflow (haskap-host/1 data) of a one-step plan: step "report" (entry
#   "researcher") given the goal, what a finished result shows (done) and the kill criteria.
def plan_workflow(goal: str = GOAL, done: tuple[str, ...] = (), kill: tuple[str, ...] = (),
                  title: str = "CSV export") -> dict:
    task = goal + "\n\nThis step: Write the report" + (
        f"\n\nA finished result shows: {'; '.join(done)}" if done else "")
    return {"format": "haskap-host/1", "name": title, "description": goal, "start": "report",
            "max_steps": 8,
            "nodes": [{"id": "report", "type": "entry", "label": "Write the report",
                       "entry": "researcher", "entry_point": "report", "task": task},
                      {"id": "check", "type": "check", "label": "Haskap's checks",
                       "of": ["report"], "kinds": [], "kill_criteria": list(kill)},
                      {"id": "approve", "type": "person", "label": "Your decision",
                       "of": ["report"], "question": "Is this what you asked for?"},
                      {"id": "blocked", "type": "end", "outcome": "external_blocker"}],
            "edges": [{"from": "report", "to": "check", "when": ["completed"]},
                      {"from": "report", "to": "blocked"},
                      {"from": "check", "to": "approve", "when": ["passed"]},
                      {"from": "check", "to": "blocked"},
                      {"from": "approve", "to": "end", "when": ["accept"]},
                      {"from": "approve", "to": "report", "when": ["revise"], "max": 2},
                      {"from": "approve", "to": "blocked"}]}


def _json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


# Writes host run rid under root: its run.json (goal, started, repo), workflow (wf), the audit log
#   (a run_start, then each of evs: harness.record.events instances), status.json (status, when
#   given), live.json naming pid (when given), started.json naming the conversation with Haskap
#   whose plan started it (conversation; purpose for a background run) and decisions.jsonl (each
#   of decisions: {"ts", "decision", "note"}); files are written in the run folder
#   ({relative path: text}).
# Returns: the run folder.
def write_run(root: Path, rid: str, *, goal: str = GOAL, wf: dict | None = None,
              evs: tuple = (), status: dict | None = None, pid: int | None = None,
              conversation: str = "", purpose: str = "", decisions: tuple = (),
              files: dict | None = None, started: str = "2026-12-01T10:00:00+00:00",
              repo: str = "") -> Path:
    d = Path(root) / rid
    host = d / "host"
    host.mkdir(parents=True, exist_ok=True)
    _json(host / "run.json", {"run_id": rid, "goal": goal, "started": started, "repo": repo,
                              "model": "anthropic/claude-haiku-5-5"})
    _json(host / "workflow.json", wf or plan_workflow(goal))
    for rel, text in (files or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    recs = [events.RunStart(objective=goal, ticket_path="", config="", resumed_from=""), *evs]
    with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(e.to_record(rid)) + "\n" for e in recs)
    if status is not None:
        _json(host / "status.json", {"run_id": rid, **status})
    if pid is not None:
        _json(host / "live.json", {"pid": pid, "since": started})
    ui = Path(root) / ".ui" / rid
    rec = {"run_id": rid, "purpose": purpose, "works_on": "project"}
    if conversation:
        rec["plan"] = {"conversation": conversation, "task_version": 1, "workflow": "plan",
                       "title": (wf or {}).get("name") or ""}
    _json(ui / "started.json", rec)
    if decisions:
        with open(ui / "decisions.jsonl", "a", encoding="utf-8") as fh:
            fh.writelines(json.dumps({"node": "", **x}) + "\n" for x in decisions)
    return d


# Appends evs (harness.record.events instances) to run folder d's audit log.
def append(d: Path, *evs) -> None:
    with open(Path(d) / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(e.to_record(Path(d).name)) + "\n" for e in evs)


# Returns: The sha256 of text (as an output's record holds it).
def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# Returns: An adapter_finished of step node with the outputs ({name: (kind, path, text)}).
def finished(node: str, outputs: dict, *, status: str = "completed", detail: str = "",
             entry: str = "researcher") -> events.AdapterFinished:
    return events.AdapterFinished(
        ticket_id="t", state=node, entry_id=entry, entry_point="report", status=status,
        detail=detail, grant_id="g-1",
        outputs=[{"name": n, "kind": k, "path": p, "sha256": sha(t)}
                 for n, (k, p, t) in outputs.items()])


# Writes (or rewrites) conversation with Haskap cid's record in the conversations folder
#   (harness.haskap_agents.conversation.store) with the runs its plan started.
# Returns: cid.
def planner(cid: str, runs: tuple[str, ...] = (), request: str = "Export the data as CSV.") -> str:
    from harness.haskap_agents import conversation

    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    _json(folder / f"{cid}.json", {
        "id": cid, "kind": "planner", "version": 1, "request": request, "messages": [],
        "runs": [{"run_id": r, "at": 1.0} for r in runs], "created": 1.0, "updated": 1.0,
        "state": "open"})
    return cid


# Returns: This process's id (a live process a run's live.json can name).
def live_pid() -> int:
    return os.getpid()


# Records the file at run_dir/path as output name (of kind) of step node, the way a host run's
# audit log holds a step's outputs (adapter_finished), making run_dir a host run when it is
# not one yet; the Library lists it (harness.record.library.run_outputs).
def output(run_dir: Path, *, name: str, kind: str, path: str, node: str = "build") -> None:
    run_dir = Path(run_dir)
    if not (run_dir / "host" / "run.json").is_file():
        _json(run_dir / "host" / "run.json", {"run_id": run_dir.name, "goal": "",
                                              "started": "2026-12-01T10:00:00+00:00"})
    data = (run_dir / path).read_bytes()
    append(run_dir, events.AdapterFinished(
        ticket_id="t", state=node, entry_id="researcher", entry_point="report",
        status="completed", grant_id="g-1",
        outputs=[{"name": name, "kind": kind, "path": path,
                  "sha256": hashlib.sha256(data).hexdigest()}]))
