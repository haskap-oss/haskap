# harness/agents/confined_terminal.py
# Purpose: An agent's terminal: the SDK terminal, started confined or not at all.
# Used by: harness.agents.confined_tools (imports it so its registration runs); the OpenHands
#   SDK tool registry, under the SDK terminal's own name.
#
# The SDK's terminal picks its kind of session itself. Given
# terminal_type="subprocess" and shell_path (confined_shell) it starts the shell
# through harness/runtime/confine.py, but on every reset (asked for by the model
# with reset: true, or automatic when the shell has exited) it chooses again with
# no type, which means tmux where tmux is installed, and tmux's pane runs
# /bin/bash without Landlock or the connection supervisor.
# ConfinedTerminalTool is registered under the terminal's name (the model sees the
# SDK's tool unchanged) and uses ConfinedTerminalExecutor, which:
# - refuses to start without what confinement needs (require_confined), or with
#   any terminal type but subprocess, any shell but confined_shell, no network
#   mode, or another confine.py;
# - makes every session itself as a subprocess session, on reset too;
# - checks each session from outside once its shell is up, before any command
#   reaches it (check_session); a failing session is closed and the call raises
#   ConfinementRefused with the reasons;
# - checks again before a command when the session is not the one it checked, so
#   a new way of starting sessions in an SDK update is caught as well;
# - on an interrupt (the SDK's, when the conversation's task is cancelled: a stop)
#   and on close, ends the session's whole tree itself first (end_session_tree),
#   then closes the session; a command still waited on then ends at its next poll
#   (_reads_end_with_close), whatever time limit the agent gave it.
# Every session's terminal is Haskap's ConfinedSubprocessTerminal (the SDK's SubprocessTerminal
# with its waits on the pty made with poll, not select: _PolledWaits), made here
# (create_session), never by the SDK's factory: select() refuses a descriptor numbered 1024 or
# higher, and a long-running process (Haskap's server) reaches such numbers.

from __future__ import annotations

import contextlib
import errno
import logging
import math
import os
import select
import selectors
import socket
import sys
import threading
import time
from pathlib import Path

from openhands.sdk.tool import register_tool
from openhands.tools.terminal import TerminalTool
from openhands.tools.terminal.constants import CMD_OUTPUT_PS1_END
from openhands.tools.terminal.definition import TerminalObservation
from openhands.tools.terminal.env import normalize_terminal_env
from openhands.tools.terminal.impl import TerminalExecutor
from openhands.tools.terminal.terminal.subprocess_terminal import SubprocessTerminal
from openhands.tools.terminal.terminal.terminal_session import TerminalSession

from harness.agents.confined_tools import CONFINED_SHELL
from harness.runtime import confine
from harness.runtime.confine_check import ConfinementRefused, require_confined

# How long the shell may take to appear under its supervisor.
SHELL_WAIT_SECONDS = 5.0


# Reads /proc/<pid>/status into a dict of field to value; empty when it cannot be read.
def _status(pid: int) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return out
    for line in text.splitlines():
        k, _, v = line.partition(":")
        out[k] = v.strip()
    return out


# Returns the child pids of pid's main thread from /proc; [] when they cannot be read.
def _children(pid: int) -> list[int]:
    try:
        return [int(c) for c in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
    except (OSError, ValueError):
        return []


# Explains why confine.py would not start the terminal's shell, in its own words.
# Returns: the last "confine:" line the terminal printed; when start-up cleared it, the
#   same check is run again with the terminal's environment and /bin/true, and its
#   "confine:" line (or a generic reason with the exit code or launch error) is returned.
# Side effects: may run confine.py once as a subprocess (30 s timeout).
def refusal_reason(term) -> str:
    shown = [line.strip() for line in "".join(getattr(term, "output_buffer", ()) or ()
                                              ).splitlines() if line.startswith("confine:")]
    if shown:
        return shown[-1]
    import subprocess
    import sys

    from harness.runtime.run_env import subprocess_env

    try:
        p = subprocess.run([sys.executable, *confine.PYTHON_FLAGS, str(confine.CONFINE_PY),
                            "--from-env", "--", "/bin/true"], capture_output=True, text=True,
                           timeout=30, check=False, stdin=subprocess.DEVNULL,
                           env=subprocess_env(dict(getattr(term, "_env", None) or {})))
    except (OSError, subprocess.SubprocessError) as exc:
        return f"its confinement was refused ({exc})"
    said = [line for line in p.stderr.splitlines() if line.startswith("confine:")]
    return said[-1] if said else f"its confinement was refused (exit {p.returncode})"


# Waits for one descriptor to be readable or writable, whatever its number. select() refuses a
# descriptor numbered FD_SETSIZE (1024) or higher ("filedescriptor out of range in select()"):
# poll() has no such limit. On macOS, whose poll() does not take a terminal device, a kqueue
# selector instead (one descriptor of its own, closed by close()).
class _FdWait:
    def __init__(self, fd: int, *, write: bool = False) -> None:
        self._poll = None
        self._sel = None
        if sys.platform != "darwin" and hasattr(select, "poll"):
            self._poll = select.poll()
            self._poll.register(fd, select.POLLOUT if write else select.POLLIN | select.POLLPRI)
        else:
            self._sel = selectors.DefaultSelector()
            self._sel.register(fd, selectors.EVENT_WRITE if write else selectors.EVENT_READ)

    # Returns: True when the descriptor is ready, has hung up or failed (the read or write that
    #   follows then says which); False when timeout seconds passed first.
    def ready(self, timeout: float) -> bool:
        if self._poll is not None:
            return bool(self._poll.poll(max(0, math.ceil(timeout * 1000))))
        return bool(self._sel.select(timeout))

    def close(self) -> None:
        if self._sel is not None:
            self._sel.close()


# The SDK's SubprocessTerminal waits (OpenHands SDK 1.63.1,
# openhands/tools/terminal/terminal/subprocess_terminal.py), made with _FdWait instead of
# select.select: the reader thread's wait (line 290 of _read_output_continuously_pty) and the
# wait for the pty to take more input (line 450, _wait_for_pty_writable). With select a
# descriptor numbered 1024 or higher ends the reader at once ("PTY reader thread error:
# filedescriptor out of range in select()", line 314), and the shell never answers. The rest is
# the SDK's own. _wait_for_output's select.select([], [], [], 0.02) takes no descriptor (it only
# sleeps) and is left as it is.
class _PolledWaits:
    # The SDK's reader loop (SDK 1.63.1, lines 281-316), waiting with _FdWait.
    def _read_output_continuously_pty(self) -> None:
        fd = self._pty_master_fd
        if fd is None:
            return
        wait = None
        try:
            wait = _FdWait(fd)
            while True:
                if not wait.ready(0.1):
                    if self.process and self.process.poll() is not None:
                        break
                    continue
                try:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break  # EOF
                    text = chunk.decode("utf-8", errors="replace")
                    with self.output_lock:
                        self._add_text_to_buffer(text)
                except OSError as error:
                    if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                        continue
                    # Linux reports the pty slave's closing as EIO, not as empty bytes; a
                    # descriptor the terminal's close closed reports EBADF.
                    break
                except Exception as exc:  # noqa: BLE001 - as the SDK: the reader ends
                    _log.debug("Error reading PTY output: %s", exc)
                    break
        except Exception as exc:  # noqa: BLE001 - as the SDK: said, and the reader ends
            _log.error("PTY reader thread error: %s", exc, exc_info=True)
        finally:
            if wait is not None:
                wait.close()
            self._reader_finished.set()

    # Returns: whether the pty takes more input within timeout seconds (SDK 1.63.1, line 443).
    def _wait_for_pty_writable(self, timeout: float) -> bool:
        if self._pty_master_fd is None:
            return False
        wait = _FdWait(self._pty_master_fd, write=True)
        try:
            return wait.ready(timeout)
        finally:
            wait.close()


# The confined shell's terminal: the SDK's SubprocessTerminal with _PolledWaits. Made only by
# create_session; check_session accepts no other kind of local session.
class ConfinedSubprocessTerminal(_PolledWaits, SubprocessTerminal):
    """The SDK's subprocess terminal, waiting on its pty with poll."""


# Makes a terminal session on the confined shell, as the SDK's factory makes a "subprocess" one
# (openhands.tools.terminal.terminal.factory.create_terminal_session, SDK 1.63.1) but with a
# ConfinedSubprocessTerminal. Every local confined session is made here, so a test can stand in
# for it.
# Returns: the session, not yet initialized.
def create_session(*, work_dir: str, username: str | None, no_change_timeout_seconds: int | None,
                   env, max_observation_wait_seconds: float | None = None,
                   shell_path: str = str(CONFINED_SHELL)) -> TerminalSession:
    term = ConfinedSubprocessTerminal(work_dir, username, shell_path, env=env)
    return TerminalSession(term, no_change_timeout_seconds, max_observation_wait_seconds)


# Sets the fields the SDK's TerminalExecutor.__init__ sets (OpenHands SDK 1.63.1,
# openhands/tools/terminal/impl.py lines 110-131) on an executor that makes its session itself,
# with no tmux pane pool. Errors: ValueError for a wait cap that is not finite and positive, as
# the SDK's.
def _sdk_executor_fields(ex: TerminalExecutor, working_dir: str, *, username: str | None,
                         no_change_timeout_seconds: int | None, env,
                         full_output_save_dir: str | None,
                         max_observation_wait_seconds: float | None = None,
                         max_panes: int = 0) -> None:
    if max_observation_wait_seconds is not None and (
            not math.isfinite(max_observation_wait_seconds) or max_observation_wait_seconds <= 0):
        raise ValueError("max_observation_wait_seconds must be finite and positive")
    ex._max_observation_wait_seconds = max_observation_wait_seconds
    ex.shell_path = str(CONFINED_SHELL)
    ex._working_dir = working_dir
    ex._username = username
    ex._no_change_timeout_seconds = no_change_timeout_seconds
    ex._terminal_type = "subprocess"
    ex._env = normalize_terminal_env(env)
    ex._max_panes = max_panes
    ex.full_output_save_dir = full_output_save_dir
    ex._pool = None
    ex._session = None
    ex._sessions = {}
    ex._sessions_lock = threading.Lock()
    ex._pool_recovery_lock = threading.Lock()
    ex._unfinished_pane = None


# Checks that a terminal session the SDK made is Haskap's confined shell.
# Returns: the reasons it is not; [] when it is a SubprocessTerminal running confined_shell,
#   whose process is confine.py with no_new_privs set, and whose first child shell (waited
#   for up to SHELL_WAIT_SECONDS) has no_new_privs and seccomp filter mode 2.
def check_session(session) -> list[str]:
    term = getattr(session, "terminal", None)
    if isinstance(term, RemoteSealedTerminal):
        # The shell runs on the supervisor side (the Broker), confined (bwrap + the sealed
        # namespace + confine.py app mode) and verified there: confine.py exits 126 unless
        # no_new_privs, seccomp and Landlock took hold, and the Broker answers ready only after
        # the shell is up past that, saying confined. Here the client confirms the connection is
        # live and the Broker confirmed confinement and gave the application's address.
        if getattr(term, "_sock", None) is None:
            return ["the sealed terminal is not connected to the run's broker"]
        if not getattr(term, "_confined", False):
            return ["the run's broker did not confirm the sealed terminal is confined"]
        if not getattr(term, "address", ""):
            return ["the sealed terminal was given no application address to reach"]
        return []
    native_stream = False
    if sys.platform == "darwin":
        from harness.agents.macos_terminal import NativeStreamTerminal
        native_stream = type(term) is NativeStreamTerminal
    if type(term) is not ConfinedSubprocessTerminal and not native_stream:
        return [(f"the terminal library started a {type(term).__name__} session, not the "
                "subprocess one that runs Haskap's confined shell")]
    if str(getattr(term, "shell_path", "")) != str(CONFINED_SHELL):
        return [f"its shell is {getattr(term, 'shell_path', None)!r}, not Haskap's confined shell"]
    proc = getattr(term, "process", None)
    if proc is None or proc.poll() is not None:
        return ["the confined shell did not start: " + refusal_reason(term)]
    if sys.platform == 'darwin':
        return _check_native_session(term, proc)
    try:
        cmdline = Path(f"/proc/{proc.pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        cmdline = []
    if str(confine.CONFINE_PY).encode() not in cmdline:
        return ["the process the terminal started is not Haskap's confine.py"]
    if _status(proc.pid).get("NoNewPrivs") != "1":
        return ["the terminal's process is not confined (no_new_privs is not set)"]
    deadline = time.monotonic() + SHELL_WAIT_SECONDS
    kids = _children(proc.pid)
    while not kids and time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.05)
        kids = _children(proc.pid)
    if not kids:
        return ["no shell runs under the terminal's connection supervisor"]
    shell = _status(kids[0])
    if shell.get("NoNewPrivs") != "1" or shell.get("Seccomp") != "2":
        return [("the terminal's shell is not confined (no_new_privs "
                f"{shell.get('NoNewPrivs', '?')}, seccomp mode {shell.get('Seccomp', '?')})")]
    return []


def _check_native_session(term, proc):
    """Observe the actual child's Seatbelt access decisions through the OS."""
    from harness.runtime import macos_exec, macos_process, macos_seatbelt
    if os.environ.get(macos_exec.AUTH_ENV):
        return macos_exec.session_problems(proc.pid)
    args, _ = macos_process.args_environment(proc.pid)
    if str(confine.CONFINE_PY).encode() not in args:
        return ["the native terminal supervisor is not Haskap's confine.py"]
    deadline = time.monotonic() + SHELL_WAIT_SECONDS
    while time.monotonic() < deadline:
        rows = macos_process.table()
        children = [pid for pid, row in rows.items() if row['ppid'] == proc.pid and row['state'] != 'Z']
        for child in children:
            # The wrapper starts one sandbox-exec child, which execs bash.
            # Query actual kernel decisions: no marker/ABI fabrication.
            checks = [('file-write-data', '/private/tmp/haskap-terminal-denial-probe'),
                      ('file-read-data', str(Path.home()/'.ssh'/'id_rsa')),
                      ('syscall-unix', None)]
            if (macos_seatbelt.sandbox_denies(child, *checks[0]) and
                    macos_seatbelt.sandbox_denies(child, *checks[1]) and
                    macos_seatbelt.sandbox_denies(child, 'signal')):
                return []
        if proc.poll() is not None:
            return ['the native confined shell exited: ' + refusal_reason(term)]
        time.sleep(.05)
    return ['the native terminal child did not establish its Seatbelt filesystem/process boundary']


# Raised by a closed terminal's screen read (_reads_end_with_close).
class TerminalClosed(RuntimeError):
    pass


# Makes term's screen reads fail once term is closed. The SDK's command loop
# (TerminalSession.execute) polls read_screen until the prompt returns or the command's own
# time limit passes, and never checks that its terminal was closed: a command a stop ended
# would hold its worker thread, and the run's process at exit, until that limit.
# Side effects: replaces read_screen on this one terminal object (once).
def _reads_end_with_close(term) -> None:
    if getattr(term, "_haskap_reads_end", False):
        return
    read = term.read_screen

    # The terminal's own read, refused once it is closed.
    # Errors: TerminalClosed after close.
    def read_screen() -> str:
        if term.closed:
            raise TerminalClosed("the terminal was closed while its command ran")
        return read()

    term.read_screen = read_screen
    term._haskap_reads_end = True


# Ends everything a session's terminal runs: its connection supervisor, the shell and every
# process under them, a command's setsid or nohup process the supervisor adopted included
# (switchgate.kill_tree: the tree is stopped before it is scanned, so nothing it starts in
# between is missed). The SDK's close sends SIGKILL to the supervisor's process group, so the
# supervisor's own sweep of what the shell left (confine_net.supervise) never runs, and a
# process in a session of its own would live on.
# Returns: the pids found ([] when the session has no running process).
# For a sealed terminal the shell and its whole tree are on the supervisor side: ending the
# connection makes the Broker kill that tree (switchgate.kill_tree, in its _sealed_terminal
# finally). So this shuts the connection down and returns []: the client holds no inner pid.
def end_session_tree(session) -> list[int]:
    term = getattr(session, "terminal", None)
    if isinstance(term, RemoteSealedTerminal):
        sock = getattr(term, "_sock", None)
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        return []
    proc = getattr(term, "process", None)
    if proc is None or proc.poll() is not None:
        return []
    from harness.runtime import switchgate

    return switchgate.kill_tree(proc)


_log = logging.getLogger(__name__)


# Checks one terminal command before it reaches a shell, in the call scope it is made in
# (terminal_net.command_scope): Haskap's risky-command check (download_scope.check_command, the
# call's configuration and agent, its run when it has one) and approve everything's
# package-installation pause (terminal_net.require_command_approval). Fails closed: with no
# scope, a scope whose call has ended, or a scope that cannot ask for an approval it needs, the
# command is refused, never run unchecked.
# Returns: (the scope, None) when the command may run; ({} or the scope, the refusal as an error
#   observation) otherwise.
# Errors: interruptions.PersonPaused through require_command_approval (the run pauses).
def checked_command(command: str):
    from harness.runtime import download_scope, terminal_net

    try:
        scope = terminal_net.command_scope()
    except terminal_net.ScopeMissing as exc:
        _log.error("terminal command refused: %s", exc)
        return {}, TerminalObservation.from_text(text=str(exc), command=command, is_error=True)
    run_dir = Path(scope["run_dir"]) if scope.get("run_dir") else None
    checked = download_scope.check_command(
        command, scope.get("config"), str(scope.get("agent") or "agent"), run_dir,
        assignment=str(scope.get("assignment") or ""))
    if not checked.allowed:
        return scope, TerminalObservation.from_text(text=checked.reason, command=command,
                                                    is_error=True)
    try:
        terminal_net.require_command_approval(command)
    except terminal_net.ScopeMissing as exc:
        return scope, TerminalObservation.from_text(text=str(exc), command=command,
                                                    is_error=True)
    return scope, None


# Returns: the ConfinementRefused for a session whose shell never gave its first prompt. The
#   SDK's SubprocessTerminal.initialize waits for that prompt and raises RuntimeError (closing
#   the terminal) when the shell ends first, as the confined shell does when its confinement is
#   refused; the reason is the shell's own "confine:" line, or confine.py's when run again.
def _not_started(session) -> ConfinementRefused:
    term = getattr(session, "terminal", None)
    return ConfinementRefused("terminal", ["the confined shell did not start: "
                                           + refusal_reason(term)])


# The SDK terminal executor restricted to the confined subprocess shell. State: _checked is
# the session last verified by _assert_confined; a session other than that one is checked
# again before it receives a command.
class ConfinedTerminalExecutor(TerminalExecutor):
    """The SDK's terminal executor, whose sessions are only ever the
    confined subprocess shell, each checked once started."""

    # Validates the settings and starts the executor's first session on the confined shell
    # (create_session), as the SDK executor would with terminal_type "subprocess".
    # Errors: ConfinementRefused for any terminal type but subprocess, any shell but
    #   confined_shell, no network mode in env, a different confine.py, or a machine where
    #   confinement is unavailable (require_confined); also when the first session fails the
    #   check, after closing it. TypeError for an argument the SDK executor does not take.
    # Side effects: starts the shell process.
    def __init__(self, working_dir: str, *, terminal_type: str | None = "subprocess",
                 shell_path: str | None = None, env: dict | None = None, **kw) -> None:
        env = dict(env or {})
        if sys.platform == 'darwin':
            import json

            from harness.runtime import macos_seatbelt
            env['HASKAP_CONFINE_PROTECTED'] = json.dumps(macos_seatbelt.protected_paths(
                p for p in env.get(confine.ENV_WRITE, '').split(os.pathsep) if p))
        problems = []
        if terminal_type != "subprocess":
            problems.append(f"the terminal type {terminal_type!r} is not the subprocess one; "
                            "no other runs Haskap's confined shell")
        if str(shell_path or "") != str(CONFINED_SHELL):
            problems.append(f"its shell {shell_path!r} is not Haskap's confined shell")
        if not env.get(confine.ENV_NET):
            problems.append("it was given no network mode, so its connections would go unchecked")
        if env.get("HASKAP_CONFINE_PY") != str(confine.CONFINE_PY):
            problems.append("it would not be started through Haskap's confine.py")
        if problems:
            raise ConfinementRefused("terminal", problems)
        require_confined("terminal")
        self._checked = None
        # The SDK executor's fields, without its __init__: that would make the session with
        # the SDK's own SubprocessTerminal (select-based waits), here it is create_session's.
        _sdk_executor_fields(self, working_dir, username=kw.pop("username", None),
                             no_change_timeout_seconds=kw.pop("no_change_timeout_seconds", None),
                             env=env, full_output_save_dir=kw.pop("full_output_save_dir", None),
                             max_observation_wait_seconds=kw.pop("max_observation_wait_seconds",
                                                                 None))
        kw.pop("max_panes", None)   # no pane pool: there is no tmux here
        if kw:
            raise TypeError(f"unexpected arguments: {', '.join(sorted(kw))}")
        self._session = create_session(
            work_dir=working_dir, username=self._username,
            no_change_timeout_seconds=self._no_change_timeout_seconds, env=self._env,
            max_observation_wait_seconds=self._max_observation_wait_seconds)
        try:
            self._session.initialize()
        except RuntimeError:
            raise _not_started(self._session) from None
        try:
            self._assert_confined()
        except ConfinementRefused:
            self.close()
            raise

    # Checks the current session and records it as checked.
    # Errors: ConfinementRefused when the SDK pooled tmux panes or check_session finds a problem.
    def _assert_confined(self) -> None:
        if self._pool is not None:
            raise ConfinementRefused("terminal", [("the terminal library pooled tmux panes, which "
                                                  "run /bin/bash unconfined")])
        problems = check_session(self._session)
        if problems:
            raise ConfinementRefused("terminal", problems)
        _reads_end_with_close(self._session.terminal)
        self._checked = self._session

    # Replaces the SDK's reset: ends the old session (_end_session) and starts a new confined
    # subprocess session with the same settings, then checks it.
    # Returns: the SDK's reset observation.
    # Errors: ConfinementRefused when the new session fails the check (it is closed first).
    def _reset_single_session(self) -> TerminalObservation:
        # The SDK's reset starts the new session with no type: tmux where it
        # is installed. Here it is the confined subprocess shell again.
        old = self._session
        self._checked = None
        if old is not None:
            self._end_session()
        self._session = create_session(
            work_dir=old.work_dir if old is not None else self._working_dir,
            username=old.username if old is not None else self._username,
            no_change_timeout_seconds=(old.no_change_timeout_seconds if old is not None
                                       else self._no_change_timeout_seconds),
            env=self._env,
            max_observation_wait_seconds=getattr(self, "_max_observation_wait_seconds", None))
        try:
            self._session.initialize()
        except RuntimeError:
            raise _not_started(self._session) from None
        try:
            self._assert_confined()
        except ConfinementRefused:
            self._session.close()
            raise
        return TerminalObservation.from_text(text=self._RESET_TEXT, command="[RESET]",
                                             exit_code=0)

    # Ends the session's whole tree and closes the session. The SDK calls this when the
    # conversation's task is cancelled (a stop, a role's time limit) so the call it waits on
    # ends; its own interrupt sends SIGINT to the supervisor's process group, which reaches
    # neither the command (in its job's own group) nor anything the command started. The next
    # command, if any, gets a new session (``__call__``).
    def interrupt(self) -> None:
        self._end_session()

    # Ends the session's whole tree first, then closes as the SDK does.
    def close(self) -> None:
        self._end_session()
        super().close()

    # Ends the current session's tree (end_session_tree) and closes the session; errors in
    # either are ignored (a session that never started, a process gone already).
    def _end_session(self) -> None:
        session = self._session
        if session is None:
            return
        with contextlib.suppress(Exception):
            end_session_tree(session)
        with contextlib.suppress(Exception):
            session.close()

    # Runs one terminal action after making sure its session is the checked confined shell.
    # Returns: the SDK's observation, passed through the output shaper when one is set.
    # Errors: ConfinementRefused through _assert_confined or a reset.
    def __call__(self, action, conversation=None):
        # A session not checked here (one an SDK change started some other
        # way) is checked before the command reaches it. A closed session or
        # a reset is remade by ``_reset_single_session``, which checks it.
        remade = getattr(action, "reset", False) or (self._session is not None
                                                     and self._session._closed)
        if not remade and (self._pool is not None or self._session is not self._checked):
            self._assert_confined()
        from harness.runtime import command_files, terminal_net

        command = str(getattr(action, "command", "") or "")
        scope, refused = checked_command(command)
        if refused is not None:
            return refused
        roots = [Path(p) for p in str(self._env.get(confine.ENV_WRITE) or "").split(os.pathsep) if p]
        before = command_files.snapshot(roots) if scope.get("run_dir") else {}
        try:
            obs = super().__call__(action, conversation)
        finally:
            from harness.record import downloads

            downloads.record_command_files(Path(scope["run_dir"]), before, roots,
                                           slot=str(scope.get("agent") or "agent"),
                                           observed_hosts=terminal_net.observed_hosts()) \
                if scope.get("run_dir") else []
        terminal_net.raise_if_paused()
        shaper = getattr(self, "shaper", None)
        if shaper is not None and isinstance(obs, TerminalObservation):
            # Only a Documentation call on an API route has a shaper: its
            # output without the noise it repeats, capped
            # (harness.specialists.doc_tools).
            obs = shaper.terminal_observation(obs, str(getattr(action, "command", "") or ""))
        return obs


# A terminal whose interactive shell runs on the supervisor side, inside the run's sealed target
# (the started application's network namespace), reached through the run's browser broker (the
# Attacker's live terminal). A process in the run's own sandbox cannot join a namespace, so the
# Broker starts the shell (bwrap filesystem isolation + the sealed namespace + confine.py app
# mode to the started application only) and relays its pseudo-terminal over a Unix socket. This
# drives that socket as if it were a local pty master, reusing the SDK's reader, prompt and
# exit-code parsing, send_keys and read_screen, with no local shell process of its own.
class RemoteSealedTerminal(_PolledWaits, SubprocessTerminal):
    """A SubprocessTerminal whose pseudo-terminal is a confined, sandboxed
    shell the run's broker runs on the supervisor side, joined to the run's
    sealed target, and relays over a Unix socket."""

    # Inputs: socket_path is the run's broker socket; sealed_id the kept sealed target to join;
    #   scratch the shell's writable home (a run directory); work_dir the agent's working copy.
    def __init__(self, work_dir: str, *, socket_path: str, sealed_id: str, scratch: str,
                 username: str | None = None, env=None) -> None:
        super().__init__(work_dir, username, shell_path=None, env=env)
        self._socket_path = str(socket_path)
        self._sealed_id = str(sealed_id)
        self._scratch = str(scratch)
        self._sock: socket.socket | None = None
        self._confined = False
        # The started application's address (host:port), the only address the shell may reach.
        self.address = ""

    # Connects to the broker, asks it for the confined, sandboxed shell joined to the sealed
    # target, and drives the relayed pseudo-terminal over the socket.
    # Errors: ConfinementRefused when the broker refuses or the shell did not start confined.
    def initialize(self) -> None:
        import fcntl

        from harness.specialists import browser

        if self._initialized:
            return
        try:
            sock, address = browser.connect_sealed_terminal(
                self._socket_path, self._sealed_id, self.work_dir, self._scratch, ps1=self.PS1)
        except (browser.BrowserError, OSError) as exc:
            raise ConfinementRefused("terminal", [f"the sealed terminal did not start: {exc}"]) from None
        self._sock = sock
        self.address = address
        self._confined = True
        self.shell_path = str(CONFINED_SHELL)
        # Drive the socket as the pty master (reuse the SDK reader/buffer). Non-blocking, as the
        # SDK sets its own pty master, so os.read does not block the reader.
        self._pty_master_fd = sock.fileno()
        self.process = None
        flags = fcntl.fcntl(self._pty_master_fd, fcntl.F_GETFL)
        fcntl.fcntl(self._pty_master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        self.reader_thread = threading.Thread(target=self._read_output_continuously_pty,
                                              daemon=True)
        self.reader_thread.start()
        self._initialized: bool = True
        # Configure bash exactly as SubprocessTerminal.initialize does, over the relay, so the
        # supervisor-side shell emits the PS1 markers the session parses.
        init_cmd = (f'set +H; export PROMPT_COMMAND=\'export PS1="{self.PS1}"\'; export PS2=""'
                    ).encode("utf-8", "ignore")
        self._write_pty(init_cmd + b"\n")
        time.sleep(1.0)
        self.clear_screen()

    # Sends Ctrl-C over the relay (the supervisor-side shell's line discipline turns it into
    # SIGINT for the running command); there is no local process group to signal.
    def interrupt(self) -> bool:
        if not self._initialized or self._pty_master_fd is None:
            return False
        try:
            os.write(self._pty_master_fd, b"\x03")
            self._current_command_running = False
            return True
        except OSError:
            return False

    # A command is running when the screen does not end at a prompt (no local process to poll).
    def is_running(self) -> bool:
        if not self._initialized:
            return False
        try:
            return not self.read_screen().rstrip().endswith(CMD_OUTPUT_PS1_END.rstrip())
        except Exception:  # noqa: BLE001 - treat an unreadable screen as the last known state
            return self._current_command_running

    # Ends the terminal: asks the shell to exit, then shuts and closes the socket, which makes the
    # broker end the whole supervisor-side tree (switchgate.kill_tree). The reader thread ends on
    # the socket's end.
    def close(self) -> None:
        if self._closed:
            return
        sock = self._sock
        with contextlib.suppress(Exception):
            if self._pty_master_fd is not None:
                os.write(self._pty_master_fd, b"exit\n")
        with contextlib.suppress(Exception):
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        if self.reader_thread and self.reader_thread.is_alive():
            self.reader_thread.join(timeout=1)
        with contextlib.suppress(Exception):
            if sock is not None:
                sock.close()
        self._sock = None
        self._pty_master_fd = None
        self.process = None
        self._closed: bool = True


# The SDK terminal executor for a sealed terminal: it drives a RemoteSealedTerminal, so the
# Attacker's commands run in the supervisor-side shell joined to the sealed target. It does not
# build a local shell (TerminalExecutor.__init__ would); it builds the remote session itself.
class RemoteSealedTerminalExecutor(TerminalExecutor):
    """The SDK's terminal executor whose session is a RemoteSealedTerminal
    (a confined, sandboxed shell the run's broker runs, joined to the run's
    sealed target)."""

    # Inputs: socket_path, sealed_id and scratch locate and drive the broker's sealed terminal;
    #   the rest are the SDK executor's.
    # Errors: ConfinementRefused when the sealed terminal does not start confined (the session is
    #   closed first).
    def __init__(self, working_dir: str, *, socket_path: str, sealed_id: str, scratch: str,
                 username: str | None = None, no_change_timeout_seconds: int | None = None,
                 env=None, full_output_save_dir: str | None = None) -> None:
        require_confined("terminal")
        _sdk_executor_fields(self, working_dir, username=username,
                             no_change_timeout_seconds=no_change_timeout_seconds, env=env,
                             full_output_save_dir=full_output_save_dir)
        self._socket_path, self._sealed_id, self._scratch = socket_path, sealed_id, scratch
        self._checked = None
        self._session = self._new_session()
        self._session.initialize()
        try:
            self._assert_ready()
        except ConfinementRefused:
            self.close()
            raise

    # Builds a fresh remote sealed terminal session.
    def _new_session(self) -> TerminalSession:
        term = RemoteSealedTerminal(self._working_dir, socket_path=self._socket_path,
                                    sealed_id=self._sealed_id, scratch=self._scratch,
                                    username=self._username, env=self._env)
        return TerminalSession(term, self._no_change_timeout_seconds)

    # Checks the connected session is the confined, joined sealed terminal and records it.
    def _assert_ready(self) -> None:
        problems = check_session(self._session)
        if problems:
            raise ConfinementRefused("terminal", problems)
        _reads_end_with_close(self._session.terminal)
        self._checked = self._session

    # Replaces the SDK's reset: ends the old session (its broker connection, which ends the
    # supervisor-side shell) and opens a fresh sealed terminal, then checks it.
    def _reset_single_session(self) -> TerminalObservation:
        self._checked = None
        self._end_session()
        self._session = self._new_session()
        self._session.initialize()
        try:
            self._assert_ready()
        except ConfinementRefused:
            self._session.close()
            raise
        return TerminalObservation.from_text(text=self._RESET_TEXT, command="[RESET]", exit_code=0)

    # Ends the session's supervisor-side tree and closes the session (as the SDK's cancel path).
    def interrupt(self) -> None:
        self._end_session()

    # Ends the session's supervisor-side tree, then closes.
    def close(self) -> None:
        self._end_session()

    # Ends the current session (end_session_tree shuts the broker connection, which makes the
    # broker kill the supervisor-side shell tree) and closes it; errors in either are ignored.
    def _end_session(self) -> None:
        session = self._session
        if session is None:
            return
        with contextlib.suppress(Exception):
            end_session_tree(session)
        with contextlib.suppress(Exception):
            session.close()

    # Runs one terminal action after making sure its session is the checked sealed terminal and
    # its command passes the same check as every other terminal's (checked_command).
    def __call__(self, action, conversation=None):
        remade = getattr(action, "reset", False) or (self._session is not None
                                                     and self._session._closed)
        if not remade and self._session is not self._checked:
            self._assert_ready()
        _scope, refused = checked_command(str(getattr(action, "command", "") or ""))
        if refused is not None:
            return refused
        return super().__call__(action, conversation)


# The SDK's terminal tool, registered under TerminalTool.name with ConfinedTerminalExecutor.
class ConfinedTerminalTool(TerminalTool):
    """Registered as the terminal (``TerminalTool.name``): the SDK's tool,
    with ``ConfinedTerminalExecutor``."""

    # Builds the terminal tool with a ConfinedTerminalExecutor and the output shaper from
    # harness.specialists.doc_tools.for_executor (None except for a Documentation call's
    # workspace on an API route). With sealed (a dict with the run's broker socket, the sealed
    # target id and the shell's scratch), the terminal is a RemoteSealedTerminalExecutor instead:
    # the Attacker's commands run in the supervisor-side shell joined to the sealed target. Only
    # the app-scoped Attacker call passes sealed (harness.agents.roles); every other terminal is
    # the local confined shell, unchanged.
    # Errors: ConfinementRefused when an executor is supplied (it would bypass the checks);
    #   ValueError when the working directory does not exist; ConfinementRefused through the
    #   executor.
    # Side effects: starts the confined shell (local, or the broker's sealed one).
    @classmethod
    def create(cls, conv_state, username: str | None = None,  # type: ignore[override]
               no_change_timeout_seconds: int | None = None,
               terminal_type: str | None = None, shell_path: str | None = None,
               executor=None, *, env=None, sealed=None):
        if executor is not None:
            raise ConfinementRefused("terminal", ["it was given an executor of its own"])
        working_dir = conv_state.workspace.working_dir
        if not Path(working_dir).is_dir():
            raise ValueError(f"working_dir '{working_dir}' is not a valid directory")
        save_dir = conv_state.env_observation_persistence_dir
        if isinstance(sealed, dict) and sealed.get("socket") and sealed.get("id"):
            ex = RemoteSealedTerminalExecutor(
                working_dir, socket_path=str(sealed["socket"]), sealed_id=str(sealed["id"]),
                scratch=str(sealed.get("scratch") or working_dir), username=username,
                no_change_timeout_seconds=no_change_timeout_seconds, env=env,
                full_output_save_dir=save_dir)
        else:
            executor_type = ConfinedTerminalExecutor
            if sys.platform == "darwin" and os.environ.get("HASKAP_MACOS_EXEC_AUTH"):
                from harness.agents.macos_terminal import NativeConfinedTerminalExecutor
                executor_type = NativeConfinedTerminalExecutor
            ex = executor_type(
                working_dir, username=username,
                no_change_timeout_seconds=no_change_timeout_seconds,
                terminal_type=terminal_type, shell_path=shell_path, env=env,
                full_output_save_dir=save_dir)
        from harness.specialists import doc_tools

        ex.shaper = doc_tools.for_executor(working_dir)
        return TerminalTool.create(conv_state, executor=ex)


# In place of the SDK's own registration of the name, which it warns of.
_registry_log = logging.getLogger("openhands.sdk.tool.registry")
_level = _registry_log.level
_registry_log.setLevel(logging.ERROR)
try:
    register_tool(TerminalTool.name, ConfinedTerminalTool)
finally:
    _registry_log.setLevel(_level)
