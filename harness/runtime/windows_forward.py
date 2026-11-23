# harness/runtime/windows_forward.py
# Purpose: The way out of a catalog entry's jail on Windows: run inside the entry's own
#   AppContainer, it listens on 127.0.0.1:PORT for the container's programs (Windows lets
#   processes of one container reach each other on loopback, and refuses every other program)
#   and relays each connection to the Unix socket the container was granted (the proxy relay's,
#   as Linux's forwarder, harness.subscription.claude_forward, does in a network namespace).
#   It prints "ready" once it listens; the launcher starts the entry's program only then.
# Used by: harness.runtime.windows_launch (started inside the container, before the program);
#   harness.runtime.windows_jail grants its folder read to the container.
# Standard library only, plus winsock_unix.py beside it, loaded by path (it is run with -I).
#
#   python -I windows_forward.py PORT SOCKET

import importlib.util
import os
import socket
import sys
import threading


# Returns: The winsock_unix module beside this file (Unix sockets on Windows Python).
def _unix():
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "winsock_unix.py")
    spec = importlib.util.spec_from_file_location("haskap_winsock_unix", here)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Copies ``a`` to ``b`` until ``a`` closes or errors, then shuts both down.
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
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# Listens on 127.0.0.1:``port``, says "ready", then joins each accepted connection to a new
# connection to the Unix socket ``path``. Never returns; ends with its job.
def serve(port: int, path: str, unix=None) -> None:
    unix = unix or _unix()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Exclusive: no other program of this PC may take the same port over it.
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(64)
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    while True:
        conn, _ = srv.accept()
        try:
            up = unix.unix_connect(path, timeout=10)
            up.settimeout(None)
        except OSError:
            conn.close()
            continue
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        raise SystemExit("usage: windows_forward.py PORT SOCKET")
    serve(int(argv[0]), argv[1])


if __name__ == "__main__":
    main(sys.argv[1:])
