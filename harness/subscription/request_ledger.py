# harness/subscription/request_ledger.py
# Purpose: The run's durable, flock-guarded count of model requests and tokens (``request_ledger.jsonl``): requests reserved or taken before they are sent.
# Used by: harness.subscription.request_limit, harness.providers.search.refusals (the checks'
#   ledger).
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
# carried); ``planning`` (what the originating conversation with Haskap used: a
# reference, never counted here). Every change is made under an exclusive ``flock``
# after reading the lines others wrote since, so the processes and threads sharing a
# run (orchestrator, helper sessions, proxy) cannot pass the limit together. Each id
# counts once (a second ``settle`` is ignored), and a reservation never settled (a
# process killed between sending and recording) counts at its whole grant.

from __future__ import annotations

import contextlib
import errno
import json
import os
import threading
import time
import uuid
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock

_RULES = native.part("request_ledger")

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
# directory, else in memory only (a test, a call outside any run). What the lines add up to
# is kept by the class above it (src/subscription/request_ledger.rs of the native library).
# ``_mutex`` serialises threads; the file lock in ``tx`` serialises processes.
class Book(_RULES.Counts):
    # An empty count for ``run_dir``'s ledger (None: in memory only); nothing is read
    # until ``tx``.
    def __init__(self, run_dir: Path | str | None = None):
        self.path = Path(run_dir) / FILE if run_dir is not None else None
        self._mutex = threading.RLock()
        self._off = 0

    # ------------------------------------------------------------ reading

    # Applies the whole lines written to ``fd`` since the last read; a torn last line is
    # left for the next read and an unparsable line is skipped.
    def _sync(self, fd: int) -> None:
        size = os.fstat(fd).st_size
        if size > self._off:
            self._off += self._read(file_lock.pread(fd, size - self._off, self._off))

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
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND | file_lock.BINARY, 0o644)
            try:
                file_lock.flock(fd, file_lock.LOCK_EX)
                self._sync(fd)
                yield _Tx(self, fd)
            finally:
                with contextlib.suppress(OSError):
                    file_lock.flock(fd, file_lock.LOCK_UN)
                os.close(fd)


# One held change of a ``Book``, valid only inside ``Book.tx``.
class _Tx:
    # Keeps the book and the locked file descriptor (None in memory).
    def __init__(self, book: Book, fd: int | None):
        self.book, self.fd = book, fd

    # Writes ``rec`` with time and pid as one line, all of it or nothing (a full disk leaves no half line that
    # the next request's would be joined to, and not be counted), fsyncs it, and applies it to the book.
    def append(self, rec: dict) -> None:
        rec = {**rec, "at": round(time.time(), 3), "pid": os.getpid()}
        if self.fd is not None:
            line = (json.dumps(rec, sort_keys=True, default=str) + "\n").encode("utf-8")
            size = os.fstat(self.fd).st_size
            if size > self.book._off:       # (A line a crash cut off keeps a line of its own.)
                line = b"\n" + line
            left = memoryview(line)
            try:
                while left:
                    n = os.write(self.fd, left)
                    if n <= 0:
                        raise OSError(errno.ENOSPC, "a write took no bytes")
                    left = left[n:]
            except OSError:
                with contextlib.suppress(OSError):
                    os.ftruncate(self.fd, size)
                raise
            os.fsync(self.fd)
            self.book._off = size + len(line)
        self.book._apply(rec)


# ------------------------------------------------------------------ what runs used


# What a run that never got to send anything records (a start refused, or
# stopped before its session opened): with no ledger, it sent none.
_UNSTARTED = frozenset({"run_start", "run_failed", "run_interrupted", "run_end"})


__all__ = ("FILE", "Book", "Grant", "new_id")
