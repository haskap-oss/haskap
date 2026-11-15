# harness/subscription/claude_forward.py
# Purpose: Standalone forwarder run inside Claude Code's sandbox: 127.0.0.1:PORT to a bound Unix socket, then the command.
# Used by: harness.subscription.claude_code (``FORWARD``, bind-mounted into the sandbox at
#   /run/haskap-forward.py and run with the system Python and ``-I``).
# Used when Claude Code's sandbox has a network namespace of its own: the one
# network path out is this forwarder from ``127.0.0.1:PORT`` to a Unix socket bound
# into the sandbox, then the command itself runs. The socket is a local stand-in's
# or, for the GLM Coding Plan, the allow-list gate's (``zai_gate``); ``claude_code``
# chooses which. The namespace has nothing else in it, so a request Claude Code
# makes without its proxy variables reaches nothing rather than the real service.
# Standard library only. Usage: ``python3 -I claude_forward.py PORT SOCKET``, then
# the argument ``--``, then ``COMMAND [ARGS...]``.

import os
import resource
import socket
import sys
import threading


# Copies ``a`` to ``b`` until ``a`` closes or errors, then shuts both sockets down.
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


# Listens on ``127.0.0.1:port``, signals readiness, then joins each accepted
# connection to a new connection to the Unix socket ``path``.
# Inputs: ``ready`` is the write end of a pipe; one byte is written, then it is closed.
# Returns: Never. An accepted connection whose Unix connect fails is closed.
# Errors: bind and listen errors propagate (OSError).
# Side effects: Starts two daemon threads per connection.
def _serve(port: int, path: str, ready: int) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(64)
    os.write(ready, b"1")
    os.close(ready)
    while True:
        conn, _ = srv.accept()
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(path)
        except OSError:
            conn.close()
            continue
        threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()


# Forks the forwarder into its own session, waits until it listens, then replaces
# this process with the command (``execv``).
# Errors: SystemExit with the usage text when ``argv[3]`` is not ``--``; IndexError
#   or ValueError on missing or non-numeric arguments.
# Side effects: A forked child process that serves until it is killed.
def main() -> None:
    # No core dump from the forwarder or the command it becomes (it would hold the jail's
    # memory, tokens included); soft and hard, so neither can raise it again.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    port, path = int(sys.argv[1]), sys.argv[2]
    if sys.argv[3] != "--":
        raise SystemExit("usage: claude_forward.py PORT SOCKET -- COMMAND [ARGS...]")
    command = sys.argv[4:]
    r, w = os.pipe()
    if os.fork() == 0:
        os.close(r)
        os.setsid()
        _serve(port, path, w)
        os._exit(0)
    os.close(w)
    os.read(r, 1)           # listening before the command starts
    os.close(r)
    os.execv(command[0], command)


if __name__ == "__main__":
    main()
