# harness/entries/signin_hold.py
# Purpose: The Claude plan's sign-in held by one Claude Code at a time where catalog entries run
#   Claude Code in their own sandboxes, from outside those sandboxes (the entry broker).
# Used by: harness.entries.broker (a launch whose jail gets the Claude plan's sign-in);
#   adapters/_shared/injail/signin_hold.py is the client inside an orchestrator's jail;
#   tests/entries/test_signin_hold.py.
#
# A jail on the Claude plan gets the folder of Claude Code's stored sign-in, read-write
# (broker._signin_dir): it is the one Haskap's own Claude Code sessions use, and a renewal there
# spends the shared refresh token. So, as for Haskap's own starts
# (harness.subscription.claude_code.SignInHold), one Claude Code of the account at a time may be
# where it can renew: from its start until it is first answered or has stored a renewal
# (claude_code.SignInWatch, read from outside: the credential is never read), it has ended, or
# it has held it its longest. The lock file stays outside every jail; a jail never gets it.
# * The plan's own client run as an entry (Claude Code, alone or as an orchestrator's agent in
#   a jail of its own) starts Claude Code as its jail starts: the broker holds the sign-in
#   around that start (StartHold).
# * An orchestrator (Bernstein, Gas City, Ralph, AI-Scientist) starts Claude Code inside its own
#   jail whenever it chooses, through Haskap's wrapper (adapters/_shared/host_agents.py): the
#   broker binds a socket of this service into its jail (SOCKET_INSIDE), and the wrapper asks
#   it for the sign-in before each start (Service), keeping the connection open in the Claude
#   Code it starts, so its end lets the sign-in go too.
# Protocol, one JSON object per line: the client sends {"op": "hold", "config": <the
# configuration folder of its Claude Code>}; it is sent {"event":
# "held"} once the sign-in is its own (or once waiting has gone on longest: it then starts as
# it would without), and nothing after. Haskap's command check inside a Claude Code (its
# PreToolUse hook: adapters/_shared/injail/pretooluse_hook.py) sends {"op": "answered"}: a
# Claude Code that asks for a command has been answered, whether or not it writes a transcript
# (Bernstein starts it with --no-session-persistence, so it writes none, and the check itself,
# answered on the plan, would wait for the hold the Claude Code it waits for still had). Only
# the hold of a Claude Code the sender runs under is let go, by the kernel's own account of
# which process that is.

from __future__ import annotations

import contextlib
import json
import os
import select
import socket
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

from harness.runtime import winsock_unix
from harness.subscription import claude_code as cc

SOCKET_INSIDE = "/run/haskap-signin.sock"
# The variable naming that socket in the jail: on macOS and Windows a jail has no /run of its
# own, so the broker names it here and the jail's environment carries where it really is
# (macos_jail.MacJail.rewrite_env, windows_jail.WinJail.rewrite_env); on Linux it is
# SOCKET_INSIDE itself. Read by Haskap's
# wrapper as it is written and by the client and hook inside the jail
# (adapters/_shared/host_agents.py, injail/signin_hold.py, injail/pretooluse_hook.py).
SOCKET_ENV = "HASKAP_SIGNIN_SOCKET"
# How often what a holder has done is looked at.
POLL_SECONDS = 0.2


# Returns: The pid of the process at the other end of Unix socket ``conn``, as this process sees
#   it (macOS: LOCAL_PEERPID; Windows: SIO_AF_UNIX_GETPEERPID; 0 where the system does not say).
def _peer(conn: socket.socket) -> int:
    if sys.platform == "win32":
        return winsock_unix.peer_pid(conn)
    if sys.platform == "darwin":
        from harness.access import peers

        return peers.unix_peer_pid(conn)
    if not hasattr(socket, "SO_PEERCRED"):
        return 0
    try:
        return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                   struct.calcsize("3i")))[0]
    except (OSError, struct.error):
        return 0


# Returns: ``pid`` and each process it runs under, nearest first (from /proc; on macOS from the
#   kernel's process table, harness.platform.macos.macos_process; on Windows from its process
#   snapshot, harness.platform.windows.windows_process, each parent one started before its child, as a
#   parent's pid Windows has given to a later process is not its parent; at most 64).
def _ancestry(pid: int) -> list[int]:
    if sys.platform == "win32":
        return _windows_ancestry(pid)
    out: list[int] = []
    while pid > 1 and pid not in out and len(out) < 64:
        out.append(pid)
        if sys.platform == "darwin":
            from harness.platform.macos import macos_process

            row = macos_process.stat(pid)
            if row is None:
                break
            pid = int(row["ppid"])
            continue
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            pid = int(stat.rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return out


# Returns: _ancestry on Windows.
def _windows_ancestry(pid: int) -> list[int]:
    from harness.platform.windows import windows_process

    table = windows_process.parents()
    out: list[int] = []
    row = windows_process.stat(pid, table)
    while row is not None and pid > 4 and pid not in out and len(out) < 64:
        out.append(pid)
        pid = row["ppid"]
        up = windows_process.stat(pid, table)
        if up is None or int(up["start"]) > int(row["start"]):
            break
        row = up
    return out


# Holds ``hold`` (a claude_code.SignInHold) until ``watch`` (a claude_code.SignInWatch) is done,
# ``alive()`` is false, or it has been held its longest; then lets it go.
def _follow(hold, watch, alive) -> None:
    try:
        while hold.held and not hold.due() and alive():
            if watch.done():
                return
            time.sleep(POLL_SECONDS)
    finally:
        hold.release()


# The sign-in held around the start of a jail that starts Claude Code as it starts: ``begin``
# before the process starts (waiting for any other holder), ``follow`` once it has (let go
# when it is answered, has renewed, has ended or has held it longest), ``release`` when it never
# started.
# ``config``: that Claude Code's configuration folder.
class StartHold:
    def __init__(self, config: str | None = None) -> None:
        self.config = Path(config) if config else None
        self.hold = None
        self.watch = None

    def begin(self) -> StartHold:
        self.hold = cc.SignInHold()
        self.watch = cc.SignInWatch(self.config)
        return self

    def follow(self, proc) -> None:
        if self.hold is None:
            return
        threading.Thread(target=_follow, args=(self.hold, self.watch,
                                               lambda: proc.poll() is None),
                         daemon=True).start()

    def release(self) -> None:
        if self.hold is not None:
            self.hold.release()


# The service an orchestrator's jail asks for the sign-in through: a Unix socket in a private
# folder under ``parent`` (``path``, bound into the jail at SOCKET_INSIDE), one connection per
# Claude Code start, which names its configuration folder (one of the run's own places, ``places``:
# where its transcripts tell when it is answered). ``close`` stops it and lets every hold go.
class Service:
    def __init__(self, parent: Path, places: list[Path] = ()) -> None:
        from harness.runtime import socket_path

        socket_path.check_mac_in(parent, ".hs-", "signin.sock")
        self._places = [Path(p).resolve() for p in places]
        self._dir = Path(tempfile.mkdtemp(prefix=".hs-", dir=str(parent)))
        os.chmod(self._dir, 0o700)
        self.path = self._dir / "signin.sock"
        self._srv = winsock_unix.unix_listen(str(self.path), 16)
        self._closed = threading.Event()
        # Each hold, by the pid of the Claude Code it is for (its connection's other end: the
        # wrapper becomes Claude Code; 0 where that is not known).
        self._holds: dict = {}
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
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
                line = conn.makefile("rb").readline(1 << 16)
                asked = json.loads(line or b"{}")
                op, config = asked.get("op"), str(asked.get("config") or "")
                if op == "answered":
                    self._answered(_ancestry(_peer(conn)))
                if op != "hold":
                    return
                # (Only the run's own: nobody else's sessions tell of this one.)
                own = Path(config).resolve() if config and os.path.isabs(config) else None
                if own is not None and not any(own.is_relative_to(p) for p in self._places):
                    own = None
            except (OSError, ValueError, AttributeError, RuntimeError):
                return
            hold = cc.SignInHold()
            watch = cc.SignInWatch(own)
            with self._lock:
                if self._closed.is_set():
                    hold.release()
                    return
                self._holds[hold] = _peer(conn)
            try:
                conn.sendall(json.dumps({"event": "held"}).encode() + b"\n")
                conn.settimeout(None)

                # The Claude Code it was for is still running while its connection is open.
                def alive() -> bool:
                    try:
                        ready, _, _ = select.select([conn], [], [], 0)
                        return not ready or conn.recv(1, socket.MSG_PEEK) != b""
                    except OSError:
                        return False

                _follow(hold, watch, lambda: alive() and not self._closed.is_set())
            except OSError:
                pass
            finally:
                hold.release()
                with self._lock:
                    self._holds.pop(hold, None)

    # Lets go the hold of the Claude Code among ``pids`` (a process and those it runs under).
    def _answered(self, pids: list[int]) -> None:
        with self._lock:
            mine = [h for h, pid in self._holds.items() if pid and pid in pids]
        for h in mine:
            h.release()

    def close(self) -> None:
        self._closed.set()
        # Shut down first: a closed listener does not wake a thread blocked in accept().
        from harness.runtime import served

        served.close(self._srv)
        with self._lock:
            for h in list(self._holds):
                h.release()
            self._holds.clear()
        with contextlib.suppress(OSError):
            self.path.unlink()
        with contextlib.suppress(OSError):
            self._dir.rmdir()
