# harness/runtime/untrusted.py
# Purpose: Runs the target's code (test suites, witnesses, probes, installs) confined, with a fixed network per kind.
# Used by: harness.runtime.testing, harness.runtime.run_python, harness.decide.evidence,
#   harness.decide.efficacy, harness.loop.measure, and 7 other modules.
# Every run of the target's code (its suite, a reviewer's witness, Haskap's re-runs of
# either, installs, probes, documentation examples, attachment readers) goes through
# confine.command. Enforced by Landlock and seccomp in harness.runtime.confine: the
# process tree may write only beneath cwd (unless cwd_writable=False), the given
# writable paths, its own scratch directory and a few devices, and cannot signal or
# ptrace processes outside its confinement. The environment it gets is reduced to
# confine's allow-list. Its network is fixed by kind (NETWORK), never by the run's web
# search setting: TESTS and INSTALLS reach only the allow-listing proxy
# (terminal_net.AllowListProxy: package registries and configured indexes, matched by
# host name, with the TLS SNI checked) plus, on loopback, configured indexes and their
# own listeners; every other kind has no network. A kind not in NETWORK is refused,
# and nothing starts where confinement is unavailable (fail closed).
# Not covered: reads (anything the outer sandbox shows is readable), and the truth of
# the output: a suite can print "passed" or write the report it likes.
# Checks run on the run's own Python environment when there is one
# (run_python.for_checks) and are not given it writable; only Haskap's own setup and
# installs into it pass it as writable (run_python._setup, _seed, install_declared).

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from harness.runtime import confine
from harness.runtime.run_env import subprocess_env

# Every process a run of untrusted code starts carries this variable, with a
# value of its own (``_sweep``): what it leaves running in another session (a
# server started with `setsid`, a daemon that double-forked) is found by it
# and stopped with the rest, rather than living until the run's sandbox ends,
# holding a port, writing into a tree being deleted, or keeping the output
# pipe open so the run never ends. A process that clears its own environment
# is not found this way.
CHECK_ENV = "HASKAP_CHECK"
# How long the output may take to drain once every process is stopped.
_DRAIN_SECONDS = 10

# What Haskap runs here, by kind: the target's test suite, a reviewer's
# witness and Haskap's re-runs of either (efficacy, evidence, measure,
# completeness, the test report); Haskap's installs of what a tree declares;
# making the run's Python environment (local copies only); a runner's
# ``--version``; a documentation example or a documented ``--help``; reading
# an attachment (pdftoppm, tesseract).
TESTS, INSTALLS, ENVIRONMENT, PROBES, DOC_EXAMPLES, ATTACHMENTS = (
    "tests", "installs", "environment", "probes", "doc-examples", "attachments")
# Each kind's network (``confine``): fixed, whatever the run's search says.
NETWORK = {TESTS: confine.REGISTRIES, INSTALLS: confine.REGISTRIES,
           ENVIRONMENT: confine.NONE, PROBES: confine.NONE, DOC_EXAMPLES: confine.NONE,
           ATTACHMENTS: confine.NONE}


# Lists the network of every kind of process Haskap starts on untrusted code, as a
# run's start records it (events.RunStart.network, through harness.cli).
# Returns: NETWORK plus "git", "editor" and "archive" (none), "browser" ("browser-app":
#   the browser checks' own loopback and npm's registry relay for a Node preparation)
#   and "terminal" ("by-role": each call's RoleStarted.terminal_network). A
#   description only: nothing is enforced here.
def permissions() -> dict[str, str]:
    return {**NETWORK, "git": confine.NONE, "editor": confine.NONE,
            "archive": confine.NONE, "browser": "browser-app", "terminal": "by-role"}


# Runs command confined in cwd with the fixed network of its kind.
# Inputs: command is a shell string (run by /bin/sh -c) or an argv; kind must be a key
#   of NETWORK; writable adds writable paths; cwd_writable=False leaves cwd read-only;
#   timeout is in seconds (None: no limit). cancel, when set from another thread, stops
#   the command and everything it started (Cancelled). max_output keeps only the last
#   max_output characters of stdout and of stderr. scope is (hidden, readable) for
#   confine.command: an agent's own read scope (harness.agents.confined_tools.read_scope).
# Returns: subprocess.CompletedProcess with the argv, exit code, stdout and stderr as
#   text. When confine refuses to start the command (Landlock below ABI 6, the
#   restriction or its self-check failed, the starting process gone), nothing runs
#   and the exit code is 126.
# Errors: ValueError for a kind not in NETWORK, before anything starts (also through
#   confine.command for a registry network without a proxy address);
#   ConfinementRefused through confine_check.require_confined; ProtectionUnavailable
#   through protected_fs.ensure; OSError through subprocess.Popen;
#   subprocess.TimeoutExpired after a timeout, carrying what was printed until then;
#   Cancelled the same way after cancel was set.
#   Any exception while waiting is re-raised after everything was stopped.
# Side effects: Makes the task's protected inputs read-only in the places it may write
#   (protected_fs.ensure); starts this process's registry proxy on first use; creates
#   and removes a scratch directory (cleanup errors ignored, never replacing the
#   result); on every exit path SIGKILLs the process group and every process carrying
#   this run's CHECK_ENV token (_stop). Started with parent=os.getpid(): per
#   confine.command the command and what it started end when this process ends.
def run(command: str | Sequence[str], *, kind: str, cwd: Path,
        writable: Sequence[Path] = (), timeout: float | None = None,
        cwd_writable: bool = True, cancel: threading.Event | None = None,
        max_output: int | None = None,
        scope: tuple[Sequence[str], Sequence[str]] | None = None) -> subprocess.CompletedProcess:
    argv = ["/bin/sh", "-c", command] if isinstance(command, str) else list(command)
    from harness.runtime import (
        confine_check,
        protected_fs,
        run_python,
        sandbox,
        terminal_net,
    )

    net = NETWORK.get(kind)
    if net is None:
        raise ValueError(f"Haskap names no network for a check of kind {kind!r}: not started")
    # Nothing starts where it could not be confined (ConfinementRefused).
    confine_check.require_confined("doc-example" if kind == DOC_EXAMPLES else "check")

    # The task's protected inputs in the places it may write, read-only
    # before it starts (harness.runtime.protected_fs).
    protected_fs.ensure([*([cwd] if cwd_writable else []), *writable])
    token = secrets.token_hex(12)
    with tempfile.TemporaryDirectory(prefix="haskap-untrusted-",
                                     ignore_cleanup_errors=True) as scratch:
        allowed = [*([cwd] if cwd_writable else []), *writable, Path(scratch)]
        # Registry-only, as a terminal under a prohibited search: the proxy
        # (this process's, started on first use) and the configured indexes
        # on loopback; on loopback nothing else but its own listeners.
        registries = net == confine.REGISTRIES
        # The documentation's examples are an agent's code: inside a run's sandbox they read
        # nothing of the run's shared places but their own copy (sandbox.agent_scope).
        hidden, keep = sandbox.agent_scope() if kind == DOC_EXAMPLES else ([], [])
        if scope is not None and scope[0]:
            hidden, keep = list(scope[0]), list(scope[1])
        rp = run_python.current()
        proc = subprocess.Popen(
            confine.command(argv, allowed, net=net, hidden=hidden,
                            readable=[*keep, cwd, *([rp.place] if rp is not None
                                                    and rp.tree is not None else [])]
                            if hidden else (),
                            proxy=terminal_net.proxy().url if registries else "",
                            indexes=terminal_net.loopback_indexes() if registries else (),
                            # Gone with this process too, killed outright: a
                            # UI's or a run's check outlives neither.
                            parent=os.getpid()),
            cwd=str(cwd), text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            # The run's own Python environment first, read-only: what the run's
            # agents installed is what its checks import (run_python).
            env={**run_python.for_checks(confine.environment(subprocess_env(cwd=cwd), scratch),
                                         cwd), CHECK_ENV: token},
            start_new_session=True)
        # Pinned before anything waits for it: its group is reached through this pidfd
        # after it was reaped too, never by a number another group may hold by then.
        from harness.runtime import run_control

        pinned = run_control.pin_child(proc)
        pin = pinned[0] if pinned is not None else None
        try:
            out = _Drain(proc, max_output)
            try:
                _wait(proc, timeout, cancel)
            except Cancelled as exc:
                _stop(proc, token, pin)
                exc.stdout, exc.stderr = out.result()
                raise
            except subprocess.TimeoutExpired as exc:
                _stop(proc, token, pin)
                # What it printed before it was stopped: why it hung is often there.
                exc.stdout, exc.stderr = out.result()
                raise
            except BaseException:
                # Interrupted (a stop, a cancelled stage): nothing it started runs on.
                _stop(proc, token, pin)
                raise
            # Whatever it left running goes with it: a test suite's background
            # process has no business outliving the suite.
            _stop(proc, token, pin)
        finally:
            if pin is not None:
                os.close(pin)
        stdout, stderr = out.result()
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


# The command was stopped because its caller set cancel; stdout and stderr hold what it
# printed until then.
class Cancelled(Exception):
    stdout: str = ""
    stderr: str = ""


# Waits for proc to end: as proc.wait(timeout) without cancel; with it, in short waits that
# check cancel between them.
# Errors: subprocess.TimeoutExpired after timeout seconds; Cancelled once cancel is set.
def _wait(proc: subprocess.Popen, timeout: float | None,
          cancel: threading.Event | None) -> None:
    if cancel is None:
        proc.wait(timeout=timeout)
        return
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        if cancel.is_set():
            raise Cancelled("stopped")
        step = 0.2 if end is None else max(0.0, min(0.2, end - time.monotonic()))
        try:
            proc.wait(timeout=step)
            return
        except subprocess.TimeoutExpired:
            if end is not None and time.monotonic() >= end:
                raise subprocess.TimeoutExpired(proc.args, timeout) from None


# Stops everything a run started: SIGKILL to its process group (the command starts its
# own session) through pin, the pidfd taken when it started (run_control.signal_group), then
# _sweep for processes carrying token, then waits up to _DRAIN_SECONDS for proc to be reaped.
# Without a pin the group is signalled by its number only while proc is not reaped. A process
# already gone or not ours to signal is ignored.
def _stop(proc: subprocess.Popen, token: str, pin: int | None = None) -> None:
    from harness.runtime import run_control

    if pin is not None:
        run_control.signal_group(pin, proc.pid, signal.SIGKILL)
    elif proc.returncode is None:
        with _suppress():
            os.killpg(proc.pid, signal.SIGKILL)
    _sweep(token)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=_DRAIN_SECONDS)


# SIGKILLs every other process whose /proc/<pid>/environ holds CHECK_ENV=token, in two
# passes (one may have forked while the first ran).
# Returns: How many signals were sent.
# A process whose environ cannot be read, or that removed the token from its own
# environment, is not found. An unreadable /proc ends the sweep with the count so far.
def _sweep(token: str) -> int:
    needle = f"{CHECK_ENV}={token}".encode()
    killed = 0
    for _ in range(2):
        try:
            pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return killed
        for pid in pids:
            if pid == os.getpid():
                continue
            # Pinned before its environment is read, so the process signalled is the one
            # that carried the token, not one that took its pid since.
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                continue
            try:
                with open(f"/proc/{pid}/environ", "rb") as f:
                    found = needle in f.read().split(b"\0")
                if found:
                    with _suppress():
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                        killed += 1
            except OSError:
                continue
            finally:
                os.close(fd)
    return killed


# Reads a process's stdout and stderr to their end on two daemon threads, so the process
# can be waited for and its leftovers stopped without a full pipe blocking it, and
# without a pipe held open by a straggler deciding when the run ends.
# State: parts holds the text chunks read so far, by "out" and "err"; with keep, only about
#   the last keep characters of each.
class _Drain:
    # Starts one reader thread per output pipe of proc.
    def __init__(self, proc: subprocess.Popen, keep: int | None = None):
        self.keep = keep
        self.parts: dict[str, list[str]] = {"out": [], "err": []}
        self.threads = [threading.Thread(target=self._read, args=(stream, self.parts[k]),
                                         daemon=True, name="haskap-untrusted-drain")
                        for k, stream in (("out", proc.stdout), ("err", proc.stderr))]
        for t in self.threads:
            t.start()

    # Appends stream's chunks (reads of 65536 characters) to into until EOF, keeping only
    # the last keep characters when keep is set; OSError or ValueError (a closed stream)
    # ends it quietly.
    def _read(self, stream, into: list[str]) -> None:
        with contextlib.suppress(OSError, ValueError):
            if not self.keep:
                into.extend(iter(lambda: stream.read(65536), ""))
                return
            held = 0
            for chunk in iter(lambda: stream.read(65536), ""):
                into.append(chunk)
                held += len(chunk)
                if held > 2 * self.keep:
                    tail = "".join(into)[-self.keep:]
                    into[:] = [tail]
                    held = len(tail)
            if held > self.keep:
                into[:] = ["".join(into)[-self.keep:]]

    # Waits up to _DRAIN_SECONDS for each reader thread, then returns (stdout, stderr) as
    # read so far, so a pipe held open past that does not make the caller wait longer.
    def result(self) -> tuple[str, str]:
        for t in self.threads:
            t.join(timeout=_DRAIN_SECONDS)
        return "".join(self.parts["out"]), "".join(self.parts["err"])


# Context manager that suppresses ProcessLookupError and PermissionError (a process
# already gone, or not ours to signal); every other exception propagates.
class _suppress:
    # Returns the context manager itself.
    def __enter__(self):
        return self

    # Returns True, suppressing it, for a ProcessLookupError or PermissionError only.
    def __exit__(self, *exc):
        return exc[0] is not None and issubclass(exc[0], ProcessLookupError | PermissionError)
