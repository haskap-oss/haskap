# harness/runtime/proxy_socket.py
# Purpose: The supervisor's end of a jailed program's only way to Haskap's model proxy:
#   a Unix socket in a private directory, each connection relayed to the proxy's
#   loopback port. The jail binds the socket in and runs the program behind the stdlib
#   forwarder (harness.subscription.claude_forward), so the program reaches the proxy at
#   127.0.0.1:PORT inside its own empty network namespace and nothing else.
# Used by: harness.entries (a catalog entry's run).
#
# The relay carries bytes only: what a request may do is decided by the proxy on the
# grant the program presents (harness.runtime.proxy), never here. One socket per entry
# run; closing it ends every relayed connection.

from __future__ import annotations

import contextlib
import os
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

from harness.runtime import file_lock, sock_compat, socket_path

# The longest Unix socket path this computer accepts (sun_path, minus its final NUL): 107 on
# Linux, 103 on macOS (harness.runtime.socket_path).
MAX_PATH = socket_path.max_path()


# Copies ``a`` to ``b`` until ``a`` closes or errors, then shuts down only ``b``'s
# writing side: the other direction may still carry a reply to a peer that half-closed
# (sent its request, then shutdown(SHUT_WR) while it waits to read). Closing either
# socket is the coordinator's (_carry), once both directions have ended.
def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            b.shutdown(socket.SHUT_WR)


# A Unix socket at ``path`` relaying every connection to ``127.0.0.1:port``. ``start``
# listens (the socket file is owner-only), ``close`` stops accepting, ends the relayed
# connections and removes the file.
class Relay:

    def __init__(self, path: Path, port: int) -> None:
        socket_path.check_mac(path)
        if len(os.fsencode(path)) > MAX_PATH:
            raise ValueError(f"socket path too long for a Unix socket: {path}")
        self.path = Path(path)
        self.port = int(port)
        self._srv: socket.socket | None = None
        self._open: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._closed = threading.Event()

    # Listens on the socket and starts accepting on a daemon thread.
    # Errors: OSError when the socket cannot be made.
    def start(self) -> Relay:
        srv = sock_compat.listen_private(str(self.path), 64)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True,
                         name=f"proxy-socket:{self.path.name}").start()
        return self

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._carry, args=(conn,), daemon=True).start()

    # Relays one connection to the proxy and back, then closes both sockets and
    # forgets them: a finished connection holds no file descriptors and is not kept
    # in _open until the whole relay closes. The two directions end independently
    # (_pipe), so a half-close still gets its reply; this thread joins the reply
    # direction before closing anything.
    def _carry(self, conn: socket.socket) -> None:
        try:
            up = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            up.settimeout(None)
        except OSError:
            conn.close()
            return
        with self._lock:
            if self._closed.is_set():
                conn.close()
                up.close()
                return
            self._open |= {conn, up}
        back = threading.Thread(target=_pipe, args=(up, conn), daemon=True)
        back.start()
        _pipe(conn, up)
        back.join()
        with self._lock:
            self._open -= {conn, up}
        conn.close()
        up.close()

    # Stops accepting, ends every relayed connection (an idle one too: shutting its
    # sockets down wakes both directions, and _carry then closes them) and removes
    # the socket file.
    def close(self) -> None:
        self._closed.set()
        with self._lock:
            conns, self._open = list(self._open), set()
        for s in [*conns, *([self._srv] if self._srv else [])]:
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                s.close()
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


# A relay to the proxy on ``port`` for one entry run, in a new owner-only directory
# under ``parent`` (the system's temporary directory by default: short enough for a
# Unix socket path).
# Yields: The socket's path, to bind into the jail.
# Side effects: The directory and socket are removed on exit.
@contextlib.contextmanager
def serve(port: int, *, parent: Path | None = None) -> Iterator[Path]:
    with file_lock.temporary_folder(prefix="hx-", dir=parent) as d:
        os.chmod(d, 0o700)
        relay = Relay(Path(d) / "proxy.sock", port).start()
        try:
            yield relay.path
        finally:
            relay.close()
