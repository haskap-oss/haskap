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
import shutil
import socket
import tempfile
import threading
import time
import uuid
from pathlib import Path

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
    # Binds the socket (0600, in a new 0700 directory under /tmp) and starts accepting.
    # Inputs: ``hosts`` are the only hosts connected, on port 443; ``resolve`` maps
    #   (host, port) to the address actually dialled (tests give a local server; default
    #   the real host); ``admit``, when given, is called per connection and refuses it
    #   when it returns false; ``parent`` is where its folder is made (default /tmp: a
    #   catalog entry's gate goes in its run's private /tmp, where the broker finds it).
    # Errors: OSError through ``bind``.
    #   ``loopback`` listens on 127.0.0.1 on an ephemeral TCP port instead (``port``,
    #   ``url``; ``path`` None): macOS, where a Seatbelt policy can allow a jail exactly one
    #   loopback TCP endpoint as its way out but has no network namespace to put a Unix
    #   socket's forwarder in (harness.runtime.macos_seatbelt.profile net="registries").
    def __init__(self, hosts: tuple[str, ...], *, resolve=None, admit=None,
                 parent: Path | None = None, loopback: bool = False):
        self.hosts = frozenset(h.lower() for h in hosts)
        # Whether a new connection may be made now (the connection's switch).
        self.admit = admit
        self.resolve = resolve or (lambda host, port: (host, port))
        self.seen: list[dict] = []
        # Recorded targets dropped from ``seen`` once it passed ``SEEN_MAX``.
        self.dropped = 0
        self._lock = threading.Lock()
        self._stop = False
        self.port = 0
        if loopback:
            self._dir = None
            self.path = None
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                self.sock.bind(("127.0.0.1", 0))
                self.sock.listen(32)
            except OSError:
                self.sock.close()
                raise
            self.port = self.sock.getsockname()[1]
        else:
            # A short path of its own, under /tmp and never under TMPDIR (any
            # depth): a Unix socket's name is limited to 107 bytes.
            self._dir = Path(tempfile.mkdtemp(prefix="haskap-gate-",
                                              dir=str(parent or "/tmp")))
            os.chmod(self._dir, 0o700)
            self.path = self._dir / f"{uuid.uuid4().hex[:12]}.sock"
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.bind(str(self.path))
            os.chmod(self.path, 0o600)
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
    # Answers 403 to anything but a ``CONNECT`` to an allow-listed host on port 443, or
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
            if host not in self.hosts or port != "443":
                self._note(target, False, "not on the allow-list")
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return conn.close()
            if self.admit is not None and not self.admit():
                self._note(target, False, "the connection is turned off")
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return conn.close()
            try:
                up = socket.create_connection(self.resolve(host, 443), timeout=CONNECT_TIMEOUT)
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
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)
        self._conns.end()

    # The proxy URL of a ``loopback`` gate (the one endpoint its jail's policy allows), or ""
    # for a gate on a Unix socket.
    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}" if self.port else ""
