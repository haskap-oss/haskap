# harness/subscription/kimi_relay.py
# Purpose: On Windows, the way into the Kimi Code CLI's server in its sandbox. Windows keeps a
#   program outside an AppContainer from connecting to a listener inside one (the sandbox's
#   inbound_loopback control), so the server's 127.0.0.1 port cannot be reached from Haskap.
#   This relay runs in the same sandbox: it starts the server (the command after ``--``) as its
#   own child, listens on a Unix socket file in a folder only Haskap and this sandbox may write,
#   and carries each connection to the server's port, which a program of the same sandbox may
#   reach. It ends with the server, with its exit status.
# Used by: harness.subscription.kimi_server (copied, with winsock_unix.py, into the folder the
#   sandbox is given, and started as ``python -I kimi_relay.py FOLDER SOCKET PORT -- ARGV...``).
#   Standard library only, and winsock_unix beside it.

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading


# Copies a's bytes to b until a ends, then half-closes b.
def _pump(a: socket.socket, b: socket.socket) -> None:
    try:
        while chunk := a.recv(65536):
            b.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass


# Joins one connection to the server's port, both ways.
def _serve(conn: socket.socket, port: int) -> None:
    try:
        up = socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError:
        conn.close()
        return
    up.settimeout(None)
    back = threading.Thread(target=_pump, args=(up, conn), daemon=True)
    back.start()
    _pump(conn, up)
    back.join()
    conn.close()
    up.close()


def main(argv: list[str]) -> int:
    if len(argv) < 6 or argv[4] != "--":
        sys.stderr.write("usage: kimi_relay.py FOLDER SOCKET PORT -- ARGV...\n")
        return 64
    folder, path, port, command = argv[1], argv[2], int(argv[3]), argv[5:]
    sys.path.insert(0, folder)
    import winsock_unix

    # The server is given this relay's own environment: kimi_server._env's names, from the
    # jail's plan (tests/installation/test_run_env.py REVIEWED).
    child = subprocess.Popen(command)
    srv = winsock_unix.unix_listen(path, 16)

    def accept() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=_serve, args=(conn, port), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    code = child.wait()
    srv.close()
    try:
        os.unlink(path)
    except OSError:
        pass
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
