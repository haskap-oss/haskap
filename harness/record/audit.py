# harness/record/audit.py
# Purpose: Writes and reads a run's append-only audit trail (audit.jsonl).
# Used by: harness.host.{cli,publish}, harness.runtime.proxy, scripts.live_steering.
# Records are written as JSON Lines as they happen, not assembled at the end, so a
# crashed run still leaves a usable trail. Every record is an event class declared in
# harness.record.events: `record` takes the event object, so what lands in the file has
# the shape the class declares (that module states the conventions: `ts` is when the
# thing happened, one name per concept, one event per fact).
# Attribution (which opaque candidate belongs to which builder and model) is recorded
# here on `build` and on build spans in spans.jsonl. Both files are under the run
# directory, outside every agent's working copy; reviewer blindness concerns what
# reaches a reviewer's packet and snapshot, not what an operator can read afterwards.
# This file is plain append with no hash chain.
#
# A record is in the file, for every reader, as `record` returns. Most are safe from a power
# cut by then too. Those that only tell what has happened (LATER) get safe beside the run
# (`disk`, harness/platform/shared/native/src/record/disk_line.rs): nothing is done on their
# ground, and what may not be done before they are safe (an entry's program starts, a person
# is asked or told the run ended) waits for all of them at once.

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from harness.paths import guard_write
from harness.platform import native
from harness.record import events
from harness.record.events import AuditEvent
from harness.record.jsonl import MAX_ARTIFACT, parse, read_jsonl
from harness.runtime import file_lock

# The events the run does not wait for to be safe on the disk: they tell what has happened, and
# what follows on them waits by itself.
LATER = (events.RunStart, events.HostModifiers, events.HostStarted, events.HostStep, events.HostRoute,
         events.HostExtracted, events.HostSkillsOffered, events.HostResultCheck,
         events.AdapterFinished, events.AdapterSignal, events.AdapterGrantRevoked)
# So are these of an entry's controls (AdapterControl.control): what its sandbox was given and what it
# used. Every other one (an account's key put in a request, a connection let in, a pause) waits.
LATER_CONTROLS = frozenset({"grant_isolation", "hosts_allowed", "memory_limit", "memory_used", "model_cache",
                            "plan_place", "plan_place_taken", "requests_counted"})


# Returns: What `open_it` gives, called again once when access is refused and
#   harness.record.reclaim.after_denied restored the owner's access to `path`.
# Errors: PermissionError when it cannot; `open_it`'s others.
def _reclaimed(path: Path, open_it):
    try:
        return open_it()
    except PermissionError:
        from harness.record.reclaim import after_denied

        if not after_denied(path):
            raise
        return open_it()


# Opens a log once for appending and reading (O_APPEND, O_NOFOLLOW, created with `mode`), for the
#   proxy's own logs (harness/platform/shared/native/src/runtime/proxy_state.rs).
# Returns: The file descriptor. Errors: _reclaimed's.
def _open_held(path: Path, mode: int) -> int:
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | file_lock.CLOEXEC | file_lock.NOFOLLOW
    return _reclaimed(path, lambda: os.open(path, flags | file_lock.BINARY, mode))


# Returns: Whether the run may go on before `event` is safe on the disk.
def _may_wait(event: AuditEvent) -> bool:
    return isinstance(event, LATER) or (isinstance(event, events.AdapterControl)
                                        and event.control in LATER_CONTROLS)


# Append-only JSONL log for one run at <root>/<run_id>/audit.jsonl. Writes are serialized
# by a lock; the file is opened on the first write and kept open for later writes and
# reads. The first write of each AuditLog object trims an unterminated last line.
# `disk` is the line its records get safe in; a run puts the other files it writes in it too.
class AuditLog:
    # Side effects: Creates the run directory <root>/<run_id> when missing.
    # Errors: harness.paths.RealDataRefused under a test, before the directory is made,
    #   when it is outside the test's own root.
    def __init__(self, root: Path, run_id: str) -> None:
        self.run_id = run_id
        self.dir = Path(root) / run_id
        guard_write(self.dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "audit.jsonl"
        self._lock = threading.Lock()
        self._tail_checked = False
        self.disk = native.part("disk_line").DiskLine()
        self._held = None

    # Cuts an unterminated last line (a write a crashed process never finished) back to the
    #   last completed record. Only an incomplete write is cut: it was never a record, and
    #   appending after it would leave it mid-file, where harness.record.jsonl calls it corrupt.
    # Returns: The number of bytes cut; 0 when the file is missing, empty or ends with a newline.
    # Errors: PermissionError when access stays refused after harness.record.reclaim.after_denied.
    # Side effects: Truncates the log file.
    def _discard_incomplete_tail(self) -> int:
        try:
            return _reclaimed(self.path, lambda: native.part("jsonl").cut_unfinished(self.path))
        except FileNotFoundError:
            return 0

    # Appends one event as a JSON line; it is safe on the disk before this returns, or soon after for
    #   one of LATER (all of it once `disk` was waited for).
    # Inputs: event must be an AuditEvent; it is serialized with event.to_record(run_id).
    # Errors: TypeError for anything that is not an AuditEvent; OSError from the write or a flush,
    #   also one of an earlier event that was not waited for.
    # Side effects: On this object's first write, cuts an incomplete last line and writes an
    #   IncompleteRecordDiscarded event before the event. Opens the file and keeps it open.
    def record(self, event: AuditEvent) -> None:
        if not isinstance(event, AuditEvent):
            raise TypeError(
                f"audit.record takes an AuditEvent, not {type(event).__name__}; "
                "every event's shape is declared in harness.record.events"
            )
        lines = [json.dumps(event.to_record(self.run_id), ensure_ascii=False)]
        later = _may_wait(event)
        with self._lock:
            if not self._tail_checked:
                cut = self._discard_incomplete_tail()
                self._tail_checked = True       # only once the tail is known to be clean
                if cut:
                    lines.insert(0, json.dumps(events.IncompleteRecordDiscarded(
                        bytes=cut).to_record(self.run_id), ensure_ascii=False))
            # The file is opened once and kept, for reading too: permissions are checked
            # at open, and a confined process may chmod a file it cannot write
            # (Landlock does not govern metadata), which would otherwise stop
            # the record and every read of it during the run.
            if self._held is None:
                self._held = _reclaimed(self.path, lambda: self.disk.open(self.path, 0o644))
            # (What is no text, a file's name for one, stays in its line as JSON's \udcXX for each such
            # byte, which every reader has back as Python had it.)
            self._held.append("".join(line + "\n" for line in lines).encode("utf-8", "backslashreplace"), later)
        if not later:
            # (Without the lock: who records meanwhile shares the flush, or the next.)
            self.disk.wait()

    # Returns: The completed records as dicts (harness.record.jsonl rules). While this log
    #   holds a descriptor, reads through it, so a mode changed under the run does not stop
    #   the run reading its own record. The typed view is harness.record.events.parse_all.
    # Errors: harness.record.jsonl.CorruptRecord (a ValueError) for a completed line that is
    #   not a JSON object; ValueError for a file past MAX_ARTIFACT or not a regular file.
    def entries(self) -> list[dict]:
        with self._lock:
            held = self._held
        if held is not None:
            return parse(held.read(MAX_ARTIFACT), str(self.path)).records
        return read_jsonl(self.path)

    # Closes the held file, if any. A later record opens it again; entries reads the
    # file by its path until then.
    def close(self) -> None:
        with self._lock:
            self._held = None
