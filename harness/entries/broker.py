# harness/entries/broker.py
# Purpose: The supervisor's side of running a catalog entry. A run executes inside Haskap's
#   outer sandbox, where no further bubblewrap can start; this broker runs outside it (as
#   a service of the run's supervisor, like the browser-session and plan brokers) and
#   starts each entry in its own jail (harness.runtime.jail) when the run asks, then
#   pauses, resumes or stops it and reports how it exited.
# Used by: harness.cli (started for a run whose workflow runs entries), harness.entries.run
#   (the client inside the run), tests/entries.
#
# The run is not trusted to say what the jail may reach. Every request is checked here:
# the entry must be listed and installed as pinned; what it may read is its installation,
# its upstream copy, its adapter folder, the shared in-jail helpers and the run's own
# writable places; what it may write is only the run's writable places; its two sockets
# (the proxy relay and the risk service) must be in the run's private /tmp; its command
# must start from what it may read or from the system's binaries. Anything else is refused
# and nothing starts.
#
# Protocol: one JSON object per line over a Unix socket, one connection per launch. The run
# sends {"op": "launch", ...}; the broker answers {"event": "started"} or {"event":
# "refused", "reason"}; then the run may send {"op": "pause" | "resume" | "stop"}; the
# broker ends with {"event": "exited", "returncode", "stopped"}.

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

from harness.entries import install, registry
from harness.runtime import jail
from harness.runtime.run_env import subprocess_env

SOCKET_NAME = "haskap-entries.sock"
SOCKET_ENV = "HASKAP_ENTRY_BROKER"
PROXY_INSIDE = "/run/haskap-proxy.sock"
RISK_INSIDE = "/run/haskap-risk.sock"
# The loopback port the forwarder listens on inside every entry's jail (the jail has a
# network namespace of its own, so the port is the same for every entry).
PROXY_PORT = 18080
SYSTEM_BIN = (Path("/usr/bin"), Path("/bin"), Path("/usr/local/bin"))
# The stdlib forwarder run inside the jail (127.0.0.1:PROXY_PORT to the proxy relay).
FORWARDER = Path(__file__).resolve().parent.parent / "subscription" / "claude_forward.py"
STOP_GRACE = 10.0
# A proxy grant token (harness.runtime.proxy.ProxyState.mint): "hx-" and 32 url-safe
# characters.
GRANT_TOKEN = re.compile(r"hx-[A-Za-z0-9_-]{32}")


class Refused(ValueError):
    pass


def _within(path: Path, roots: list[Path]) -> bool:
    return any(path == r or r in path.parents for r in roots)


def _real(raw: str) -> Path:
    p = Path(raw)
    if not p.is_absolute():
        raise Refused(f"not an absolute path: {raw}")
    return p.resolve()


# Returns: The system Python the forwarder runs with inside the jail.
def _system_python() -> str:
    for c in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.access(c, os.X_OK):
            return c
    raise Refused("no system python3 for the network forwarder (/usr/bin/python3)")


# The pids of ``root`` and every process below it (from /proc).
def _tree(root: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                ppid = int(fh.read().rpartition(b")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def _signal_tree(root: int, sig: int) -> None:
    for pid in _tree(root):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


# Starts entries for one run. ``private_tmp`` is the host folder the run sees as /tmp;
# ``writable`` are the run's writable places (its records, worktrees and scratch).
class Broker:

    def __init__(self, path: Path, *, private_tmp: Path, writable: list[Path],
                 base: Path | None = None) -> None:
        self.path = Path(path)
        self.private_tmp = Path(private_tmp).resolve()
        self.writable = [Path(w).resolve() for w in writable]
        self.base = base
        self._srv: socket.socket | None = None
        self._closed = threading.Event()
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    def start(self) -> Broker:
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(str(self.path))
        finally:
            os.umask(old)
        srv.listen(16)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True, name="entry-broker").start()
        return self

    # Stops accepting and stops every entry still running.
    def stop(self) -> None:
        self._closed.set()
        if self._srv is not None:
            with contextlib.suppress(OSError):
                self._srv.close()
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            self._end(p)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    # The host path of a socket the run named by its own view of /tmp.
    def _tmp_path(self, raw: str) -> Path:
        if not raw.startswith("/tmp/"):
            raise Refused(f"a socket must be in the run's private /tmp: {raw}")
        p = (self.private_tmp / raw[len("/tmp/"):]).resolve()
        if self.private_tmp not in p.parents:
            raise Refused(f"a socket must be in the run's private /tmp: {raw}")
        return p

    # Returns: The jail command, the environment it was asked for (credentials still to be
    #   stripped by the caller, subprocess_env) and the grant tokens in it that pass.
    # Errors: Refused naming what is not allowed.
    def command(self, req: dict) -> tuple[list[str], dict[str, str], dict[str, str]]:
        entry = registry.get(str(req.get("entry") or ""), self.base)
        if entry is None:
            raise Refused(f"no catalog entry {req.get('entry')!r}")
        installed = install.installed(entry)
        if installed is None:
            raise Refused(f"{entry.manifest.name} is not installed as pinned")
        plan = req.get("plan") or {}
        argv = [str(a) for a in plan.get("argv") or []]
        if not argv:
            raise Refused("nothing to start")
        from harness.paths import harness_root

        shared = (self.base or harness_root()) / "adapters" / "_shared" / "injail"
        readable = [installed.resolve(), entry.source_dir.resolve(),
                    entry.adapter_dir.resolve(), shared.resolve(), *self.writable]
        interpreter = install.interpreter_root(installed)
        if interpreter is not None:
            # The interpreter its installed environment was made from (its python is a
            # link to it), read-only.
            readable.append(interpreter.resolve())
        # Each path is checked where it really is (links resolved), and bound there at the
        # path the run named, so links inside the entry's installation still lead to it.
        ro_named = [(Path(str(p)), _real(str(p))) for p in plan.get("ro") or []]
        rw_named = [(Path(str(p)), _real(str(p))) for p in plan.get("rw") or []]
        ro, rw = [r for _n, r in ro_named], [r for _n, r in rw_named]
        for p in ro:
            if not _within(p, readable):
                raise Refused(f"{entry.manifest.name} may not read {p}")
        for p in rw:
            if not _within(p, self.writable):
                raise Refused(f"{entry.manifest.name} may not write {p}")
        chdir = _real(str(plan.get("chdir") or ""))
        if not _within(chdir, [*ro, *rw]):
            raise Refused(f"its working directory {chdir} is not one it may use")
        first = Path(argv[0])
        if not first.is_absolute() or not (_within(first.parent.resolve(), [*ro, *rw])
                                           or first.parent in SYSTEM_BIN):
            raise Refused(f"its command {argv[0]} is not in what it may run")
        proxy_sock = self._tmp_path(str(req.get("proxy_socket") or ""))
        mounts = ([("--ro-bind", str(real), str(named)) for named, real in ro_named]
                  + [("--bind", str(real), str(named)) for named, real in rw_named])
        env = {str(k): str(v) for k, v in (plan.get("env") or {}).items()}
        env.setdefault("PATH", "/usr/bin:/bin")
        risk = str(req.get("risk_socket") or "")
        if risk:
            mounts.append(("--bind", str(self._tmp_path(risk)), RISK_INSIDE))
            env["HASKAP_RISK_SOCKET"] = RISK_INSIDE
        layout = jail.JailSpec(chdir=chdir, mounts=tuple(mounts), forward=jail.Forward(
            socket=proxy_sock, forwarder=FORWARDER, port=PROXY_PORT,
            python=_system_python(), inside=PROXY_INSIDE))
        cmd = jail.argv(layout, argv, missing=Refused(
            "bubblewrap (bwrap) is not installed, so the entry cannot be kept in a sandbox "
            "of its own; not starting it"))
        # Credentials are stripped (subprocess_env), whatever variable holds them; a
        # Haskap grant token is not one (it is worth nothing outside the run's proxy, and
        # only until the grant is revoked), so a variable holding exactly one passes, under
        # whatever name the entry's client reads its key from.
        tokens = {k: v for k, v in env.items() if GRANT_TOKEN.fullmatch(v)}
        return cmd, env, tokens

    def _end(self, proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        _signal_tree(proc.pid, signal.SIGCONT)
        _signal_tree(proc.pid, signal.SIGTERM)
        deadline = time.monotonic() + STOP_GRACE
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if proc.poll() is None:
            _signal_tree(proc.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            f = conn.makefile("rwb", buffering=0)

            def send(obj: dict) -> None:
                with contextlib.suppress(OSError):
                    f.write(json.dumps(obj).encode() + b"\n")

            try:
                req = json.loads(f.readline() or b"{}")
                if not isinstance(req, dict) or req.get("op") != "launch":
                    raise Refused("the first message must be a launch")
                cmd, asked, tokens = self.command(req)
            except (Refused, ValueError, OSError) as exc:
                send({"event": "refused", "reason": str(exc)})
                return
            proc = subprocess.Popen(cmd, env={**subprocess_env(asked, harness_tools=False),
                                              **tokens}, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            with self._lock:
                self._procs.add(proc)
            stopped = threading.Event()
            tail: list[bytes] = []

            def drain() -> None:
                assert proc.stdout is not None
                for line in proc.stdout:
                    tail.append(line)
                    del tail[:-40]

            threading.Thread(target=drain, daemon=True).start()
            send({"event": "started", "pid": proc.pid})

            def controls() -> None:
                for line in iter(f.readline, b""):
                    try:
                        op = json.loads(line).get("op")
                    except (ValueError, AttributeError):
                        continue
                    if op == "pause":
                        _signal_tree(proc.pid, signal.SIGSTOP)
                    elif op == "resume":
                        _signal_tree(proc.pid, signal.SIGCONT)
                    elif op == "stop":
                        stopped.set()
                        self._end(proc)
                # The run went away: nothing may keep running for it.
                stopped.set()
                self._end(proc)

            threading.Thread(target=controls, daemon=True).start()
            code = proc.wait()
            with self._lock:
                self._procs.discard(proc)
            send({"event": "exited", "returncode": code, "stopped": stopped.is_set(),
                  "output": b"".join(tail).decode("utf-8", "replace")[-4000:]})


# A broker for one run, its socket in ``private_tmp`` (the run sees it at /tmp/SOCKET_NAME).
# Returns: (the environment naming the socket inside the run, the stop function).
def start(private_tmp: Path, writable: list[Path], *, base: Path | None = None):
    b = Broker(Path(private_tmp) / SOCKET_NAME, private_tmp=private_tmp,
               writable=writable, base=base).start()
    return {SOCKET_ENV: "/tmp/" + SOCKET_NAME}, b.stop
