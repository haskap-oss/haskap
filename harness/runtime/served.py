# harness/runtime/served.py
# Purpose: Ends a socket service completely when it stops: its accept loop and the connections it
#   is still serving. Also reads what a connection's other side says until it is gone.
# Used by: harness.entries.agent_jails, harness.entries.ask_person, harness.entries.broker,
#   harness.entries.intercept, harness.entries.meter_service, harness.entries.remote and 11 other
#   modules.
# Closing a listening socket does not wake a thread blocked in accept() on it: the thread, and the
# last connection it accepted, would stay for the life of the process. shutdown() first wakes it
# (accept raises OSError). A service's connections are ended the same way (each reader sees its
# end and closes its connection); nothing is signalled and no file is removed here.

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Iterator


# Shuts sock down (waking a thread blocked in accept or a read on it), then closes it. Errors
# from either are ignored, as a service's stop ignores them.
def close(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()


# Yields: Each line of ``f``, a connection's or a pipe's file, until the other side is gone. One that goes without having read all
#   it was sent, as a process that is killed does, resets the connection: that is its end too, and no error.
def lines(f) -> Iterator[bytes]:
    with contextlib.suppress(OSError, ValueError):       # (ValueError: closed here meanwhile.)
        yield from iter(f.readline, b"")


# The connections a service is serving, so its stop ends each one. After end(), a connection
# accepted late is closed at once instead of served.
class Connections:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: set[socket.socket] = set()
        self._ended = False

    # Returns: True when conn is now served (and tracked); False when the service has stopped,
    #   conn is then closed.
    def add(self, conn: socket.socket) -> bool:
        with self._lock:
            if not self._ended:
                self._open.add(conn)
                return True
        with contextlib.suppress(OSError):
            conn.close()
        return False

    # Whether end() was called: a read that found its connection's end may have been ended
    # by the stop, not by the client.
    @property
    def ended(self) -> bool:
        with self._lock:
            return self._ended

    # Forgets conn (its handler has returned).
    def done(self, conn: socket.socket) -> None:
        with self._lock:
            self._open.discard(conn)

    # Returns: handler(conn, *args) wrapped to forget conn when it returns, for the
    #   connection's thread.
    def serving(self, handler):
        # Runs the handler, then forgets the connection.
        def run(conn: socket.socket, *args) -> None:
            try:
                handler(conn, *args)
            finally:
                self.done(conn)

        return run

    # Ends every connection still served (shutdown: each reader sees its end) and serves no
    # more.
    def end(self) -> None:
        with self._lock:
            self._ended = True
            conns = list(self._open)
        for conn in conns:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
