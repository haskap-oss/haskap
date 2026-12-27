# adapters/bernstein_adapter/shim/haskap_bernstein_port.py
# Purpose: Lets an agent that runs in a sandbox of its own (goose, whose every command its own
#   sandbox checks) reach Bernstein's task server, which is in Bernstein's sandbox: a socket in a
#   folder both see joins the server's port here to the same port there.
#   * ``serve`` (in Bernstein's sandbox) answers on the socket and hands each connection to the
#     server's port;
#   * run as a program (in the agent's sandbox) it opens that port, hands each connection to the
#     socket, and starts the agent it is given in its own place. What stays to hand them over is a
#     process of its own that was started with no environment, so it holds no grant, and that ends
#     with the agent.
#   Only the task server is reached this way: the agent's own way out stays its own.
# Used by: adapters/bernstein_adapter/runner.py (AgentJail.prefix), haskap_bernstein_run.py;
#   tests/entries/test_bernstein_orchestrate.py. Standard library only.
#
#   python3 -I haskap_bernstein_port.py FOLDER PORT PROGRAM [ARGS...]

from __future__ import annotations

import contextlib
import os
import socket
import sys
import threading
from pathlib import Path

NAME = "tasks.sock"


# Returns: The socket in ``folder`` by a short path (a socket's own path may be 107 bytes long at
#   most, and a run's folder is longer), and the open folder it goes by.
def _short(folder: str) -> tuple[str, int]:
    fd = os.open(folder, os.O_PATH | os.O_DIRECTORY)
    return f"/proc/self/fd/{fd}/{NAME}", fd


# Sends all ``a`` says to ``b``, then says so.
def _pipe(a: socket.socket, b: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while data := a.recv(65536):
            b.sendall(data)
    with contextlib.suppress(OSError):
        b.shutdown(socket.SHUT_WR)


# Hands every connection ``listener`` takes to what ``reach`` connects to, for as long as it runs.
def _join(listener: socket.socket, reach) -> None:
    # One connection, both ways, to its end.
    def one(conn: socket.socket) -> None:
        with conn, contextlib.suppress(OSError), reach() as up:
            back = threading.Thread(target=_pipe, args=(up, conn), daemon=True)
            back.start()
            _pipe(conn, up)
            back.join()

    while True:
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        threading.Thread(target=one, args=(conn,), daemon=True).start()


# Answers on the socket in ``folder`` for the server on ``port`` of this sandbox.
def serve(folder: Path, port: int) -> None:
    where, _fd = _short(str(folder))
    (folder / NAME).unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX)
    s.bind(where)
    s.listen(64)
    threading.Thread(target=_join, daemon=True, args=(
        s, lambda: socket.create_connection(("127.0.0.1", port), timeout=30))).start()


# Opens ``port`` of this sandbox for the socket in ``folder``; says so on ``ready``; ends with its
# parent.
def _hand_over(folder: str, port: int, ready: int, parent: int) -> None:
    import ctypes
    import signal

    ctypes.CDLL(None).prctl(1, signal.SIGKILL)      # PR_SET_PDEATHSIG
    if os.getppid() != parent:
        return
    where, _fd = _short(folder)

    def reach() -> socket.socket:
        up = socket.socket(socket.AF_UNIX)
        up.connect(where)
        return up

    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen(64)
    os.write(ready, b"1")
    os.close(ready)
    _join(s, reach)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--hand-over"]:
        _hand_over(argv[1], int(argv[2]), int(argv[3]), int(argv[4]))
        return 0
    folder, port, *program = argv
    out, ready = os.pipe()
    os.set_inheritable(ready, True)
    parent = os.getpid()
    if os.fork() == 0:
        nothing = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(nothing, fd)
        os.execve(sys.executable, [sys.executable, "-I", os.path.abspath(__file__), "--hand-over",
                                   folder, port, str(ready), str(parent)], {})
    os.close(ready)
    os.read(out, 1)
    os.close(out)
    os.execv(program[0], program)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
