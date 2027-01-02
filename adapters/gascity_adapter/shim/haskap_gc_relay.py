# adapters/gascity_adapter/shim/haskap_gc_relay.py
# Purpose: Gas City's own commands (`gc`, `bd`) for an agent of a pack that runs in a jail of its
#   own (its own coding agent: adapters/gascity_adapter/runner.py). The city's supervisor and its
#   beads' database answer only inside the city's jail, so a `gc` there cannot reach them from
#   another; this passes the command over one Unix socket in a folder both jails have.
#   `serve FOLDER SHELL PLACE...` runs in the city's jail: it runs only `gc` and `bd`, each as a
#   command line of Haskap's checked shell SHELL (checked first, run confined and without the
#   city's grant), in the folder the agent is in, with the variables of Gas City's own the agent
#   has. Nothing it runs writes outside the PLACEs or reaches the supervisor's own API (Landlock,
#   Linux 6.7 or newer): by either it could have the supervisor, which holds the city's grant,
#   start a program of its choice (`gc agent add`).
#   `call FOLDER gc|bd ARGS...` is the agent's `gc` and `bd`: its input, output and exit code are
#   the command's.
# Used by: adapters/gascity_adapter/shim/haskap_gascity_collaborate.py (serve), the programs
#   adapters/gascity_adapter/runner.py writes for the agent (call). Standard library only, run
#   with the system python and -I. Linux only.

import base64
import contextlib
import ctypes
import json
import os
import shlex
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

NAME = "gc.sock"
PROGRAMS = ("gc", "bd")
# The variables of the agent's session a command is given: Gas City's and its beads' own.
PASSED = ("GC_", "BD_", "BEADS_")
MAX_REQUEST = 1 << 22
# How long an agent's command waits for the city to answer at all, in seconds.
WAIT = 20


# Landlock's calls, the rights that change files (all but to run, read and list one, and to use a
# device: adapters/_shared/injail/confine.py has the whole of them) and the one to connect by TCP.
_CREATE, _ADD, _RESTRICT, _NO_NEW_PRIVS = 444, 445, 446, 38
_CHANGE = ((1 << 15) - 1) & ~(1 | 1 << 2 | 1 << 3)
_CONNECT, _PATH, _PORT = 1 << 1, 1, 2
# Where the supervisor's API listens (Gas City's default), and its dashboard.
API_PORT = 8372


# Lets this process, and all it starts, change files under ``places`` alone and connect by TCP to
# any port but the supervisor's API.
# Errors: OSError where the kernel cannot (before Linux 6.7, whose Landlock knows no network).
def only_beads(places: list[str]) -> None:
    libc = ctypes.CDLL(None, use_errno=True)

    def done(got: int, what: str) -> int:
        if got < 0:
            raise OSError(ctypes.get_errno(), what)
        return got

    def allow(kind: int, rule: bytes) -> None:
        done(libc.syscall(ctypes.c_long(_ADD), ctypes.c_int(rules), ctypes.c_int(kind),
                          ctypes.create_string_buffer(rule, len(rule)), ctypes.c_uint32(0)),
             "landlock_add_rule")

    if done(libc.syscall(ctypes.c_long(_CREATE), None, ctypes.c_size_t(0), ctypes.c_uint32(1)),
            "landlock") < 4:
        raise OSError("this computer's Linux is older than 6.7")
    rights = struct.pack("=QQ", _CHANGE, _CONNECT)
    rules = done(libc.syscall(ctypes.c_long(_CREATE), ctypes.create_string_buffer(rights, 16),
                              ctypes.c_size_t(16), ctypes.c_uint32(0)), "landlock_create_ruleset")
    for place in places:
        at = os.open(place, os.O_PATH | os.O_CLOEXEC)
        # (To a file only what a file has: written, cut short.)
        allow(_PATH, struct.pack("=Qi", _CHANGE if os.path.isdir(place) else 1 << 1 | 1 << 14, at))
        os.close(at)
    # (Landlock has no "all but": every other port by its number, a tenth of a second in all.)
    for port in range(1, 1 << 16):
        if port != API_PORT:
            allow(_PORT, struct.pack("=QQ", _CONNECT, port))
    done(libc.prctl(_NO_NEW_PRIVS, 1, 0, 0, 0), "prctl")
    done(libc.syscall(ctypes.c_long(_RESTRICT), ctypes.c_int(rules), ctypes.c_uint32(0)),
         "landlock_restrict_self")
    os.close(rules)


# Returns: the socket's address in ``folder``, by the folder's open descriptor: a socket's own path
#   may have 107 bytes at most, and a run's folder can be longer.
def address(folder: str) -> str:
    return f"/proc/self/fd/{os.open(folder, os.O_PATH | os.O_DIRECTORY)}/{NAME}"


# Returns: Gas City's own variables among ``env``, but where its program is, which is another place
#   in each jail.
def passed(env) -> dict:
    return {str(k): str(v) for k, v in dict(env).items()
            if str(k).startswith(PASSED) and k != "GC_BIN"}


# Answers one command of an agent on ``conn``.
def answer(conn: socket.socket, shell: str) -> None:
    with conn:
        f = conn.makefile("rb")
        sending = threading.Lock()

        def tell(**said) -> None:
            with sending:
                try:
                    conn.sendall(json.dumps(said).encode() + b"\n")
                except OSError:
                    pass

        try:
            req = json.loads(f.readline(MAX_REQUEST))
            words = [str(w) for w in req["words"]]
            where, env = str(req["cwd"]), passed(req["env"])
            if words[0] not in PROGRAMS:
                raise ValueError(f"{words[0]} is not run in the city for another agent")
            p = subprocess.Popen([shell, "-c", shlex.join(words)], cwd=where,
                                 env={**os.environ, **env}, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 start_new_session=True)
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            tell(fd=2, data=base64.b64encode(f"{exc}\n".encode()).decode())
            tell(code=64)
            return

        def show(pipe, fd: int) -> None:
            while chunk := os.read(pipe.fileno(), 1 << 16):
                tell(fd=fd, data=base64.b64encode(chunk).decode())

        def give() -> None:
            try:
                for line in iter(lambda: f.readline(MAX_REQUEST), b""):
                    got = json.loads(line)
                    try:
                        if got.get("end"):
                            p.stdin.close()
                        else:
                            p.stdin.write(base64.b64decode(got["data"]))
                            p.stdin.flush()
                    except (OSError, ValueError):
                        pass
            except (OSError, ValueError):
                pass        # (It went without reading all it was sent, or in the middle of a line.)
            # (The agent's side is gone: so is its command, with what the shell started for it.)
            if p.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(p.pid, signal.SIGTERM)

        shows = [threading.Thread(target=show, args=(pipe, fd), daemon=True)
                 for pipe, fd in ((p.stdout, 1), (p.stderr, 2))]
        for t in shows:
            t.start()
        threading.Thread(target=give, daemon=True).start()
        code = p.wait()
        for t in shows:
            t.join(5)
        tell(code=128 - code if code < 0 else code)


# Serves the agents' commands in ``folder`` until this process ends, under only_beads.
def serve(folder: str, shell: str, places: list[str]) -> None:
    at = address(folder)
    try:
        os.unlink(at)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(at)
    only_beads(places)
    srv.listen(32)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=answer, args=(conn, shell), daemon=True).start()


# Has the city run ``words`` for this process. Returns: the command's exit code.
def call(folder: str, words: list[str]) -> int:
    end = time.monotonic() + WAIT
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(address(folder))
            break
        except OSError as exc:
            s.close()
            if time.monotonic() > end:
                print(f"{words[0]}: the city does not answer ({exc})", file=sys.stderr)
                return 1
            time.sleep(0.5)
    f = s.makefile("rb")
    s.sendall(json.dumps({"words": words, "cwd": os.getcwd(), "env": passed(os.environ)}).encode()
            + b"\n")

    def pump() -> None:
        try:
            while chunk := os.read(0, 1 << 16):
                s.sendall(json.dumps({"data": base64.b64encode(chunk).decode()}).encode() + b"\n")
            s.sendall(b'{"end": true}\n')
        except OSError:
            pass

    threading.Thread(target=pump, daemon=True).start()
    for line in iter(f.readline, b""):
        got = json.loads(line)
        if "code" in got:
            return int(got["code"])
        data = base64.b64decode(got["data"])
        while data:
            data = data[os.write(got["fd"], data):]
    return 1


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(sys.argv[2], sys.argv[3], sys.argv[4:])
    sys.exit(call(sys.argv[2], sys.argv[3:]))
