# harness/subscription/request_ledger.py
# Purpose: The run's durable, flock-guarded count of model requests and tokens (``request_ledger.jsonl``): requests reserved or taken before they are sent.
# Used by: harness.subscription (request_limit, request_budget, planning_requests), harness.loop.engine,
#   harness.research.refusals, harness.ui (reader, scope_view, context_view), harness.github.drafts,
#   harness.cli.
# ``<run>/request_ledger.jsonl`` is the run's durable count behind ``request_limit``.
# Line ops: ``limit`` (the request limit and who set it: the first line, and again
# when a larger one is approved; the last one read is ``Book.header``); ``reserve``
# (a turn about to be sent may use up to ``n`` requests; written and fsynced before
# it is sent); ``settle`` (that turn's ``spent`` as its runtime reported it;
# ``unreported`` when nothing was reported and it is counted at its grant;
# ``reported`` below ``spent`` when Haskap counted more, as for a stopped turn's
# request that may have been in flight); ``take`` (one request the egress proxy
# forwards, before it is sent); ``spend`` (a plan turn's requests settled after it ran
# when it had no reservation, ``request_limit.settle``); ``release`` (one refused before
# it was sent, or a reservation given back unsent); ``tokens`` (input and output tokens of
# one settled turn or proxied request, ``basis`` reported, estimate or unknown; not a
# request count; a ``tokens`` line settles the hold of the same id); ``token_hold`` (the
# input tokens a proxied request about to be sent is measured to carry, held against the
# task's token limit until its ``tokens`` line or ``token_release``, so requests sent at
# once cannot pass the limit together; a hold never settled stays counted for the rest
# of the run, though ``lineage_tokens`` reads only ``tokens`` lines);
# ``token_release`` (a hold given back: the request carried nothing on record);
# ``tokens_before`` (at a resume's start, what the runs it continues
# carried); ``planning`` (what the originating Task Planner conversation used: a
# reference, never counted here). Every change is made under an exclusive ``flock``
# after reading the lines others wrote since, so the processes and threads sharing a
# run (orchestrator, helper sessions, proxy) cannot pass the limit together. Each id
# counts once (a second ``settle`` is ignored), and a reservation never settled (a
# process killed between sending and recording) counts at its whole grant.

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
import time
import uuid
from pathlib import Path

FILE = "request_ledger.jsonl"


# A fresh line id (uuid4 hex).
def new_id() -> str:
    return uuid.uuid4().hex


# What a reserved turn may use, as an int, carrying its reservation id ``rid``.
class Grant(int):
    rid: str = ""

    # Builds the int value ``n`` with ``rid`` attached.
    def __new__(cls, n: int, rid: str = ""):
        obj = super().__new__(cls, int(n))
        obj.rid = rid
        return obj


# The run's count, rebuilt from the ledger's lines: on disk when it has a run
# directory, else in memory only (a test, a call outside any run). State: ``spent``,
# open reservations, settled ids, conservative parts (``unreported``, ``stopped``),
# the limit, the planning line and token totals. ``_mutex`` serialises threads; the
# file lock in ``tx`` serialises processes.
class Book:
    # An empty count for ``run_dir``'s ledger (None: in memory only); nothing is read
    # until ``tx`` or ``read``.
    def __init__(self, run_dir: Path | str | None = None):
        self.path = Path(run_dir) / FILE if run_dir is not None else None
        self._mutex = threading.RLock()
        self._off = 0
        self.spent = 0
        self.open: dict[str, int] = {}
        self.done: dict[str, int] = {}
        self.unreported = 0
        # Counted above what was reported: a stopped turn's one more.
        self.stopped = 0
        # Of a counted id, what is conservative (not confirmed), so a
        # ``release`` takes it back with the rest.
        self._extra: dict[str, tuple[int, int]] = {}
        # The call each counted id was made for (its line's ``call`` note:
        # role, round, stage, and the loop operation, harness.loop.engine).
        self.notes: dict[str, dict] = {}
        self.limit: int | None = None
        self.header: dict = {}
        self.planning: dict = {}
        # The input and output tokens the run's requests carried (``tokens``
        # lines: harness.subscription.token_enforcement), each id once.
        # ``unknown``: turns that sent requests and reported no usage.
        self.tokens: dict[str, int] = {"input": 0, "output": 0, "cached": 0, "estimated": 0,
                                       "unknown": 0}
        self._token_ids: set[str] = set()
        # Input tokens held for proxied requests in flight (``token_hold``), by
        # request id, until their ``tokens`` line or ``token_release``.
        self.token_holds: dict[str, int] = {}
        # What the runs this one continues carried (``tokens_before``, written
        # once at a resume's start): the task's input allowance is the
        # lineage's, never a new one per resume.
        self.tokens_before: dict = {}

    # ------------------------------------------------------------ reading

    # Requests held by reservations not settled yet.
    @property
    def reserved(self) -> int:
        return sum(self.open.values())

    # Input tokens held by proxied requests not settled yet (``token_hold``).
    @property
    def held_tokens(self) -> int:
        return sum(self.token_holds.values())


    # Takes one ledger line into the count. Each id counts once; a ``release`` of a
    # counted id takes back its count and its conservative parts; unknown ops are ignored.
    def _apply(self, rec: dict) -> None:
        op, rid = rec.get("op"), str(rec.get("id") or "")
        if op == "limit":
            lim = rec.get("limit")
            self.limit = int(lim) if isinstance(lim, int) and not isinstance(lim, bool) else None
            self.header = rec
        elif op == "reserve":
            if rid and rid not in self.done and rid not in self.open:
                self.open[rid] = max(0, int(rec.get("n") or 0))
                self.notes[rid] = dict(rec.get("call") or {})
        elif op == "settle":
            if not rid or rid in self.done:
                return                          # counted once
            self.open.pop(rid, None)
            n = max(0, int(rec.get("spent") or 0))
            self.spent += n
            self.done[rid] = n
            self._conservative(rid, rec, n)
        elif op in ("take", "spend"):
            if rid and (rid in self.done or rid in self.open):
                return
            n = max(0, int(rec.get("n") or 0))
            self.spent += n
            rid = rid or new_id()
            self.done[rid] = n
            self.notes[rid] = dict(rec.get("call") or {})
            self._conservative(rid, rec, n)
        elif op == "planning":
            self.planning = self.planning or rec      # the first one; not a count
        elif op == "tokens_before":
            self.tokens_before = self.tokens_before or rec      # the first one
        elif op == "token_hold":
            if rid and rid not in self._token_ids:
                self.token_holds[rid] = max(0, int(rec.get("input") or 0))
        elif op == "token_release":
            self.token_holds.pop(rid, None)
        elif op == "tokens":
            if not rid or rid in self._token_ids:
                return                          # counted once
            self._token_ids.add(rid)
            self.token_holds.pop(rid, None)     # its hold, settled by what it carried

            for k in ("input", "output", "cached"):
                self.tokens[k] += max(0, int(rec.get(k) or 0))
            if rec.get("basis") == "estimate":
                self.tokens["estimated"] += max(0, int(rec.get("input") or 0))
            elif rec.get("basis") == "unknown":
                self.tokens["unknown"] += 1
        elif op == "release":
            if rid in self.open:
                self.open.pop(rid)
                self.done[rid] = 0
            elif self.done.get(rid):
                self.spent -= self.done[rid]
                self.done[rid] = 0
                unrep, stop = self._extra.pop(rid, (0, 0))
                self.unreported -= unrep
                self.stopped -= stop

    # Notes how much of ``n`` is a conservative count (unreported, or above what was
    # reported), so a later ``release`` can take it back.
    def _conservative(self, rid: str, rec: dict, n: int) -> None:
        if rec.get("unreported"):
            self.unreported += n
            self._extra[rid] = (n, 0)
        elif isinstance(rec.get("reported"), int) and 0 <= rec["reported"] < n:
            self.stopped += n - rec["reported"]
            self._extra[rid] = (0, n - rec["reported"])

    # Requests counted as their runtime reported them or as Haskap's proxy sent them:
    # ``spent`` less the conservative parts.
    @property
    def confirmed(self) -> int:
        return self.spent - self.unreported - self.stopped

    # The requests counted for calls whose ``call`` note matches every ``match`` value
    # (for example ``loop=0``), by the note's loop ``op`` ("" for none).
    # Returns: {op: count}; settled and taken ids at their count, open reservations at
    #   their whole grant, so the sum never exceeds ``spent + reserved``.
    def usage(self, **match) -> dict[str, int]:
        out: dict[str, int] = {}
        for rid, n in [*self.done.items(), *self.open.items()]:
            note = self.notes.get(rid) or {}
            if n and all(note.get(k) == v for k, v in match.items()):
                op = str(note.get("op") or "")
                out[op] = out.get(op, 0) + n
        return out

    # Applies the whole lines written to ``fd`` since the last read; a torn last line is
    # left for the next read and an unparsable line is skipped.
    def _sync(self, fd: int) -> None:
        size = os.fstat(fd).st_size
        if size <= self._off:
            return
        data = os.pread(fd, size - self._off, self._off)
        end = data.rfind(b"\n") + 1            # whole lines only
        for line in data[:end].splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue                        # a torn line: not a count
            if isinstance(rec, dict):
                self._apply(rec)
        self._off += end

    # Context manager holding the ledger: the thread mutex and, on disk, an exclusive
    # ``flock``, after applying the lines others wrote since.
    # Returns: Yields a ``_Tx`` whose ``append`` writes one line.
    # Side effects: Creates the ledger file (0644) and its directory when missing.
    @contextlib.contextmanager
    def tx(self):
        with self._mutex:
            if self.path is None:
                yield _Tx(self, None)
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self._sync(fd)
                yield _Tx(self, fd)
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)


# One held change of a ``Book``, valid only inside ``Book.tx``.
class _Tx:
    # Keeps the book and the locked file descriptor (None in memory).
    def __init__(self, book: Book, fd: int | None):
        self.book, self.fd = book, fd

    # Writes ``rec`` with time and pid as one line, fsyncs it, and applies it to the book.
    def append(self, rec: dict) -> None:
        rec = {**rec, "at": round(time.time(), 3), "pid": os.getpid()}
        if self.fd is not None:
            line = (json.dumps(rec, sort_keys=True, default=str) + "\n").encode("utf-8")
            os.write(self.fd, line)
            os.fsync(self.fd)
            self.book._off += len(line)
        self.book._apply(rec)


# ------------------------------------------------------------------ what runs used

# A run's ledger as written, or None when it has none or it cannot be opened.
def read(run_dir: Path | str) -> Book | None:
    b = Book(run_dir)
    if b.path is None or not b.path.is_file():
        return None
    try:
        fd = os.open(b.path, os.O_RDONLY)
    except OSError:
        return None
    try:
        b._sync(fd)
    finally:
        os.close(fd)
    return b


# What a run that never got to send anything records (a start refused, or
# stopped before its session opened): with no ledger, it sent none.
_UNSTARTED = frozenset({"run_start", "run_failed", "run_interrupted", "run_end"})


# Whether a run with no ledger shows it never sent a model request: its proxy log is
# empty or missing and its audit holds only start and end events. An unreadable audit
# counts as "may have sent".
def _sent_nothing(run_dir: Path) -> bool:
    from harness.record.jsonl import read_jsonl

    try:
        if (run_dir / "proxy.jsonl").stat().st_size:
            return False
    except OSError:
        pass
    try:
        rows = read_jsonl(run_dir / "audit.jsonl")
    except (OSError, ValueError):
        return False
    return all(isinstance(e, dict) and e.get("event") in _UNSTARTED for e in rows)


# The last positive request limit a run recorded in its audit (``request_limit_set``),
# or None.
def _recorded_limit(run_dir: Path) -> int | None:
    from harness.record.jsonl import read_jsonl

    try:
        rows = read_jsonl(run_dir / "audit.jsonl")
    except (OSError, ValueError):
        return None
    got = [e.get("limit") for e in rows if isinstance(e, dict)
           and e.get("event") == "request_limit_set"]
    got = [n for n in got if isinstance(n, int) and not isinstance(n, bool) and n > 0]
    return got[-1] if got else None


# The model requests a run used, as its ledger says when this is called (every
# display of a run's count reads this, never a count a pause wrote down).
# Returns: {requests, settled, confirmed, unreported, open, stopped, left, source,
#   limit}. ``requests`` is ``settled`` (settled and taken) plus ``open`` (reserved,
#   not settled: held by a call still running, or counted at its grant for one that
#   never reported back); ``left`` is the limit less both (None with no limit or no
#   ledger). ``source``
#   is "ledger" (counted; an unsettled reservation counts at its grant); "none" (no
#   ledger and the record shows nothing was sent: 0); "unrecorded" (no ledger, may
#   have sent: ``requests`` None, ``limit`` the recorded limit if any); or
#   "unsupported" (made by an earlier build, ``run_build.made_earlier``: unknown too).
def consumed(run_dir: Path | str) -> dict:
    run_dir = Path(run_dir)
    b = read(run_dir)
    if b is None:
        from harness.record import run_build

        if run_build.made_earlier(run_dir):
            source = "unsupported"
        else:
            source = "none" if _sent_nothing(run_dir) else "unrecorded"
        known = source == "none"
        return {"requests": 0 if known else None, "settled": 0 if known else None,
                "confirmed": 0 if known else None, "unreported": 0, "open": 0, "stopped": 0,
                "left": None, "source": source,
                "limit": None if known else _recorded_limit(run_dir)}
    return {"requests": b.spent + b.reserved, "settled": b.spent, "confirmed": b.confirmed,
            "unreported": b.unreported + b.reserved, "open": b.reserved, "stopped": b.stopped,
            "left": None if b.limit is None else max(0, b.limit - b.spent - b.reserved),
            "source": "ledger", "limit": b.limit}


# What ``run_dir`` and the runs it continues used together.
# Returns: Sums of the known ``requests`` and ``confirmed``, ``unsupported`` (run ids
#   whose count is unknown, so the total is a lower bound), ``unreported``,
#   ``stopped`` and the per-run rows.
def lineage_used(run_dir: Path | str) -> dict:
    from harness.record import lineage

    rows = []
    for d in lineage.dirs(Path(run_dir)):
        if d.is_dir():
            rows.append({"run_id": d.name, **consumed(d)})
    return {"requests": sum(r["requests"] or 0 for r in rows),
            "confirmed": sum(r["confirmed"] or 0 for r in rows),
            "unsupported": [r["run_id"] for r in rows if r["requests"] is None],
            "unreported": sum(r["unreported"] for r in rows),
            "stopped": sum(r["stopped"] for r in rows), "runs": rows}


# The requests ``run_dir`` and the runs it continues counted for calls whose ``call``
# note matches every ``match`` value (``Book.usage``; for example ``loop=0``, a loop's
# own count as harness.loop.engine reads it), each run's ledger once; None when no run
# of the lineage has a ledger (nothing is known, never 0).
def lineage_usage(run_dir: Path | str, **match) -> int | None:
    from harness.record import lineage

    total = None
    for d in lineage.dirs(Path(run_dir)):
        b = read(d) if d.is_dir() else None
        if b is not None:
            total = (total or 0) + sum(b.usage(**match).values())
    return total


# The tokens ``prev_dir`` and the runs it continues carried, from each run's own
# ``tokens`` lines (never ``tokens_before``, so a chain of resumes is not counted
# twice).
# Returns: Known ``input`` and ``output`` sums, ``unknown`` (runs with no token
#   records plus turns that reported no usage) and per-run rows (None figures and
#   ``recorded`` False for a run with no token records).
def lineage_tokens(prev_dir: Path | str) -> dict:
    from harness.record import lineage

    rows = []
    for d in lineage.dirs(Path(prev_dir)):
        b = read(d) if d.is_dir() else None
        known = bool(b is not None and b._token_ids)
        rows.append({"run_id": d.name, "input": int(b.tokens["input"]) if known else None,
                     "output": int(b.tokens["output"]) if known else None,
                     "recorded": known,
                     "unknown_turns": int(b.tokens.get("unknown") or 0) if known else 0})
    return {"input": sum(r["input"] or 0 for r in rows),
            "output": sum(r["output"] or 0 for r in rows),
            "unknown": sum((0 if r["recorded"] else 1) + r["unknown_turns"] for r in rows),
            "runs": rows}


__all__ = ("FILE", "Book", "Grant", "consumed", "lineage_tokens", "lineage_usage", "lineage_used",
           "new_id", "read")
