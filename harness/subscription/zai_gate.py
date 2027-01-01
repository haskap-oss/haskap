# harness/subscription/zai_gate.py
# Purpose: Allow-list CONNECT proxy on a Unix socket: the GLM Coding Plan sandbox's only way out, to its key region's endpoint host on port 443 (api.z.ai by default).
# Used by: harness.subscription.claude_runtime (``Gate`` with the profile's ``allowed_hosts``).
# Claude Code runs the GLM Coding Plan in a bubblewrap sandbox with a network
# namespace of its own, empty but for a forwarder (``claude_forward.py``) to the Unix
# socket this gate listens on. Claude Code reaches it as a proxy (``HTTPS_PROXY``):
# a ``CONNECT host:port``, after which bytes pass untouched, so its TLS session to
# Z.ai is its own and checked against the real certificate. The gate sees only the
# host asked for: an allow-listed host on port 443 is connected; anything else is
# refused with 403 and recorded in ``seen``; while ``admit`` says no (the plan's Use
# this connection switch off, or the plan disconnected) nothing new is connected.
# Requests inside an open connection are not seen one by one: turning the plan off
# ends the Claude Code process and its connections (``ClaudeRuntime.cut``). So the
# sandbox has no route to Anthropic, whatever Claude Code, its environment or its
# configuration say. Standard library only.

from __future__ import annotations

import contextlib
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

from harness.runtime import file_lock

CONNECT_TIMEOUT = 15.0
MAX_HEADER = 8192
# The longest a request waits while the gate is held (its entry paused): a backstop, as
# an entry stays paused no longer than harness.entries.run.PAUSE_MAX_S.
HOLD_MAX_S = 6 * 3600.0
# How many recorded targets to keep: the oldest are dropped past this, with a count
# of the dropped, so a sandbox cannot grow the record without bound.
SEEN_MAX = 500


# Copies ``a`` to ``b`` until ``a`` closes or errors, then shuts down and closes both.
def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                s.close()


# An allow-listing CONNECT proxy on a Unix socket, serving from a daemon thread from
# construction until ``close``. ``seen`` lists every target asked for, with whether
# it was let through and why not (guarded by ``_lock``).
class Gate:
    # The one port a CONNECT may name (a subclass that sets up its own socket keeps it).
    target_port = 443

    # Binds the socket (0600, in a new 0700 directory under /tmp; on Windows in this user's
    #   own local application data, owner-only) and starts accepting.
    # Inputs: ``hosts`` are the only hosts connected, on ``port`` (443); ``resolve`` maps
    #   (host, port) to the address actually dialled (tests give a local server; default
    #   the real host); ``admit``, when given, is called per connection and refuses it
    #   when it returns false; ``parent`` is where its folder is made (default /tmp: a
    #   catalog entry's gate goes in its run's private /tmp, where the broker finds it).
    # Errors: OSError through ``bind``; ValueError (socket_path.check_mac) on macOS when
    #   ``parent`` is too deep for its socket's path.
    def __init__(self, hosts: tuple[str, ...], *, resolve=None, admit=None,
                 parent: Path | None = None, port: int = 443):
        self.hosts = frozenset(h.lower() for h in hosts)
        self.target_port = int(port)
        # Whether a new connection may be made now (the connection's switch).
        self.admit = admit
        self.resolve = resolve or (lambda host, port: (host, port))
        # A short path of its own, under /tmp and never under TMPDIR (any
        # depth): a Unix socket's name is limited to 107 bytes (103 on macOS, whose /tmp is
        # /private/tmp), so its folder and name add as little as they can to ``parent``'s.
        from harness.runtime import socket_path

        parent = parent or socket_path.SHORT_DIR
        socket_path.check_mac_in(parent, "hx-gate-", "gate.sock")
        self._dir = Path(tempfile.mkdtemp(prefix="hx-gate-", dir=str(parent)))
        os.chmod(self._dir, 0o700)
        if sys.platform == "win32":
            from harness.platform.windows import windows_sandbox

            windows_sandbox.make_owner_only(str(self._dir))
        self.path = self._dir / "gate.sock"
        self.seen: list[dict] = []
        # Recorded targets dropped from ``seen`` once it passed ``SEEN_MAX``.
        self.dropped = 0
        self._lock = threading.Lock()
        self._stop = False
        if sys.platform == "win32":
            # Python names no AF_UNIX there; Winsock has it. The folder is this user's alone.
            from harness.runtime import winsock_unix

            self.sock = winsock_unix.unix_listen(str(self.path), 32)
        else:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.bind(str(self.path))
            os.chmod(self.path, 0o600)
            from harness.runtime import sock_compat

            sock_compat.no_files(self.sock)
            self.sock.listen(32)
        from harness.runtime import served

        self._conns = served.Connections()
        # Set while its entry is paused (harness.entries.run): a new request waits, unsent,
        # until it is cleared (at most HOLD_MAX_S).
        self.held = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    # Waits while the gate is held (its entry paused), at most HOLD_MAX_S.
    def _wait_while_held(self) -> None:
        deadline = time.monotonic() + HOLD_MAX_S
        while self.held.is_set() and not self._stop and time.monotonic() < deadline:
            time.sleep(0.25)

    # Accept loop: one daemon thread per client; returns when the socket is closed.
    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if self._conns.add(conn):
                threading.Thread(target=self._conns.serving(self._one), args=(conn,),
                                 daemon=True).start()

    # Appends one target to ``seen``, keeping only the last ``SEEN_MAX`` and counting
    # the ones dropped.
    def _note(self, target: str, allowed: bool, why: str = "") -> None:
        with self._lock:
            self.seen.append({"target": target, "allowed": allowed, "why": why})
            if len(self.seen) > SEEN_MAX:
                self.dropped += len(self.seen) - SEEN_MAX
                del self.seen[:-SEEN_MAX]

    # Serves one client: reads the request head (stops past about ``MAX_HEADER`` bytes).
    # Answers 403 to anything but a ``CONNECT`` to an allow-listed host on ``port``, or
    # while ``admit`` refuses; 502 when the host cannot be reached; else 200, then pipes
    # bytes both ways until either side closes. Every request line read is recorded in
    # ``seen`` (an unreachable target as not allowed); a client that closes or passes
    # ``MAX_HEADER`` before a whole head is closed unrecorded. Socket errors close the
    # client and are not raised.
    def _one(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(CONNECT_TIMEOUT)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk or len(buf) > MAX_HEADER:
                    return conn.close()
                buf += chunk
            head, _, rest = buf.partition(b"\r\n\r\n")
            self._wait_while_held()
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split(" ")
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                self._note(line[:120], False, "not a CONNECT")
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return conn.close()
            host, _, port = parts[1].rpartition(":")
            host = host.strip("[]").lower()
            target = f"{host}:{port}"
            if host not in self.hosts or port != str(self.target_port):
                self._note(target, False, "not on the allow-list")
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return conn.close()
            if self.admit is not None and not self.admit():
                self._note(target, False, "the connection is turned off")
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return conn.close()
            try:
                up = socket.create_connection(self.resolve(host, self.target_port),
                                              timeout=CONNECT_TIMEOUT)
            except OSError as exc:
                self._note(target, False, f"unreachable: {type(exc).__name__}")
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return conn.close()
            handed = False
            try:
                self._note(target, True)
                conn.settimeout(None)
                up.settimeout(None)
                conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if rest:
                    up.sendall(rest)
                threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
                handed = True
                _pipe(up, conn)
            finally:
                # The handshake failed before the pipe took the sockets: close the
                # upstream one here, or it leaks (the outer handler closes ``conn``).
                if not handed:
                    with contextlib.suppress(OSError):
                        up.close()
        except OSError:
            with contextlib.suppress(OSError):
                conn.close()

    # Every target not let through (refused or unreachable), in order, repeats kept.
    def refused(self) -> list[str]:
        with self._lock:
            return [x["target"] for x in self.seen if not x["allowed"]]

    # The distinct targets connected, sorted.
    def reached(self) -> list[str]:
        with self._lock:
            return sorted({x["target"] for x in self.seen if x["allowed"]})

    # Stops accepting (ending the accept loop), removes the socket's directory and ends the
    # connections still open, a tunnel with both its ends (harness.runtime.served).
    def close(self) -> None:
        from harness.runtime import served

        self._stop = True
        served.close(self.sock)
        file_lock.rmtree(self._dir, ignore_errors=True)
        self._conns.end()


# The hosts a ``LoopbackRelay`` may carry to: this computer's own loopback.
LOOPBACK = ("127.0.0.1", "localhost", "::1")


# A way out carried to one server on this computer's loopback, for a program in a Windows
# sandbox, which reaches nothing of this computer's loopback itself (an AppContainer's network
# is its own): each connection to its socket is joined, as it is, to ``host``:``port``. It
# serves the plain-HTTP endpoint a session names on loopback (a local stand-in, or a server of
# Haskap's), which on Linux and macOS a program reaches directly. It reaches nothing else, and
# nothing beyond loopback: no request head is read, so a program cannot name another target.
# Every connection is recorded in ``seen`` as Gate records a CONNECT.
class LoopbackRelay(Gate):
    # Inputs: ``host`` one of LOOPBACK, ``port`` the server's port; ``admit`` and ``parent``
    #   as Gate's.
    # Errors: ValueError for a host that is not loopback or a port out of range; OSError
    #   through ``bind``.
    def __init__(self, host: str, port: int, *, admit=None, parent: Path | None = None):
        host = (host or "").strip("[]").lower()
        if host not in LOOPBACK or not 0 < int(port) < 65536:
            raise ValueError(f"a loopback relay carries only to this computer's loopback, not "
                             f"{host}:{port}")
        self.target = (host, int(port))
        super().__init__((), admit=admit, parent=parent)

    # Serves one client: joins it to the target, or closes it (recorded as not allowed) while
    # ``admit`` refuses or when the target cannot be reached.
    def _one(self, conn: socket.socket) -> None:
        target = f"{self.target[0]}:{self.target[1]}"
        try:
            self._wait_while_held()
            if self.admit is not None and not self.admit():
                self._note(target, False, "the connection is turned off")
                return conn.close()
            try:
                up = socket.create_connection(self.target, timeout=CONNECT_TIMEOUT)
            except OSError as exc:
                self._note(target, False, f"unreachable: {type(exc).__name__}")
                return conn.close()
            self._note(target, True)
            up.settimeout(None)
            threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
            _pipe(up, conn)
        except OSError:
            with contextlib.suppress(OSError):
                conn.close()
