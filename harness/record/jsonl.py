# harness/record/jsonl.py
# Purpose: Reads and appends the JSON Lines run artifacts with one parsing contract for every log.
# Used by: harness.record.{audit,conversation_trash,library,run_dirs},
#   harness.host.{apply,deliverables,journal,needs_you},
#   harness.haskap_agents.{activity,driving,groupchat,ledger,workspace}, harness.crews.runs,
#   harness.providers.model_evidence, harness.runtime.risk_checker,
#   harness.ui.{conversation_care,go_back,host_runs,result_view,run_changes,run_finish}.
# Every *.jsonl the harness writes (audit, spans, proxy, hooks) is appended one
# whole line at a time, newline last, so the newline is the commit point. A final line with no newline is an incomplete write
# (being appended now, or cut off by a crash): it is never returned as a record and is
# reported as `incomplete`. `append` is the one writer: it never follows a symlink, writes a
# leading newline first when the file does not already end in one (so a torn final line can
# never absorb the next record), and fsyncs. A newline-terminated line that is not a JSON object is a
# corrupt record: the strict readers stop with CorruptRecord naming the line, so every
# strict reader of a file agrees on it (read_tolerant is for display only). Blank lines
# are skipped. Symlinks, FIFOs and size limits are read_text_safely's job.

from __future__ import annotations

import errno
import json
import os
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock

# The records of a file as Python data (harness/platform/shared/native/src/record/jsonl.rs).
_native = native.part("jsonl")

# Far above any real run's artifacts; low enough that a planted multi-GB file
# cannot take the UI's memory with it.
MAX_ARTIFACT = 128 << 20


# Reads a run artifact's text the way the host must read files agents could have
#   written: never through a symlink (O_NOFOLLOW), never from a FIFO or device, never
#   more than `cap` bytes.
# Returns: The text, decoded as UTF-8 with invalid bytes replaced.
# Errors: FileNotFoundError when absent; OSError for a symlink or anything that is not a
#   regular file; ValueError when larger than `cap` (or it grew past `cap` while read);
#   PermissionError when access stays refused.
# Side effects: On PermissionError for a file under one of the harness's roots, restores
#   owner access once (harness.record.reclaim.after_denied) and retries: a confined agent
#   can change a record's mode although Landlock refuses it the content.
def read_text_safely(path: Path, *, cap: int = MAX_ARTIFACT) -> str:
    return _native.read_text(path, cap)


# Writes all of data to fd, going on after a short write.
# Errors: OSError from the write; OSError (ENOSPC) when a write takes no bytes.
def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        if n <= 0:
            raise OSError(errno.ENOSPC, "a write took no bytes")
        view = view[n:]


# Appends one record to a JSONL artifact as a single whole line, newline last (the newline
#   is the commit point every reader agrees on). The file (and its directory) is created if
#   absent. When the file does not already end in a newline (a torn write cut off by a
#   crash), a leading newline is written first, so the torn final line keeps its own line and
#   cannot swallow this record. The write is fsynced before returning. With lock=True,
#   an exclusive file lock covers the last-byte check through the final sync.
# Errors: OSError when the path is a symlink (O_NOFOLLOW), a FIFO or device, or otherwise
#   not writable.
# Side effects: creates the parent directory; one fsynced append.
def append(path: Path, rec: dict, *, lock: bool = False) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(rec, sort_keys=True, default=str)
    # O_RDWR (not O_WRONLY) so the last byte can be read back; O_APPEND still forces every
    # write to the end, so a concurrent append cannot be overwritten.
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(p, flags | getattr(os, "O_BINARY", 0), 0o600)
    try:
        if lock:
            file_lock.flock(fd, file_lock.LOCK_EX)
        size = os.fstat(fd).st_size
        prefix = "\n" if size and file_lock.pread(fd, 1, size - 1) != b"\n" else ""
        write_all(fd, (prefix + body + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


# A completed line that is not a JSON object; `where` names the file and `line` its
# 1-based line number.
class CorruptRecord(ValueError):
    # Builds the message "<where>: line <line> <why>".
    def __init__(self, where: str, line: int, why: str) -> None:
        self.where, self.line = where, line
        super().__init__(f"{where}: line {line} {why}")


# The completed records of a log and whether an incomplete write follows them.
@dataclass(frozen=True)
class Parsed:
    records: list[dict]
    # A final line with no newline: being written now, or cut off by a crash.
    incomplete: bool = False


# Parses JSONL text (or a file's bytes) strictly; blank lines are skipped.
# Returns: Parsed(records, incomplete) where incomplete means a final line with no newline.
# Errors: CorruptRecord for a completed line that is not JSON or not a JSON object.
def parse(text: str | bytes, where: str = "<log>") -> Parsed:
    return Parsed(*_native.parse(text, where))


# Parses a file read with read_text_safely. A missing file is empty (an optional
#   artifact that was never started).
# Returns: Parsed; Parsed([]) for a missing file.
# Errors: ValueError for a symlink, FIFO, device or other unreadable file and for a file
#   past `cap`; CorruptRecord through parse.
def read(path: Path, *, cap: int = MAX_ARTIFACT) -> Parsed:
    try:
        return Parsed(*_native.read(Path(path), cap))
    except FileNotFoundError:
        return Parsed([])
    except OSError as exc:
        # A symlink (ELOOP from O_NOFOLLOW), FIFO or device where an artifact
        # should be: not a missing artifact, an unreadable one.
        raise ValueError(f"{path}: {exc.strerror or exc}") from None


# Returns: The completed records in a file (see `read` and `parse` for the errors).
def read_jsonl(path: Path) -> list[dict]:
    return read(path).records


# Returns: read_jsonl's of a run's own record (audit.jsonl), without the files and log lines its entries'
#   work gave as it went (adapter_signal: most of a long run's record; the live view shows them). For a
#   page that asks again and again: only what was added since the last time is read
#   (harness/platform/shared/native/src/record/rows.rs).
# Errors: read_jsonl's.
def read_steps(path: Path) -> list[dict]:
    lines = native.part("rows").steps(path, MAX_ARTIFACT)
    if lines is not None:
        try:
            return [json.loads(line) for line in lines]
        except (ValueError, RecursionError):
            pass                        # Said by the whole record's reader, with its line.
    return [r for r in read_jsonl(path) if r.get("event") != "adapter_signal"]


# Returns: The records of run ``folder``'s audit.jsonl as read_steps gives them, [] when they cannot be
#   read. They are kept for the runs asked about last, so that a look reads what was added since: whoever
#   asks changes none of them.
def run_steps(folder: Path) -> list[dict]:
    return native.part("run_steps").rows_of(Path(folder), MAX_ARTIFACT)


# A file read to be shown, not trusted: every completed record that parses and each line
# that does not, named. `problems` is [{"line": n, "why": ...}] for completed lines that
# are not JSON objects; `lines` is the line number of each returned record;
# `incomplete` is an unfinished last line; `unreadable` says why the whole file could
# not be read (a symlink, a device, more than the cap); `missing` that it does not
# exist. Nothing is repaired or rewritten.
@dataclass(frozen=True)
class Tolerant:
    records: list[dict]
    problems: list[dict]
    lines: list[int]
    incomplete: bool = False
    missing: bool = False
    unreadable: str = ""

    # True when a line did not parse or the file could not be read.
    @property
    def damaged(self) -> bool:
        return bool(self.problems or self.unreadable)


# Like `parse` but continues past a line that is not a JSON object, recording it in `problems`.
# Returns: Tolerant (never raises for the text's content).
def parse_tolerant(text: str) -> Tolerant:
    return Tolerant(*_native.parse_tolerant(text))


# Reads a file's records for display.
# Returns: Tolerant: `missing` set for an absent file, `unreadable` set for a symlink,
#   device, oversized or otherwise unreadable file. Never raises for the state of the file.
def read_tolerant(path: Path, *, cap: int = MAX_ARTIFACT) -> Tolerant:
    try:
        return Tolerant(*_native.read_tolerant(Path(path), cap))
    except FileNotFoundError:
        return Tolerant([], [], [], missing=True)
    except (OSError, ValueError) as exc:
        why = getattr(exc, "strerror", None) or str(exc)
        return Tolerant([], [], [], unreadable=str(why))
