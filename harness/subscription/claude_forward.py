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
# Also the way out of a catalog entry's jail (harness.entries.broker), where the command's
# environment comes from a descriptor (``--env-fd FD``) and not from this process's own.
# Standard library only. Usage: ``python3 -I claude_forward.py [--env-fd FD] PORT SOCKET``,
# then the argument ``--``, then ``COMMAND [ARGS...]``.

import os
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
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    args = sys.argv[1:]
    # The command's environment from a descriptor (harness.runtime.env_exec), read only once
    # the forwarder is forked (which closes it), so neither holds it in the environment it was
    # started with, nor the forwarder in its memory.
    env_fd = None
    if args[:1] == ["--env-fd"]:
        env_fd = int(args[1])
        args = args[2:]
    port, path = int(args[0]), args[1]
    if args[2] != "--":
        raise SystemExit("usage: claude_forward.py [--env-fd FD] PORT SOCKET -- COMMAND [ARGS...]")
    command = args[3:]
    r, w = os.pipe()
    if os.fork() == 0:
        os.close(r)
        if env_fd is not None:
            os.close(env_fd)
        os.setsid()
        _serve(port, path, w)
        os._exit(0)
    os.close(w)
    os.read(r, 1)           # listening before the command starts
    os.close(r)
    # (A bare name, such as the "sh" of a container's command, is found on the PATH there.)
    if env_fd is None:
        os.execvp(command[0], command)
    os.execvpe(command[0], command, _read_env(env_fd))


# Returns: The environment written as JSON to descriptor ``fd``, read to its end (closed);
#   as harness.runtime.env_exec.read_env (copied: this runs alone, from its bound copy).
def _read_env(fd: int) -> dict:
    import json

    chunks = []
    try:
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(fd)
    env = json.loads(b"".join(chunks) or b"{}")
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                            for k, v in env.items()):
        raise SystemExit("claude_forward: the environment given is not an object of strings")
    return env


if __name__ == "__main__":
    main()
