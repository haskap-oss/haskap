# harness/host/journal.py
# Purpose: Journals a run's own operations (a loop run's, a host run's finished steps) so a resume never redoes finished work.
# Used by: harness.host.crew_step, harness.host.graph.
#
# Haskap's own operations in a loop run (loop/journal.jsonl), so a resumed run does
# not redo finished work. op_id is derived from (root run id, phase, state,
# iteration, kind, canonical inputs). An operation writes "started" before it acts
# and "finished" with its result after; both lines are safe on the disk as they are
# written, or, where the journal was given its run's disk line, soon after: the run then
# waits for that line before anything is done on their ground (harness.host.graph). A resumed run
# reads its lineage's journals: a finished operation is taken up (its recorded
# result returned, nothing done again). This module only records and reads; the
# engine decides what to do with a started but unfinished operation. The engine
# journals "call", "build_commit" and "measure" operations: an interrupted
# measure is run again in a fresh copy and recorded with rerun_of; an interrupted
# call or build_commit is made again. The kind sets below (IDEMPOTENT,
# EFFECT_CHECKED, NEVER_REPEATED) are not read by any other module. Appends and reads go
# through harness.record.jsonl, the one JSONL contract: a torn final line cannot absorb the
# next record, and a corrupt line is skipped rather than joined onto its neighbour or raised.

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.record import jsonl

FILE = Path("loop") / "journal.jsonl"
IDEMPOTENT = frozenset({"measure", "install", "check"})
EFFECT_CHECKED = frozenset({"build_commit", "integrate", "state_write", "call"})
NEVER_REPEATED = frozenset({"search", "fetch"})


# Returns the operation's id: the first 32 hex characters of the sha256 of its canonical
# JSON identity (root run, phase, state, iteration, kind, inputs).
def op_id(*, root_run_id: str, phase: int | str, state: str, iteration: int, kind: str,
          inputs: Any) -> str:
    body = json.dumps([root_run_id, str(phase), state, iteration, kind, inputs], sort_keys=True,
                      separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()[:32]


# Returns every readable record of the journal at path; [] when the file does not exist. A
# torn last line and a corrupt line are skipped (read_tolerant), so a resume reads exactly the
# records the engine's take-up read sees.
def _read(path: Path) -> list[dict]:
    return jsonl.read_tolerant(path).records


# This run's journal, reading its lineage's journals for take-up. State: the newest
# started and finished record of each operation id, and the ids taken up so far.
class Journal:
    # Reads lineage_dirs (given newest first; read oldest first) and then this run's own
    # journal, so the newest record of each operation wins. ``disk`` is the disk line of its run
    # (harness.record.audit.AuditLog.disk), when its lines may get safe in it. Writes nothing.
    def __init__(self, run_dir: Path, *, lineage_dirs: Iterable[Path] = (), disk=None):
        self.path = Path(run_dir) / FILE
        self._disk = disk
        self._finished: dict[str, dict] = {}
        self._started: dict[str, dict] = {}
        # The operations whose newest finished record is an earlier run's (lineage_dirs).
        self._earlier: set[str] = set()
        for d in [*reversed(list(lineage_dirs)), Path(run_dir)]:
            mine = Path(d) == Path(run_dir)
            for line in _read(Path(d) / FILE):
                oid = line.get("op_id")
                if not oid:
                    continue        # a corrupt line that still parsed as an object: no operation
                if line.get("event") == "started":
                    self._started[oid] = line
                elif line.get("event") == "finished":
                    self._finished[oid] = line
                    (self._earlier.discard if mine else self._earlier.add)(oid)
        self.taken_up: list[str] = []

    # Returns the finished record of operation oid, or None.
    def finished(self, oid: str) -> dict | None:
        return self._finished.get(oid)

    # Returns: True when operation oid finished in an earlier run of the lineage (its newest
    #   finished record is not this run's): what it left on disk, such as a worktree, went
    #   with that run.
    def by_earlier_run(self, oid: str) -> bool:
        return oid in self._earlier

    # Returns the started record of oid when it was started in this lineage and never
    # finished, else None.
    def interrupted(self, oid: str) -> dict | None:
        return self._started.get(oid) if oid not in self._finished else None

    # Appends one record: a line end first when the file was left torn, then the record, newline last.
    def _append(self, line: dict) -> None:
        if self._disk is None:
            jsonl.append(self.path, line)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(line, sort_keys=True, default=str)
        self._disk.append(self.path, f"{body}\n".encode(), wait=False)

    # Records "started" for operation oid before it acts.
    def start(self, oid: str, kind: str, **detail: Any) -> None:
        line = {"event": "started", "op_id": oid, "kind": kind,
                "at": datetime.now(UTC).isoformat(timespec="seconds"), **detail}
        self._append(line)
        self._started[oid] = line

    # Records "finished" with its result after the operation acted.
    def finish(self, oid: str, result: Any) -> None:
        line = {"event": "finished", "op_id": oid, "result": result,
                "at": datetime.now(UTC).isoformat(timespec="seconds")}
        self._append(line)
        self._finished[oid] = line

    # Returns the recorded result of a finished operation and notes it as taken up; None when
    # it has not finished (or its result was None).
    def take_up(self, oid: str) -> Any | None:
        done = self._finished.get(oid)
        if done is None:
            return None
        self.taken_up.append(oid)
        return done.get("result")
