# harness/runtime/untrusted.py
# Purpose: Runs the target's code (test suites, witnesses, probes, installs) confined, with a fixed network per kind.
# Used by: adapters._shared.project_deps, harness.checks.efficacy, harness.checks.remeasure,
#   harness.checks.repo_target, harness.documents.attachments, harness.runtime.confined_driver and 4
#   other modules.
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
# own listeners; CRATES (Cargo fetching the crates a change names, which runs none of its
# code) the same way crates.io alone; OFFLINE_TESTS (a suite whose packages Haskap fetched
# before) only its own listeners on loopback; every other kind has no network. A kind not in NETWORK is refused,
# and nothing starts where confinement is unavailable (fail closed).
# Reads are limited too (read_scope): no kind reads Haskap's own folders (data, settings,
# state, cache: other runs, conversations, sign-ins) beyond its own working folder and the
# installed toolchains, nor the credential files and folders of sandbox.secret_paths (SSH,
# git, gh, netrc, Docker, GnuPG, keyrings, the coding plans' homes); the attachment reader, which reads only its one file, also reads
# nothing in the home folder or /tmp (confined_driver.scope). The rest of the machine stays
# readable to a test suite and an install, which find their toolchains there.
# Not covered: the truth of the output: a suite can print "passed" or write the report
# it likes.

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import subprocess
import sys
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
# How much of each of stdout and stderr a run keeps when its caller names no
# max_output: a suite (or an install) that prints without end must not grow this
# process's memory without end either. Four million characters a stream is far
# past what any caller reads (what is shown of a run is cut to tens of thousands),
# and _Drain keeps the first quarter and the last three quarters of it, so the
# first failing test's name and the final summary both survive.
MAX_OUTPUT = 4_000_000

# What Haskap runs here, by kind: the target's test suite and Haskap's re-runs of it
# (efficacy, remeasure); Haskap's installs of what a tree declares; a runner's
# ``--version``; reading an attachment (pdftoppm, tesseract); fetching a Rust change's crates;
# running its tests, which need no registry then.
TESTS, INSTALLS, PROBES, ATTACHMENTS = "tests", "installs", "probes", "attachments"
CRATES, OFFLINE_TESTS = "crates", "offline tests"
# Each kind's network (``confine``): fixed, whatever the run's search says.
NETWORK = {TESTS: confine.REGISTRIES, INSTALLS: confine.REGISTRIES, PROBES: confine.NONE,
           ATTACHMENTS: confine.NONE, CRATES: confine.REGISTRIES,
           # (Seatbelt has no loopback-only process yet: there as the project's own tests.)
           OFFLINE_TESTS: confine.REGISTRIES if sys.platform == "darwin" else confine.LOOPBACK}


# Returns: The argv that runs the person's command line ``command`` in this computer's shell:
#   /bin/sh -c; on Windows cmd.exe /d /s /c (as subprocess's shell=True there), since a
#   person's command on Windows is written for it, and no POSIX shell starts in Windows'
#   sandbox. On Windows a command that is only a program named by its full path and its
#   arguments (nothing cmd.exe itself would read: no & | < > ^ % or parentheses, and not a
#   batch file) is that program and those arguments, started directly: cmd.exe in Windows'
#   sandbox starts no program named by a full path ("Access is denied": it looks the path up
#   from the drive's root, which a program in an AppContainer may not list), and would only
#   have started it as it is.
def shell_argv(command: str) -> list[str]:
    if sys.platform != "win32":
        return ["/bin/sh", "-c", command]
    direct = _program_and_arguments(command)
    if direct:
        return direct
    cmd = os.environ.get("ComSpec") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                                    "System32", "cmd.exe")
    return [cmd, "/d", "/s", "/c", command]     # (quoted whole as one argument; /s strips it)


# Returns: Windows command line ``command`` as its program and arguments when it is only a
#   program named by its full path (an existing file, not a batch file) and its arguments,
#   with nothing in it cmd.exe would read itself; [] otherwise.
def _program_and_arguments(command: str) -> list[str]:
    if any(c in command for c in "&|<>^%()\r\n"):
        return []
    from harness.platform.windows import windows_process

    parts = windows_process.split(command.strip())
    if not parts:
        return []
    program = parts[0]
    if (not os.path.isabs(program) or not os.path.isfile(program)
            or program.lower().endswith((".bat", ".cmd"))):
        return []
    return parts


# Runs command confined in cwd with the fixed network of its kind.
# Inputs: command is a shell string (run by /bin/sh -c) or an argv; kind must be a key
#   of NETWORK; writable adds writable paths, readable read-only ones where Haskap's own
#   folders are otherwise hidden; cwd_writable=False leaves cwd read-only;
#   timeout is in seconds (None: no limit). cancel, when set from another thread, stops
#   the command and everything it started (Cancelled). max_output bounds what is
#   kept of stdout and of stderr (the first quarter and the last three quarters,
#   with a cut marker between: _Drain); unnamed, it is MAX_OUTPUT, never
#   unbounded. What it may read is read_scope's.
# Returns: subprocess.CompletedProcess with the argv, exit code, stdout and stderr as
#   text. When confine refuses to start the command (Landlock below ABI 6, the
#   restriction or its self-check failed, the starting process gone), nothing runs
#   and the exit code is 126.
# Errors: ValueError for a kind not in NETWORK, before anything starts (also through
#   confine.command for a registry network without a proxy address);
#   ConfinementRefused through confine_check.require_confined; OSError through
#   subprocess.Popen;
#   subprocess.TimeoutExpired after a timeout, carrying what was printed until then;
#   Cancelled the same way after cancel was set.
#   Any exception while waiting is re-raised after everything was stopped.
# Side effects: Starts this process's registry proxy on first use; creates
#   and removes a scratch directory (cleanup errors ignored, never replacing the
#   result); on every exit path SIGKILLs the process group and every process carrying
#   this run's CHECK_ENV token (_stop). Started with parent=os.getpid(): per
#   confine.command the command and what it started end when this process ends.
def run(command: str | Sequence[str], *, kind: str, cwd: Path,
        writable: Sequence[Path] = (), timeout: float | None = None,
        cwd_writable: bool = True, readable: Sequence[Path] = (),
        cancel: threading.Event | None = None,
        max_output: int | None = None) -> subprocess.CompletedProcess:
    argv = shell_argv(command) if isinstance(command, str) else list(command)
    from harness.runtime import confine_check, terminal_net

    net = NETWORK.get(kind)
    if net is None:
        raise ValueError(f"Haskap names no network for a check of kind {kind!r}: not started")
    # Nothing starts where it could not be confined (ConfinementRefused).
    confine_check.require_confined("check")

    token = secrets.token_hex(12)
    with tempfile.TemporaryDirectory(prefix="haskap-untrusted-",
                                     ignore_cleanup_errors=True) as scratch:
        allowed = [*([cwd] if cwd_writable else []), *writable, Path(scratch)]
        # Registry-only, as a terminal under a prohibited search: the proxy
        # (this process's, started on first use) and the configured indexes
        # on loopback; on loopback nothing else but its own listeners.
        registries = net == confine.REGISTRIES
        hidden, keep = read_scope(kind, cwd)
        proc = subprocess.Popen(
            confine.command(argv, allowed, net=net, hidden=hidden,
                            readable=[*keep, *map(str, readable)],
                            proxy=(terminal_net.crates_proxy() if kind == CRATES
                                   else terminal_net.proxy()).url if registries else "",
                            indexes=terminal_net.loopback_indexes() if registries else (),
                            # Gone with this process too, killed outright: a
                            # UI's or a run's check outlives neither.
                            parent=os.getpid()),
            cwd=str(cwd), text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            env={**confine.environment(subprocess_env(cwd=cwd), scratch), CHECK_ENV: token},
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


# Returns: (hidden, readable) for confine.command: what a run of kind with its working folder
#   cwd may not read, and what stays readable beneath that. Hidden for every kind: Haskap's
#   own folders (data, settings, state, cache, each as written and resolved) and the
#   credential paths of sandbox.secret_paths. ATTACHMENTS also hides the home folder and /tmp
#   (confined_driver.scope). Readable again: cwd, the installed toolchains, and what confine
#   itself loads after the restriction (harness/runtime, Haskap's interpreter); the
#   attachment reader also its own package (harness), and the folder that holds it listed
#   only (confine.LIST_ONLY). A secret path beneath a readable place stays hidden (the deepest
#   rule wins), but not one beneath a writable place: Landlock only grants, and a writable
#   folder is readable whole.
def read_scope(kind: str, cwd: Path) -> tuple[list[str], list[str]]:
    import harness
    from harness import paths
    from harness.runtime import confined_driver, sandbox, toolchains

    listed: list[str] = []
    if kind == ATTACHMENTS:
        hidden = confined_driver.scope()
        package = Path(harness.__file__).parent
        # Its folder only listed, as imports need: what else it holds stays hidden.
        keep, listed = [str(package)], [confine.LIST_ONLY + str(package.parent)]
    else:
        places = [paths.data_dir(), paths.config_dir(), paths.state_dir(), paths.cache_dir()]
        home = paths.default_home()
        if home is not None:
            places.append(home)
        hidden = [*(str(p) for p in places), *(str(Path(p).resolve()) for p in places)]
        keep: list[str] = []
    hidden += [str(p) for p in sandbox.secret_paths()]
    keep += [str(cwd), str(toolchains.install_root()), str(confine.CONFINE_PY.parent),
             sys.prefix, sys.base_prefix]
    return list(dict.fromkeys(hidden)), [*(p for p in dict.fromkeys(keep) if os.path.exists(p)),
                                         *listed]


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
            run_control.signal_popen_group(proc, run_control.KILL)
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


# What one output stream keeps, bounded by keep characters however much is
# written: everything, unchanged, while it fits; past that the first quarter and
# the last three quarters with a "[... N characters cut ...]" line between (the
# shape harness.checks.runner_end.bounded cuts to), so an early failure and the
# final summary both survive a flood. A keep too small for the marker to be
# worth its room keeps only the tail, exactly.
class _Kept:
    def __init__(self, keep: int) -> None:
        self.keep = max(0, keep)
        self.total = 0
        self._parts: list[str] = []      # everything, while it fits
        self._head = ""                  # set once it stops fitting
        self._tail: list[str] = []
        self._tail_len = 0

    # Adds chunk, dropping from the middle once past keep.
    def add(self, chunk: str) -> None:
        self.total += len(chunk)
        if not self.keep:
            return
        if self._head or self._tail:
            self._tail.append(chunk)
            self._tail_len += len(chunk)
            self._trim()
            return
        self._parts.append(chunk)
        if self.total > self.keep:
            whole = "".join(self._parts)
            self._parts = []
            if self.keep < 256:
                self._tail, self._tail_len = [whole[-self.keep:]], self.keep
            else:
                head = self.keep // 4
                self._head = whole[:head]
                tail = whole[-(self.keep - head):]
                self._tail, self._tail_len = [tail], len(tail)

    # Drops tail chunks past the last three quarters of keep (all of it, for a
    # tail-only keep), so what is held stays about keep characters.
    def _trim(self) -> None:
        want = self.keep - len(self._head)
        if self._tail_len <= 2 * want:
            return
        tail = "".join(self._tail)[-want:]
        self._tail, self._tail_len = [tail], len(tail)

    # Returns: The kept text: unchanged while it fit, else head, cut marker, tail.
    def text(self) -> str:
        if self._parts or not self.total:
            return "".join(self._parts)
        tail = "".join(self._tail)[-(self.keep - len(self._head)):] if self.keep else ""
        if not self._head:
            return tail
        cut = self.total - len(self._head) - len(tail)
        return f"{self._head}\n[... {cut} characters cut ...]\n{tail}"


# Reads a process's stdout and stderr to their end on two daemon threads, so the process
# can be waited for and its leftovers stopped without a full pipe blocking it, and
# without a pipe held open by a straggler deciding when the run ends. What is kept of
# each stream is bounded (_Kept): keep characters, or MAX_OUTPUT when keep is None.
class _Drain:
    # Starts one reader thread per output pipe of proc.
    def __init__(self, proc: subprocess.Popen, keep: int | None = None):
        self.keep = MAX_OUTPUT if keep is None else keep
        self.kept = {"out": _Kept(self.keep), "err": _Kept(self.keep)}
        self.threads = [threading.Thread(target=self._read, args=(stream, self.kept[k]),
                                         daemon=True, name="haskap-untrusted-drain")
                        for k, stream in (("out", proc.stdout), ("err", proc.stderr))]
        for t in self.threads:
            t.start()

    # Feeds stream's chunks (reads of 65536 characters) to kept until EOF; OSError
    # or ValueError (a closed stream) ends it quietly. The pipe is always drained
    # to its end, however much is dropped from what is kept.
    @staticmethod
    def _read(stream, kept: _Kept) -> None:
        with contextlib.suppress(OSError, ValueError):
            for chunk in iter(lambda: stream.read(65536), ""):
                kept.add(chunk)

    # Waits up to _DRAIN_SECONDS for each reader thread, then returns (stdout, stderr) as
    # kept so far, so a pipe held open past that does not make the caller wait longer.
    def result(self) -> tuple[str, str]:
        for t in self.threads:
            t.join(timeout=_DRAIN_SECONDS)
        return self.kept["out"].text(), self.kept["err"].text()


# Context manager that suppresses ProcessLookupError and PermissionError (a process
# already gone, or not ours to signal); every other exception propagates.
class _suppress:
    # Returns the context manager itself.
    def __enter__(self):
        return self

    # Returns True, suppressing it, for a ProcessLookupError or PermissionError only.
    def __exit__(self, *exc):
        return exc[0] is not None and issubclass(exc[0], ProcessLookupError | PermissionError)
