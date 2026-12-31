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

from __future__ import annotations

import contextlib
import json
import os
import threading
from pathlib import Path

from harness.paths import guard_write
from harness.platform import native
from harness.record import events
from harness.record.events import AuditEvent
from harness.record.jsonl import MAX_ARTIFACT, parse, read_jsonl, write_all
from harness.runtime import file_lock


# Opens the log once for appending and reading (O_APPEND, O_NOFOLLOW, created with `mode`).
# Returns: The file descriptor.
# Errors: PermissionError when access is refused and harness.record.reclaim.after_denied
#   cannot restore owner access (it is retried once after a restore); other OSError from os.open.
def _open_held(path: Path, mode: int) -> int:
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | file_lock.CLOEXEC | file_lock.NOFOLLOW
    try:
        return os.open(path, flags | file_lock.BINARY, mode)
    except PermissionError:
        from harness.record.reclaim import after_denied

        if not after_denied(path):
            raise
        return os.open(path, flags | file_lock.BINARY, mode)


# Returns: The whole file's text read through `fd` from offset 0 (invalid UTF-8 replaced).
# Errors: ValueError when the file is larger than jsonl.MAX_ARTIFACT.
def _read_held(fd: int) -> str:
    size = os.fstat(fd).st_size
    if size > MAX_ARTIFACT:
        raise ValueError(f"record is {size} bytes, more than {MAX_ARTIFACT}")
    return file_lock.pread(fd, size, 0).decode("utf-8", errors="replace")


# The logs this thread wrote to within together(), by id; None outside it.
_WRITTEN = threading.local()


# Within the block, what this thread records is written at once, and the disk is waited for once, at its end, rather than
# at each event: a thousand files that a step wrote are a thousand events. Blocks nest: the outermost one waits.
# Errors: OSError from that wait.
@contextlib.contextmanager
def together():
    if getattr(_WRITTEN, "logs", None) is not None:
        yield
        return
    logs: dict[int, AuditLog] = {}
    _WRITTEN.logs = logs
    try:
        yield
    finally:
        _WRITTEN.logs = None
        for log in logs.values():
            log.sync()


# Append-only JSONL log for one run at <root>/<run_id>/audit.jsonl. Writes are serialized
# by a lock; the descriptor is opened on the first write and kept for later writes and
# reads. The first write of each AuditLog object trims an unterminated last line.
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
        self._fd: int | None = None

    # Cuts an unterminated last line (a write a crashed process never finished) back to the
    #   last completed record. Only an incomplete write is cut: it was never a record, and
    #   appending after it would leave it mid-file, where harness.record.jsonl calls it corrupt.
    # Returns: The number of bytes cut; 0 when the file is missing, empty or ends with a newline.
    # Errors: PermissionError when access stays refused after harness.record.reclaim.after_denied.
    # Side effects: Truncates the log file.
    def _discard_incomplete_tail(self) -> int:
        cut = native.part("jsonl").cut_unfinished
        try:
            try:
                return cut(self.path)
            except PermissionError:
                from harness.record.reclaim import after_denied

                if not after_denied(self.path):
                    raise
                return cut(self.path)
        except FileNotFoundError:
            return 0

    # Appends one event as a JSON line and fsyncs it (within together(), at its end).
    # Inputs: event must be an AuditEvent; it is serialized with event.to_record(run_id).
    # Errors: TypeError for anything that is not an AuditEvent; OSError from the write or fsync.
    # Side effects: On this object's first write, cuts an incomplete last line and writes an
    #   IncompleteRecordDiscarded event before the event. Opens and keeps the descriptor.
    def record(self, event: AuditEvent) -> None:
        if not isinstance(event, AuditEvent):
            raise TypeError(
                f"audit.record takes an AuditEvent, not {type(event).__name__}; "
                "every event's shape is declared in harness.record.events"
            )
        lines = [json.dumps(event.to_record(self.run_id), ensure_ascii=False)]
        with self._lock:
            if not self._tail_checked:
                cut = self._discard_incomplete_tail()
                self._tail_checked = True       # only once the tail is known to be clean
                if cut:
                    lines.insert(0, json.dumps(events.IncompleteRecordDiscarded(
                        bytes=cut).to_record(self.run_id), ensure_ascii=False))
            # Append + fsync so a crash mid-run keeps the trail. The descriptor
            # is opened once and kept, for reading too: permissions are checked
            # at open, and a confined process may chmod a file it cannot write
            # (Landlock does not govern metadata), which would otherwise stop
            # the record and every read of it during the run.
            if self._fd is None:
                self._fd = _open_held(self.path, 0o644)
            write_all(self._fd, "".join(line + "\n" for line in lines).encode("utf-8"))
            logs = getattr(_WRITTEN, "logs", None)
            if logs is None:
                os.fsync(self._fd)
            else:
                logs[id(self)] = self

    # Waits until what was written is on the disk. Errors: OSError.
    def sync(self) -> None:
        with self._lock:
            if self._fd is not None:
                os.fsync(self._fd)

    # Returns: The completed records as dicts (harness.record.jsonl rules). While this log
    #   holds a descriptor, reads through it, so a mode changed under the run does not stop
    #   the run reading its own record. The typed view is harness.record.events.parse_all.
    # Errors: harness.record.jsonl.CorruptRecord (a ValueError) for a completed line that is
    #   not a JSON object; ValueError for a file past MAX_ARTIFACT or not a regular file.
    def entries(self) -> list[dict]:
        with self._lock:
            fd = self._fd
            if fd is not None:
                return parse(_read_held(fd), str(self.path)).records
        return read_jsonl(self.path)

    # Closes the held descriptor, if any. A later record opens it again; entries reads the
    # file by its path until then.
    def close(self) -> None:
        with self._lock:
            fd, self._fd = self._fd, None
        if fd is not None:
            try:
                if (getattr(_WRITTEN, "logs", None) or {}).pop(id(self), None) is not None:
                    os.fsync(fd)
            finally:
                os.close(fd)

    # Closes the held descriptor when the log is no longer referenced: a log made for a few
    # writes (a UI's event, a test's record) never keeps one open for the process's life.
    def __del__(self) -> None:
        fd = getattr(self, "_fd", None)
        if fd is not None:
            self._fd = None
            try:
                os.close(fd)
            except OSError:
                pass
