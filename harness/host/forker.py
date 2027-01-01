# harness/host/forker.py
# Purpose: Starts host runs (`harness host run|resume|back ...`) from one process that has loaded Haskap
#   already, so runs side by side share that memory and start at once: each is forked from it. Run on
#   its own, every run loaded LangGraph and Haskap again, about 90 MB each.
# Used by: harness.ui.host_runs (spawn, for every run this window starts; ahead, when one may start soon), itself (`python -m
#   harness.host.forker`, the process runs are forked from), tests/host/test_forker.py.
#
# Linux only: a fork that goes on without a new program is not safe on macOS, and Windows has none.
# There, and whenever it cannot be used here, spawn returns None and the caller starts the run as a
# program of its own, which does the same.
#
#   * One process per environment and folder runs are started with, started with the first run and
#     ended once it had none for IDLE_SECONDS. It is started ahead of the first run (ahead: loading takes a second
#     or more on a slow computer) only with AHEAD_FREE_MB of memory free: it holds about 60 MB. It has one thread, holds no key and no run's data, and
#     opens nothing but the socket to this window.
#   * A run forked from it is what it would be as a program: its own session, folder, output and
#     command line (what `ps` and Haskap's own look at a run's process show), and then
#     harness.cli.main on its arguments.
#   * Haskap's code changed since it was loaded (an update, a checkout edited): it says so, and a
#     new one is started.
#   * This window ends: the runs go on, as before; the process ends after the last of them.
#
# The socket (SOCK_SEQPACKET): {} from the process once it has loaded Haskap; to it {"args", "cwd"} with the run's
# output file and a socket for it alone; on that one {"pid"} with its pidfd, then {"code"} when it ended; or {"no": why} and nothing starts.

from __future__ import annotations

import contextlib
import ctypes
import gc
import importlib
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path

IDLE_SECONDS = 300
# How much memory must be free, in MB, for it to be started before a run asks for it.
AHEAD_FREE_MB = 1536
# The longest a run's start waits for the process to have loaded Haskap and forked it.
START_SECONDS = 20
# The room a run's command line has (its process's own is written over).
LINE_BYTES = 8192
_MESSAGE = 65536
# What a run loads, loaded once here. None of them starts a thread or reads a key as it is imported.
MODULES = (
    "adapters._shared.agent_project", "adapters._shared.ask_tool", "adapters._shared.grant_env",
    "adapters._shared.host_agents", "adapters._shared.injail.confine", "adapters._shared.injail.helper_bin",
    "adapters._shared.jail_path", "adapters._shared.model_env", "adapters._shared.outputs",
    "adapters._shared.own_sessions", "adapters._shared.search_env", "adapters._shared.skills",
    "adapters._shared.terminal", "adapters._shared.web_tool", "harness.checks.gate",
    "harness.checks.review", "harness.cli", "harness.entries.accounts", "harness.entries.areas",
    "harness.entries.ask_person", "harness.entries.entry_cache", "harness.entries.homes",
    "harness.entries.inbound", "harness.entries.injection", "harness.entries.install",
    "harness.entries.licence_accept", "harness.entries.local_pins", "harness.entries.meter_service",
    "harness.entries.needs", "harness.entries.packs", "harness.entries.rehost", "harness.entries.remote",
    "harness.entries.risk_service", "harness.entries.run", "harness.entries.search_service",
    "harness.entries.senders", "harness.entries.shared_files", "harness.entries.shelves",
    "harness.entries.signals", "harness.entries.signin_hold", "harness.entries.steering",
    "harness.entries.step", "harness.entries.target", "harness.entries.vendor_signins",
    "harness.entries.way_out", "harness.experiments", "harness.github.auth", "harness.github.person",
    "harness.host.checks", "harness.host.cli", "harness.host.deliverables", "harness.host.estimate",
    "harness.host.evidence", "harness.host.extracted", "harness.host.graph", "harness.host.journal",
    "harness.host.lead", "harness.host.live_driving", "harness.host.modifiers", "harness.host.refusals",
    "harness.host.routes", "harness.host.run_key_files", "harness.host.saved_agents",
    "harness.host.subcycle", "harness.install", "harness.local_llm.server", "harness.machines.beside",
    "harness.machines.placement", "harness.platform.linux.netjail",
    "harness.platform.linux.netjail_forward", "harness.providers.accounts", "harness.providers.api_limits",
    "harness.providers.chain", "harness.providers.client_models", "harness.providers.local_models",
    "harness.providers.models_dev", "harness.providers.route_policy", "harness.providers.search.routes",
    "harness.providers.search.search", "harness.providers.translation", "harness.record.audit",
    "harness.record.budget", "harness.record.prices", "harness.review.families",
    "harness.runtime.binfmt_jail", "harness.runtime.browser_relay", "harness.runtime.confine",
    "harness.runtime.confine_check", "harness.runtime.container_files", "harness.runtime.egress_guard",
    "harness.runtime.env_exec", "harness.runtime.git_ops", "harness.runtime.host_view",
    "harness.runtime.memory_limit", "harness.runtime.model_orders", "harness.runtime.pause_request",
    "harness.runtime.provider_keys", "harness.runtime.proxy", "harness.runtime.remote_access",
    "harness.runtime.risk_model", "harness.runtime.root_move", "harness.runtime.run_control",
    "harness.runtime.run_keys", "harness.runtime.sandbox", "harness.runtime.search_settings",
    "harness.runtime.served", "harness.runtime.switchgate", "harness.runtime.terminal_net",
    "harness.subscription.broker", "harness.subscription.claude_code",
    "harness.subscription.claude_runtime", "harness.subscription.draft_text",
    "harness.subscription.native_claude", "harness.subscription.native_codex",
    "harness.subscription.policy")


# Returns: Python's command line for module ``name`` of Haskap's started in folder ``cwd``. The folder Haskap was started
#   in is mostly a project's, where Python would take that project's own json.py or yaml.py, which an agent may have
#   written, for the module of that name: it does not look there (-P). In Haskap's own folder it finds Haskap by it.
def command(name: str, cwd: str | Path) -> list[str]:
    from harness.paths import harness_root

    return [sys.executable, *([] if os.path.realpath(cwd) == str(harness_root()) else ["-P"]), "-m", name]


# The command line of the process itself, in the process.
ITSELF = [sys.executable, *(["-P"] if sys.flags.safe_path else []), "-m", "harness.host.forker"]

_LOCK = threading.Lock()
# The process runs are forked from now: {"key", "proc", "sock"}, or {}.
_NOW: dict = {}
# The runs this window has started and still watches.
_RUNS: weakref.WeakSet[Forked] = weakref.WeakSet()


# ------------------------------------------------------------------ this window's side

# A run forked from the process, with what its starter uses of subprocess.Popen.
class Forked:

    def __init__(self, args: list[str], pid: int, pidfd: int, sock: socket.socket) -> None:
        self.args, self.pid, self.returncode = args, pid, None
        self._pidfd, self._sock, self._lock = pidfd, sock, threading.Lock()
        _RUNS.add(self)

    def __del__(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self._pidfd)
        self._sock.close()

    # Waits up to ``seconds`` (None: until then) for it to end. Returns: whether it has.
    def _ended(self, seconds: float | None) -> bool:
        with self._lock:
            if self.returncode is not None:
                return True
            wait = None if seconds is None else max(0, int(seconds * 1000))
            p = select.poll()
            p.register(self._pidfd, select.POLLIN)
            if not p.poll(wait):
                return False
            # Its parent says how it ended. (Gone before it could: 0, as subprocess has it for a
            # child someone else waited for.)
            self._sock.settimeout(5)
            try:
                self.returncode = int(json.loads(self._sock.recv(_MESSAGE) or b"{}").get("code") or 0)
            except (OSError, ValueError):
                self.returncode = 0
            return True

    def poll(self) -> int | None:
        return self.returncode if self._ended(0) else None

    def wait(self, timeout: float | None = None) -> int:
        if not self._ended(timeout):
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode

    def send_signal(self, sig: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            signal.pidfd_send_signal(self._pidfd, sig)

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        self.send_signal(signal.SIGKILL)


# Starts ``argv`` (``command``'s for harness.cli, then its arguments) in folder ``cwd`` with environment ``env``, its output to
#   file descriptor ``out``, in a session of its own, forked from the process that has Haskap loaded.
# Returns: The run (Forked), or None when it cannot be started so: nothing was started then.
def spawn(argv: list[str], *, cwd: str, env: dict[str, str], out: int) -> Forked | None:
    begins = command("harness.cli", cwd)
    if sys.platform != "linux" or argv[:len(begins)] != begins or len(_line(argv)) > LINE_BYTES:
        return None
    with _LOCK:
        for _ in range(2):           # (once more when it had ended, or its code had changed)
            try:
                got = _ask(argv, cwd, env, out)
            except OSError:
                got = {}
            if isinstance(got, Forked):
                return got
            _drop()
            if not got.get("again"):
                return None
    return None


# Starts the process runs in folder ``cwd`` with environment ``env`` are forked from ahead of the first of them, so that it
#   finds Haskap loaded: when there is none now, and with memory to spare. It ends after IDLE_SECONDS without a run.
# Returns: Whether it was started. (It never waits, and what cannot be done is left to the run's own start.)
def ahead(*, cwd: str, env: dict[str, str]) -> bool:
    from harness.tool_search.worker import available_mb

    if sys.platform != "linux" or (available_mb() or 0) < AHEAD_FREE_MB:
        return False
    if not _LOCK.acquire(blocking=False):
        return False             # (a run is being started: it starts the process itself)
    try:
        if _NOW and _NOW["proc"].poll() is None:
            return False
        _drop()
        _start(cwd, env)
        return True
    except OSError:
        return False
    finally:
        _LOCK.release()


# Waits up to ``seconds`` until the process runs are forked from has loaded what they need, or is gone.
def loaded(seconds: float) -> None:
    sock = _NOW.get("sock")
    if sock is None:
        return
    with contextlib.suppress(OSError, ValueError):       # (closed meanwhile)
        p = select.poll()
        p.register(sock, select.POLLIN)
        p.poll(int(seconds * 1000))


# Returns: Whether a run this window started so is still going.
def at_work() -> bool:
    return any(run.poll() is None for run in list(_RUNS))


# Asks the process for a run (spawn). Returns: it, or {"again": whether a new process may do it}.
# Errors: OSError when the process cannot be started or is gone.
def _ask(argv: list[str], cwd: str, env: dict[str, str], out: int) -> Forked | dict:
    fresh = _NOW.get("key") != (cwd, env) or _NOW["proc"].poll() is not None
    if fresh:
        _drop()
        _start(cwd, env)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        with theirs:
            socket.send_fds(_NOW["sock"], [json.dumps({"args": argv, "cwd": cwd}).encode()],
                            [out, theirs.fileno()])
        ours.settimeout(START_SECONDS)
        try:
            said, fds, _flags, _addr = socket.recv_fds(ours, _MESSAGE, 1)
        except TimeoutError:
            # It must not start the run later, beside the one started instead.
            _NOW["proc"].kill()
            _NOW["proc"].wait()
            ours.settimeout(0)
            said, fds, _flags, _addr = socket.recv_fds(ours, _MESSAGE, 1)
        got = json.loads(said or b"{}")
    except (OSError, ValueError):
        ours.close()
        return {"again": not fresh}
    if not got.get("pid") or not fds:
        ours.close()
        return {"again": not fresh}
    return Forked(argv, int(got["pid"]), fds[0], ours)


# Starts the process runs are forked from, for folder ``cwd`` and environment ``env``.
# Errors: OSError.
def _start(cwd: str, env: dict[str, str]) -> None:
    from harness.runtime import child_reaper
    from harness.runtime.run_env import subprocess_env

    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with theirs:
        proc = subprocess.Popen(
            [*command("harness.host.forker", cwd), str(theirs.fileno()), "-" * LINE_BYTES],
            cwd=cwd, env=subprocess_env(env), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, pass_fds=(theirs.fileno(),), start_new_session=True)
    child_reaper.watch(proc)
    _NOW.update(key=(cwd, env), proc=proc, sock=ours)


# Lets the process go: it ends once the runs it started have.
def _drop() -> None:
    sock = _NOW.get("sock")
    _NOW.clear()
    if sock is not None:
        sock.close()


# The window closes: lets the process go, and ends it at once where no run of this window is going.
def let_go() -> None:
    with _LOCK:
        proc = None if at_work() else _NOW.get("proc")
        _drop()
        if proc is not None:
            proc.terminate()


# Returns: ``argv`` as a process's command line is kept (/proc/<pid>/cmdline).
def _line(argv: list[str]) -> bytes:
    return b"".join(os.fsencode(a) + b"\0" for a in argv)


# ------------------------------------------------------------------ the process runs are forked from

# Makes this process's command line read ``argv``. (Its arguments' own memory is written over, which
#   was made LINE_BYTES long for this; the rest of it is emptied.)
def _call_it(argv: list[str]) -> None:
    raw = Path("/proc/self/stat").read_bytes()
    at = raw[raw.rindex(b")") + 2:].split()
    start, end = int(at[45]), int(at[46])         # (arg_start and arg_end, proc_pid_stat(5) 48, 49)
    line = _line(argv)
    if start and len(line) <= end - start:
        ctypes.memset(start, 0, end - start)
        ctypes.memmove(start, line, len(line))


# Returns: The files of every module of Haskap's loaded here, one a line. (One string: looking at each
#   module before each fork would write to the memory they share.)
def _files() -> str:
    return "\n".join(m.__file__ for name, m in list(sys.modules.items())
                     if name.split(".")[0] in ("harness", "adapters", "__main__") and getattr(m, "__file__", None))


# Returns: What tells whether one of ``files`` (_files) has changed.
def _stamp(files: str) -> int:
    out = []
    for path in files.split("\n"):
        with contextlib.suppress(OSError):
            st = os.stat(path)
            out.append((path, st.st_mtime_ns, st.st_size))
    return hash(tuple(out))


# While it lasts, pydantic (LangChain is made with it) does not look through every installed package for plugins of its
#   own: Haskap has none, and on a hard disk that took a second and more.
@contextlib.contextmanager
def _no_plugins():
    name = "PYDANTIC_DISABLE_PLUGINS"
    if name in os.environ:
        yield
        return
    os.environ[name] = "__all__"
    try:
        yield
    finally:
        del os.environ[name]


# Loads what a run loads, then forks one for each request on ``sock`` until this window is gone and
#   the last run it started has ended, or there was none for IDLE_SECONDS.
# Returns: The arguments of the run this process now is (in a fork of it), or None (it is done).
def _serve(sock: socket.socket) -> list[str] | None:
    from harness.host import read_ahead

    read_ahead.ask(read_ahead.RUN)
    with _no_plugins():
        for name in MODULES:
            importlib.import_module(name)
        # (Making it loads each command's own module.)
        importlib.import_module("harness.cli").build_parser()
    # (And the accounts entries know, which are read when they are first asked for.)
    from harness.entries import accounts, intercept

    _known = (accounts.ACCOUNTS, intercept.SERVICES)
    files = _files()
    code = _stamp(files)
    read_ahead.keep(read_ahead.RUN)
    # (What is loaded is kept out of the garbage collector's rounds, which would write to all of it,
    # and so copy it, in every run; here they are off, as each would part this process from its runs.)
    gc.collect()
    gc.disable()
    gc.freeze()
    # (The window hears that all is loaded: loaded.)
    with contextlib.suppress(OSError):
        sock.send(b"{}")
    runs: dict[int, tuple[int, socket.socket]] = {}       # {pidfd: (pid, the run's socket)}
    wait = select.poll()
    wait.register(sock, select.POLLIN)
    asked, idle = True, time.monotonic()
    while asked or runs:
        ready = wait.poll(None if runs else max(0, int((idle + IDLE_SECONDS - time.monotonic()) * 1000)))
        if not ready:
            return None
        for fd, _event in ready:
            if fd in runs:
                pid, said = runs.pop(fd)
                wait.unregister(fd)
                os.close(fd)
                code_ = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
                with contextlib.suppress(OSError), said:
                    said.send(json.dumps({"code": code_}).encode())
                idle = time.monotonic()
                continue
            raw, fds = b"", []
            # (Reset: the window went without having read that all is loaded.)
            with contextlib.suppress(ConnectionResetError):
                raw, fds, _flags, _addr = socket.recv_fds(sock, _MESSAGE, 2)
            if not raw:
                asked = False
                wait.unregister(sock)
                continue
            out, said = fds[0], socket.socket(fileno=fds[1])
            if len(os.listdir("/proc/self/task")) != 1 or _stamp(files) != code:
                # (Its code has changed; or a library started a thread, which a fork would lose.)
                with said, contextlib.suppress(OSError):
                    said.send(json.dumps({"no": "stale"}).encode())
                os.close(out)
                continue
            req = json.loads(raw)
            # (Named before it is made, so whoever is told of it finds it by its name at once.)
            _call_it(req["args"])
            pid = os.fork()
            if pid:
                _call_it(ITSELF)
            else:
                for x, (_pid, other) in runs.items():
                    os.close(x)
                    other.close()
                sock.close()
                said.close()
                _become(req, out)
                return _arguments(req["args"])
            os.close(out)
            pidfd = os.pidfd_open(pid)
            runs[pidfd] = (pid, said)
            wait.register(pidfd, select.POLLIN)
            with contextlib.suppress(OSError):
                socket.send_fds(said, [json.dumps({"pid": pid}).encode()], [pidfd])
    return None


# Returns: The arguments of harness.cli in the command line ``argv``.
def _arguments(argv: list[str]) -> list[str]:
    return argv[argv.index("harness.cli") + 1:]


# Makes this fork the run ``req`` asks for: its session, folder and arguments, and output to ``out``.
def _become(req: dict, out: int) -> None:
    gc.enable()
    os.setsid()
    os.chdir(req["cwd"])
    os.dup2(out, 1)
    os.dup2(out, 2)
    os.close(out)
    sys.argv = ["harness.cli", *_arguments(req["args"])]


# The process itself (argv: its socket's descriptor, then the room for a run's command line).
# Returns: Its exit code, or that of the run a fork of it became.
def main() -> int:
    _call_it(ITSELF)
    args = _serve(socket.socket(fileno=int(sys.argv[1])))
    if args is None:
        return 0
    from harness import cli

    return cli.main(args)


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        sys.exit(main())
