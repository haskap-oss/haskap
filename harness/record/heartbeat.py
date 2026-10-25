# harness/record/heartbeat.py
# Purpose: Writes and reads heartbeat.json, a running process saying it is alive.
# Used by: harness.cli (prune), harness.github.drafts, harness.lifecycle, harness.ui.{reader,server},
#   scripts.demo_walkthrough.
# The audit log gets a line at stage boundaries, so a builder inside a long turn and a
# run killed outright both leave it silent. A thread rewrites one small file every few
# seconds while the process is alive and marks it ended on the way out. A thread, not
# an asyncio task, so a step that blocks the event loop (a test suite, a git command)
# does not stop it. It reports liveness only: no decision, replay or approval reads it
# (harness.record.operations).

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from harness.record.operations import HEARTBEAT_SECONDS

FILE_NAME = "heartbeat.json"


# Returns: The current UTC time as an ISO 8601 string.
def _now() -> str:
    return datetime.now(UTC).isoformat()


# Rewrites <run_dir>/heartbeat.json every `every` seconds from a daemon thread between
# start() and stop(). The body is run_id, pid, started, ts and ended.
class Heartbeat:
    # Sets up the heartbeat for one run; writes nothing until start().
    def __init__(self, run_dir: Path, run_id: str, *, every: float = HEARTBEAT_SECONDS) -> None:
        self.path = Path(run_dir) / FILE_NAME
        self.run_id = run_id
        self.every = every
        self.started = _now()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # Replaces the file atomically (writes heartbeat.tmp, then renames it over the file).
    # Side effects: Writes the file; OSError is ignored because liveness is advisory and a
    #   full disk must not end the run.
    def _write(self, *, ended: bool = False) -> None:
        body = {"run_id": self.run_id, "pid": os.getpid(), "started": self.started,
                "ts": _now(), "ended": ended}
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(body), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass  # liveness is advisory; a full disk must not end the run

    # Thread body: writes a heartbeat every `every` seconds until stop() sets the event.
    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            self._write()

    # Writes the first heartbeat and starts the daemon thread.
    # Returns: self.
    # Side effects: Creates the run directory when missing; starts a thread named "heartbeat".
    def start(self) -> Heartbeat:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write()
        self._thread = threading.Thread(target=self._loop, name="heartbeat", daemon=True)
        self._thread.start()
        return self

    # Stops the thread (waiting up to 2 s for it) and writes a final heartbeat with ended true.
    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._write(ended=True)


# Returns: The last heartbeat dict with `age` (seconds since its ts, at least 0) and
#   `ended` as a bool; None when the file is missing, unreadable, not JSON, not an
#   object or has no valid ts.
def read(run_dir: Path) -> dict | None:
    path = Path(run_dir) / FILE_NAME
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        ts = datetime.fromisoformat(str(body["ts"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(body, dict):
        return None
    return {**body, "age": max(0.0, time.time() - ts.timestamp()),
            "ended": bool(body.get("ended"))}


# Lists the runs under runs_root whose process may still be going: a heartbeat not
#   marked ended and younger than operations.LOST_AFTER_SECONDS. A run without a
#   heartbeat is not listed. Used to keep cleanup away from running runs, never to
#   decide an approval.
# Returns: Run directory names in sorted order; [] when runs_root cannot be listed.
def live_runs(runs_root: Path) -> list[str]:
    from harness.record.operations import LOST_AFTER_SECONDS

    out: list[str] = []
    try:
        dirs = sorted(p for p in Path(runs_root).iterdir() if p.is_dir())
    except OSError:
        return out
    for d in dirs:
        beat = read(d)
        if beat is not None and not beat["ended"] and beat["age"] < LOST_AFTER_SECONDS:
            out.append(d.name)
    return out
