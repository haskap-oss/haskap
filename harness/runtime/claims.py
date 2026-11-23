# harness/runtime/claims.py
# Purpose: Cross-process ticket claims (kernel flock), so two runs never build the same task at once.
# Used by: harness.cli, harness.runtime.record_scope.
# Cross-process ticket claims. The OpenHands SDK's ResourceLockManager is an in-process
# threading lock for parallel tool calls in one conversation; it does not coordinate
# between processes, so it cannot stop two builders claiming the same ticket. This does.
# A claim is an exclusive kernel flock on the task's claim file, held for as long as the
# Claim's descriptor is open. The kernel releases it when the holder exits, however it
# exits, so a run killed with SIGKILL frees its ticket at once. A pid or a time limit
# would not work: inside the sandbox's PID namespace runs share low pids, so a dead run's
# pid can look alive, and a time limit would let a second run break the claim of a live
# run that has been going longer. A claim file of the current form is never removed:
# removing a locked file and creating it again lets two processes lock two files with
# one name. What the file says (which run, since when) is for people; the lock is the
# claim. flock does not coordinate across machines, so a runs folder shared between
# hosts is not protected.
# A claim is keyed by the task's identity (identity_of: the sha256 of the ticket file the
# run started from, or of the ticket's content), with the ticket id kept in the file name
# for people, so tasks that share an id (the tasks conversations write are each T-1) do
# not block each other. A claim of the id-only form (<id>.claim.json) is still honoured
# while a live run holds it on the same task or on one that cannot be told, and removed
# once nothing holds it.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import file_lock


# Raised when another live run already holds the task's claim.
class TicketClaimed(RuntimeError):
    pass


# A held ticket claim. Frozen apart from _fd, the open descriptor that carries the flock
# (empty for a claim the supervisor holds), and _release, the callable that asks the
# supervisor to let go of a claim it holds for a sandboxed run. The lock lasts until
# release() or until the process exits.
@dataclass(frozen=True)
class Claim:
    ticket_id: str
    run_id: str
    pid: int
    created_at: float
    path: Path
    identity: str = ""
    _fd: list[int] = field(default_factory=list, repr=False, compare=False)
    # A claim the supervisor holds for a sandboxed run: how to let it go.
    _release: object = field(default=None, repr=False, compare=False)

    # Lets the ticket go: asks the supervisor to release (when it holds the claim), then
    # unlocks and closes the descriptor; unlock and close errors are ignored.
    # Calling it again closes nothing more; it sends another release request, which the
    # supervisor ignores once the claim is gone.
    def release(self) -> None:
        if callable(self._release):
            self._release()
        while self._fd:
            fd = self._fd.pop()
            with contextlib.suppress(OSError):
                file_lock.flock(fd, file_lock.UN)
            with contextlib.suppress(OSError):
                os.close(fd)


_IDENTITY = re.compile(r"[0-9a-f]{64}")


# Returns the task's identity for its claim.
# Inputs: file_sha256 is the sha256 of the ticket file the run started from
#   (run_start.ticket_sha256); ticket is used only without it.
# Returns: file_sha256 when given; else the sha256 of the ticket's content as compact,
#   key-sorted JSON (a ticket the run's own planner wrote has no file).
def identity_of(ticket, *, file_sha256: str = "") -> str:
    if file_sha256:
        return file_sha256
    return hashlib.sha256(json.dumps(ticket.model_dump(mode="json"), sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


# Returns the claim file for a task: <safe id>@<identity>.claim.json, or the id-only
# <safe id>.claim.json without an identity. The safe id keeps letters, digits and "-_.";
# any other character becomes "_".
def _claim_path(root: Path, ticket_id: str, identity: str = "") -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in ticket_id)
    # "@" is outside the characters an id keeps, so no id names another
    # task's claim, nor a claim of the earlier, id-only form.
    return root / (f"{safe}@{identity}.claim.json" if identity else f"{safe}.claim.json")


# Returns a claim file's parsed JSON, or None when it is missing, unreadable or not JSON.
def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


# Returns the ticket file sha256 a run recorded at its start.
# Inputs: runs_root is the runs folder; run_id must be a plain name not starting with ".".
# Returns: ticket_sha256 of the first run_start event within the first 50 lines of
#   <runs_root>/<run_id>/audit.jsonl; "" when run_id is not a plain name, the file
#   cannot be read, or no such event has it.
def _task_of_run(runs_root: Path, run_id: str) -> str:
    if not run_id or Path(run_id).name != run_id or run_id.startswith("."):
        return ""
    try:
        with open(Path(runs_root) / run_id / "audit.jsonl", encoding="utf-8") as fh:
            for _, line in zip(range(50), fh, strict=False):
                with contextlib.suppress(ValueError):
                    e = json.loads(line)
                    if isinstance(e, dict) and e.get("event") == "run_start":
                        return str(e.get("ticket_sha256") or "")
    except OSError:
        return ""
    return ""


# Finds a claim of the earlier id-only form that still stands against this task.
# Returns: The holder's record ({} when unreadable) when a live process holds the id-only
#   claim and its run's task is this identity or cannot be told; None when there is no
#   such file, it cannot be opened (a symlink is refused through O_NOFOLLOW), nobody holds
#   it, or its holder works on another task with the same id.
# Errors: OSError through flock other than a held lock.
# Side effects: When nobody holds it, removes the id-only file under its lock, and only if
#   the name still refers to the file locked here.
# An unknown task is honoured as a conflict: refusing a run is recoverable, two builds of
# one task are not.
def _earlier_claim(root: Path, ticket_id: str, identity: str) -> dict | None:
    path = _claim_path(root, ticket_id)
    try:
        fd = os.open(path, os.O_RDWR | file_lock.NOFOLLOW | file_lock.CLOEXEC
                     | file_lock.NONBLOCK)
    except OSError:
        return None                      # none, or not a file a claim was ever taken on
    try:
        try:
            file_lock.flock(fd, file_lock.EX)
        except BlockingIOError:
            holder = _read(path) or {}
            task = _task_of_run(root.parent, str(holder.get("run_id") or ""))
            return None if task and task != identity else holder
        # Nobody holds it: what is left of a finished run's claim. Removed
        # only if the name still is the file locked here.
        with contextlib.suppress(OSError):
            if os.path.samestat(os.fstat(fd), os.lstat(path)):
                path.unlink()
        # Let it go before closing: Windows expects a locked byte unlocked first.
        with contextlib.suppress(OSError):
            file_lock.flock(fd, file_lock.UN)
        return None
    finally:
        os.close(fd)


# Claims a task for as long as the returned Claim is held.
# Inputs: identity is the task's identity (identity_of); every run passes it. Without one
#   the claim is of the id-only form, which collides with any task of the same id.
# Returns: The Claim.
# Errors: ValueError for an identity that is not 64 lowercase hex digits; TicketClaimed
#   when a live run holds the task (this form or the id-only form); ScopeError through
#   record_scope.claim_ticket; OSError through mkdir or open (for example a symlink at
#   the claim path) and through the record write.
# Side effects: Inside a scoped sandbox, which shows no other run's claims, the
#   supervisor takes the claim (record_scope.claim_ticket). Otherwise creates root and the
#   claim file (0644 less the umask, O_NOFOLLOW, close-on-exec), takes a non-blocking
#   exclusive flock, and rewrites the file with the ticket id, identity, run id, pid and
#   time. The rewrite is truncate then write, not atomic: a reader can see it empty. On
#   every error after the open the descriptor is closed and the lock let go; the file
#   stays (emptied when the truncate ran).
def claim_ticket(*, root: Path, ticket_id: str, run_id: str, identity: str = "") -> Claim:
    from harness.runtime import record_scope

    if identity and not _IDENTITY.fullmatch(identity):
        raise ValueError(f"a task's identity is a sha256, not {identity[:80]!r}")
    held = record_scope.claim_ticket(ticket_id, run_id, identity)
    if held is not None:
        if held.get("error"):
            raise TicketClaimed(str(held["error"]))
        return Claim(ticket_id=ticket_id, run_id=run_id, pid=os.getpid(),
                     created_at=float(held.get("created_at") or time.time()),
                     path=Path(str(held.get("path") or "")), identity=identity,
                     _release=lambda: record_scope.release_ticket(ticket_id, identity))
    root.mkdir(parents=True, exist_ok=True)
    path = _claim_path(root, ticket_id, identity)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW | file_lock.CLOEXEC, 0o644)
    # Until the Claim holds fd, every way out closes it, which also lets the lock go.
    handed = False
    try:
        try:
            file_lock.flock(fd, file_lock.EX)
        except BlockingIOError:
            holder = _read(path) or {}
            raise TicketClaimed(
                f"ticket {ticket_id!r} is already claimed by run "
                f"{holder.get('run_id', '?')!r}, which is still running; "
                "not starting a duplicate build") from None
        if identity:
            # After this task's own lock is taken, so two runs of it cannot both
            # pass this check.
            earlier = _earlier_claim(root, ticket_id, identity)
            if earlier is not None:
                raise TicketClaimed(
                    f"ticket {ticket_id!r} is already claimed by run "
                    f"{earlier.get('run_id', '?')!r}, which is still running; "
                    "not starting a duplicate build")
        created = time.time()
        record = json.dumps({"ticket_id": ticket_id, "identity": identity, "run_id": run_id,
                             "pid": os.getpid(), "created_at": created}).encode()
        os.ftruncate(fd, 0)
        # Not os.pwrite: Windows has none. The descriptor is this claim's own, so a seek to the
        # start and a write is the same.
        os.lseek(fd, 0, os.SEEK_SET)
        view = memoryview(record)
        while view:
            view = view[os.write(fd, view):]
        claim = Claim(ticket_id=ticket_id, run_id=run_id, pid=os.getpid(), created_at=created,
                      path=path, identity=identity, _fd=[fd])
        handed = True
        return claim
    finally:
        if not handed:
            with contextlib.suppress(OSError):
                file_lock.flock(fd, file_lock.UN)
            os.close(fd)
