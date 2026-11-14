# harness/entries/risk_service.py
# Purpose: The supervisor's side of a jailed entry's risky-command check: an owner-only
#   Unix socket that answers "may this command run?" with Haskap's RiskChecker (the same
#   deterministic classifier, model check and durable record every agent's commands go
#   through). Fails closed: a request it cannot read, or any checker failure, is a "no".
# Used by: harness.entries.run (one service per entry run, bound into the jail for
#   adapters/_shared/injail/risk_client.py).

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

from harness.runtime import risk_checker

MAX_REQUEST = 64 * 1024


# A socket answering command checks with ``checker`` on a loop of its own, one request per
# connection. ``agent`` is the entry's id, recorded with each decision.
class RiskService:

    def __init__(self, path: Path, checker: risk_checker.RiskChecker, *, agent: str,
                 goal: str = "") -> None:
        self.path = Path(path)
        self.checker = checker
        self.agent = agent
        self.goal = goal
        self._srv: socket.socket | None = None
        self._loop = asyncio.new_event_loop()
        self._closed = threading.Event()

    def start(self) -> RiskService:
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(str(self.path))
        finally:
            os.umask(old)
        srv.listen(16)
        self._srv = srv
        threading.Thread(target=self._loop.run_forever, daemon=True,
                         name="risk-service-loop").start()
        threading.Thread(target=self._accept, daemon=True, name="risk-service").start()
        return self

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(conn,), daemon=True).start()

    # Returns: The answer for one raw request line (fails closed).
    def decide(self, raw: bytes) -> dict:
        try:
            req = json.loads(raw.split(b"\n", 1)[0] or b"{}")
            command = req.get("command") if isinstance(req, dict) else None
            if not isinstance(command, str) or not command.strip():
                return {"allowed": False, "reason": "No command was given to check."}
            action = risk_checker.ActionMetadata(kind="command", command=command[
                :risk_checker.MAX_COMMAND_CHARS])
            fut = asyncio.run_coroutine_threadsafe(
                self.checker.check(action, goal=self.goal, agent=self.agent), self._loop)
            decision = fut.result(timeout=risk_checker.MAX_MODEL_TIMEOUT_SECONDS + 30)
        except Exception as exc:  # noqa: BLE001 - fail closed on anything
            return {"allowed": False,
                    "reason": f"The safety check failed ({type(exc).__name__}); not run."}
        return {"allowed": bool(decision.allowed), "reason": decision.reason}

    def _answer(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(30)
                data = b""
                while b"\n" not in data and len(data) < MAX_REQUEST:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                conn.sendall(json.dumps(self.decide(data)).encode() + b"\n")
            except OSError:
                return

    def close(self) -> None:
        self._closed.set()
        if self._srv is not None:
            with contextlib.suppress(OSError):
                self._srv.close()
        self._loop.call_soon_threadsafe(self._loop.stop)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


# A risk service for one entry run, in a new owner-only directory.
# Yields: The socket's path, to bind into the jail.
@contextlib.contextmanager
def serve(checker: risk_checker.RiskChecker, *, agent: str, goal: str = "",
          parent: Path | None = None) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="hr-", dir=parent) as d:
        os.chmod(d, 0o700)
        svc = RiskService(Path(d) / "risk.sock", checker, agent=agent, goal=goal).start()
        try:
            yield svc.path
        finally:
            svc.close()
