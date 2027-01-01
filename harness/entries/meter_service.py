# harness/entries/meter_service.py
# Purpose: The count of an entry's model requests that Haskap keeps itself, outside the
#   entry's jail, where no process of the entry can change it: for an entry whose agents run
#   as interactive sessions with no turn limit of their own and reach their plan through the
#   plan's own client (Gas City's sessions on the Claude plan, where the way out sees only TLS
#   connections, not requests). Each session reports the ids of its model requests (its
#   assistant messages) to a socket bound into the jail; Haskap keeps the union of every id reported per
#   session, so a report can only add requests: one that names fewer (a transcript rewritten or
#   deleted) lowers nothing, and nothing resets it. When the count passes the launch's bound
#   (LaunchPlan.meter_bound), Haskap stops the entry itself (harness.entries.run), whatever the
#   entry's own programs do. The count is written to the run's meter.json, outside the jail's
#   binds. The counting itself is done in Rust (harness/platform/shared/native/src/entries/meter.rs):
#   a report costs its own length, whatever was reported before.
# Used by: harness.entries.run (one service per entry run whose LaunchPlan has a meter
#   bound), adapters/gascity_adapter (its collaborate program), tests/entries.
#
# Protocol: one JSON line per connection. {"op": "add", "session", "role", "ids": [...],
#   "usage": {id: {...}}, "models": [...]} adds; {"op": "total"} reads; the answer is
#   {"requests", "usage", "sessions": [{"role", "requests", "models"}], "bound", "over"}.

from __future__ import annotations

import contextlib
import json
import os
import socket
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock, sock_compat

_RULES = native.part("meter")

SOCKET_INSIDE = "/run/haskap-meter.sock"
# The variable naming it where the jail has it, on a Mac or Windows, which have no /run: the
# jail's environment gives where it really is (harness.entries.broker).
SOCKET_ENV = "HASKAP_METER_SOCKET"
RECORD = "meter.json"
MAX_REQUEST = 4 * 1024 * 1024


# The count for one entry run (see the module header). ``bound`` is the most requests it may
# make; ``record`` is the run's meter.json (None for none); ``also`` is how many more were made
# that no session reports (an orchestrator's other agents, through the proxy).
class MeterService:

    def __init__(self, path: Path, *, bound: int, record: Path | None = None,
                 also: Callable[[], int] | None = None) -> None:
        self.path = Path(path)
        self.also = also
        self.over_at = 0.0
        self.bound = int(bound)
        self.record = Path(record) if record is not None else None
        self._count = _RULES.Meter()
        self.over = threading.Event()
        self._srv: socket.socket | None = None
        self._closed = threading.Event()

    def start(self) -> MeterService:
        srv = sock_compat.listen_private(str(self.path), 32)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True, name="meter-service").start()
        return self

    def close(self) -> None:
        self._closed.set()
        if self._srv is not None:
            # Shut down first: a closed listener does not wake a thread blocked in accept().
            from harness.runtime import served

            served.close(self._srv)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(30)
                data = b""
                while b"\n" not in data and len(data) <= MAX_REQUEST:
                    chunk = conn.recv(1 << 16)
                    if not chunk:
                        break
                    data += chunk
                conn.sendall(json.dumps(self.handle(data.split(b"\n", 1)[0])).encode() + b"\n")
            except OSError:
                return

    # Returns: The answer to one request (see the protocol); a request it cannot read adds
    #   nothing.
    def handle(self, raw: bytes) -> dict:
        reported = self._count.take(raw)
        total = self.total()
        if reported:
            self._write(total)
        return total

    # Adds the requests ``ids`` of ``session`` (with their usage and the models that answered):
    # only ids not counted before are added; nothing is ever taken away.
    def add(self, session: str, role: str, ids, usage, models) -> None:
        self.handle(json.dumps({"op": "add", "session": session, "role": role, "ids": ids,
                                "usage": usage, "models": models}).encode())

    # Returns: The count now: requests, usage, each session's, the bound and whether it passed.
    def total(self) -> dict:
        total = self._count.total()
        if self.also is not None:
            total["requests"] += int(self.also())
        if self.bound and total["requests"] > self.bound and not self.over.is_set():
            self.over_at = time.monotonic()
            self.over.set()
        return {**total, "bound": self.bound, "over": self.over.is_set()}

    def _write(self, total: dict) -> None:
        if self.record is None:
            return
        with contextlib.suppress(OSError):
            # A name mkstemp makes up and creates itself: a link planted at a guessed
            # temporary name is never written through onto its target.
            fd, tmp = tempfile.mkstemp(prefix=f".{self.record.name}.",
                                       dir=self.record.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(total, indent=1))
                file_lock.replace(tmp, self.record)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise


# A meter service for one entry run, in a new folder under ``parent``.
# Yields: The service (its ``path`` is the socket to bind into the jail).
@contextlib.contextmanager
def serve(*, bound: int, record: Path | None = None,
          parent: Path | None = None,
          also: Callable[[], int] | None = None) -> Iterator[MeterService]:
    from harness.runtime import socket_path

    socket_path.check_mac_in(parent, "hm-", "meter.sock")
    d = tempfile.mkdtemp(prefix="hm-", dir=parent)
    os.chmod(d, 0o700)
    svc = MeterService(Path(d) / "meter.sock", bound=bound, record=record, also=also).start()
    try:
        yield svc
    finally:
        svc.close()
        file_lock.rmtree(d, ignore_errors=True)
