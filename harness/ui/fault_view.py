# harness/ui/fault_view.py
# Purpose: Describes a run that Haskap itself stopped (a harness fault) or that refused to start, from its records.
# Used by: harness.ui.execution, harness.ui.reader, harness.ui.server.
#
# What the run page says when Haskap itself stopped a run (a harness fault) or the run
# refused to start, from the run's own records, read only. The run header shows a short
# account: that Haskap stopped, where, what is saved and whether it can be resumed. The
# original error, the paths it names and the evidence go into the header's technical
# details; the troubleshooting report keeps every record as written.

from __future__ import annotations

import json
import re
from pathlib import Path

from harness.record.statuses import (
    AGENT_RUN_FAILURES,
    RESUMABLE,
    RESUMABLE_WITH_APPROVAL,
)

# An absolute path an exception message quotes ('...' or "..."), as Python's
# OSError and most tracebacks print it.
_QUOTED_PATH = re.compile(r"""['"](/[^'"\n]{1,400})['"]""")


# Returns the JSON object lines of path; lines that are not JSON objects are skipped
# and an unreadable file gives [].
def _records(path: Path) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        return []
    return out


# Lists the candidates the run froze as bundles in working-state/index.jsonl.
# Returns: [{"round", "candidate_id", "commit", "snapshot"}], one per (round, candidate)
#   with the last record winning, sorted by round; only records whose bundle is a plain
#   file name that exists in working-state/ count.
def _saved_candidates(run_dir: Path) -> list[dict]:
    ws = run_dir / "working-state"
    seen: dict[tuple, dict] = {}
    for rec in _records(ws / "index.jsonl"):
        if rec.get("kind") != "candidate" or not rec.get("bundle"):
            continue
        if not (ws / str(rec["bundle"])).is_file() or "/" in str(rec["bundle"]):
            continue
        seen[(rec.get("round"), rec.get("candidate_id"))] = {
            "round": rec.get("round"), "candidate_id": rec.get("candidate_id"),
            "commit": str(rec.get("commit") or ""), "snapshot": rec.get("snapshot") or ""}
    return sorted(seen.values(), key=lambda x: (x["round"] or 0, str(x["candidate_id"])))


# Tells whether "harness resume" would accept the run by two of the checks harness.cli
# makes: the run kept conversations/, and its last ticket_outcome (if any) is a
# resumable status.
def resumable(run_dir: Path, audit: list[dict]) -> bool:
    if not (run_dir / "conversations").is_dir():
        return False
    outcomes = [e.get("status") for e in audit if e.get("event") == "ticket_outcome"]
    return not outcomes or outcomes[-1] in RESUMABLE | RESUMABLE_WITH_APPROVAL


# Describes a run that Haskap itself stopped.
# Inputs: status, when given, must be "run_failed" or None is returned.
# Returns: {"kind": "harness", "error", "outcome", "paths", "stage", "at", "saved",
#   "records", "resumable", "run_dir"} when the last run_failed record has an outcome
#   that is not an agent failure, "request_bound" or "refused"; otherwise None. "paths"
#   are the absolute paths the error message quotes, each once.
def fault_of(run_dir: Path, status: str | None = None) -> dict | None:
    run_dir = Path(run_dir)
    audit = _records(run_dir / "audit.jsonl")
    failed = [e for e in audit if e.get("event") == "run_failed"]
    if not failed or (status and status != "run_failed"):
        return None
    last = failed[-1]
    outcome = str(last.get("outcome") or "")
    if outcome in AGENT_RUN_FAILURES or outcome in ("request_bound", "refused"):
        # An agent's outcome, a request bound, or a recorded refusal to start
        # (``refused_of``): none of them is Haskap failing.
        return None
    error = str(last.get("detail") or "")
    paths = list(dict.fromkeys(m.group(1) for m in _QUOTED_PATH.finditer(error)))
    return {"kind": "harness", "error": error, "outcome": outcome, "paths": paths,
            "stage": last.get("stage") or "", "at": last.get("ts") or "",
            "saved": _saved_candidates(run_dir), "records": len(audit),
            "resumable": resumable(run_dir, audit), "run_dir": str(run_dir)}


# Describes a run whose record ends on a refusal to start (the last run_failed has
# outcome "refused": its definition, ticket or copy did not pass the run's own checks).
# Returns: {"detail", "stage", "at", "resumed_from", "worked", "saved"}, or None for any
#   other run. "worked" is true when any role started.
def refused_of(run_dir: Path) -> dict | None:
    run_dir = Path(run_dir)
    audit = _records(run_dir / "audit.jsonl")
    failed = [e for e in audit if e.get("event") == "run_failed"]
    if not failed or str(failed[-1].get("outcome") or "") != "refused":
        return None
    start = next((e for e in audit if e.get("event") == "run_start"), {})
    return {"detail": str(failed[-1].get("detail") or ""), "stage": failed[-1].get("stage") or "",
            "at": failed[-1].get("ts") or "", "resumed_from": str(start.get("resumed_from") or ""),
            "worked": any(e.get("event") == "role_started" for e in audit),
            "saved": _saved_candidates(run_dir)}
