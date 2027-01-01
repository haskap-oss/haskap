# harness/entries/risk_service.py
# Purpose: The supervisor's side of a jailed entry's risky-command check: an owner-only
#   Unix socket that answers "may this command run?" with Haskap's RiskChecker (the same
#   deterministic classifier, model check and durable record every agent's commands go
#   through). Fails closed: a request it cannot read, or any checker failure, is a "no".
#   A host the same run already read through Haskap's own fetch is known to the checker's
#   first-seen-host trigger, and to nothing else (_know_fetched). What the run's browser
#   downloaded (harness.runtime.browser_relay) counts as downloaded this run, so running one
#   of those files is checked as running any download is (_downloaded). A command an agent's hook
#   had checked and its own shell asks about again as it starts it (``again``:
#   adapters/claude_code_adapter/shim/claude_shell.py) is answered from the first answer, once,
#   within AGAIN_S. Where the programs the shell itself starts are checked as they start too
#   (``starts``: injail/gemini_shell.py in a tree marked for the exec check), the start of that
#   very line is part of the same command: Haskap's own shells around it are read as the line
#   they were given (own_line), and its one start in bash passes within STARTS_S.
# Used by: harness.entries.run (one service per entry run, bound into the jail for
#   adapters/_shared/injail/risk_client.py).

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import socket
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from harness.runtime import risk_checker, sock_compat

MAX_REQUEST = 64 * 1024
# How long an allowed command may be asked about again without a second check, and how many such
# are remembered.
AGAIN_S = 120.0
AGAIN_KEPT = 256
# How long a line Haskap's shell was just allowed to start may start.
STARTS_S = 10.0
# Haskap's own shells: the scripts of adapters/_shared/injail that run a line given with -c, each
# with how many arguments of its own come first; and the program of an agent that runs the first
# (host_agents.copilot_own_shell).
_SHELLS = {"gemini_shell.py": 2, "tool_shell.py": 0}
OWN_SHELL = "haskap-shell"
# Where they are, in every jail too (one on another machine has this computer's paths), and the
# system's python as its start is given (no path: any other program of that name is one with it).
_INJAIL = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail"
_PYTHON = re.compile(r"python3(\.\d+)?")


# Returns: The command line Haskap's own shell in ``command`` (one start, as the exec check gives
#   it) runs, that is what to check of it; ``command`` itself for anything else: a program named
#   with a path, a script of that name elsewhere, and a file downloaded this run (``downloaded``)
#   that took the name are what they are, never the line they were given.
def own_line(command: str, downloaded=()) -> str:
    if OWN_SHELL not in command and f"{_INJAIL}/" not in command:
        return command
    from adapters._shared.injail import checked_shell

    try:
        words = shlex.split(command)
    except ValueError:
        return command
    if shlex.join(words) != command:
        return command  # a line of a shell with more in it than one start
    if downloaded and risk_checker.classify(
            risk_checker.ActionMetadata(kind="command", command=command),
            downloaded_files=downloaded).risky:
        return command
    name = words[0] if words else ""
    if name == OWN_SHELL:
        given = words[1:]
    elif _PYTHON.fullmatch(name) and words[1:2] == ["-I"] and len(words) > 3:
        folder, _, script = words[2].rpartition("/")
        if script not in _SHELLS or folder != str(_INJAIL):
            return command
        given = words[3 + _SHELLS[script]:]
    else:
        return command
    at = checked_shell.line_at(given)
    return command if at is None else checked_shell.asked_line(given, at)


# A socket answering command checks with ``checker`` on a loop of its own, one request per
# connection. ``agent`` is the entry's id, recorded with each decision.
class RiskService:

    def __init__(self, path: Path, checker: risk_checker.RiskChecker, *, agent: str,
                 goal: str = "", notes=None) -> None:
        self.path = Path(path)
        # A running step's steering mailbox, the inside point that gives its notes and how
        # ((Mailbox, point id, "session" | "hook"), harness.entries.steering), on a connection
        # whose requests do not pass Haskap's proxy: "session", asked for by the program that
        # feeds its session (op "notes", adapters/_shared/injail/session_notes.py), each a user
        # turn of its own; "hook", carried by an allowed command's answer to its PreToolUse
        # hook (adapters/_shared/injail/pretooluse_hook.py).
        self.notes = notes
        self.checker = checker
        self.agent = agent
        self.goal = goal
        # The known hosts the checker was made with (_know_fetched adds the run's fetches).
        self._made_with = tuple(getattr(checker, "known_hosts", ()) or ())
        # The commands allowed a moment ago and when, each for one more asking (decide).
        self._allowed: list[tuple[str, float]] = []
        # The lines Haskap's shell is starting and when, each for one start (``starts``).
        self._starting: list[tuple[str, float]] = []
        self._allowed_lock = threading.Lock()
        self._srv: socket.socket | None = None
        # (Loaded by a run's service alone: the window, which asks this module what it can say, has no use for it.)
        import asyncio

        self._ask = asyncio.run_coroutine_threadsafe
        self._loop = asyncio.new_event_loop()
        self._loop_thread: threading.Thread | None = None
        self._closed = threading.Event()

    def start(self) -> RiskService:
        srv = sock_compat.listen_private(str(self.path), 16)
        self._srv = srv
        self._loop_thread = threading.Thread(target=self._loop.run_forever, daemon=True,
                                             name="risk-service-loop")
        self._loop_thread.start()
        threading.Thread(target=self._accept, daemon=True, name="risk-service").start()
        return self

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(conn,), daemon=True).start()

    # Returns: The answer for one raw request line (fails closed).
    def decide(self, raw: bytes) -> dict:
        try:
            req = json.loads(raw.split(b"\n", 1)[0] or b"{}")
            if isinstance(req, dict) and req.get("op") == "notes":
                return {"notes": self._session_notes()}
            command = req.get("command") if isinstance(req, dict) else None
            if not isinstance(command, str) or not command.strip():
                return {"allowed": False, "reason": "No command was given to check."}
            downloaded = self._downloaded()
            line = own_line(command, downloaded)
            wrapped, command = line != command, line
            if self._was_checked(command, req, wrapped):
                return {"allowed": True, "reason": "Checked a moment ago."}
            action = risk_checker.ActionMetadata(kind="command", command=command[
                :risk_checker.MAX_COMMAND_CHARS])
            self._know_fetched()
            fut = self._ask(
                self.checker.check(action, goal=self.goal, agent=self.agent,
                                   downloaded_files=downloaded), self._loop)
            decision = fut.result(timeout=risk_checker.MAX_MODEL_TIMEOUT_SECONDS + 30)
        except Exception as exc:  # noqa: BLE001 - fail closed on anything
            return {"allowed": False,
                    "reason": f"The safety check failed ({type(exc).__name__}); not run."}
        answer = {"allowed": bool(decision.allowed), "reason": decision.reason}
        if decision.allowed and req.get("starts") is True:
            self._starts(command)
        elif decision.allowed and req.get("again") is not True:
            with self._allowed_lock:
                self._allowed = [*self._allowed, (command, time.monotonic())][-AGAIN_KEPT:]
        if decision.allowed and self.notes is not None and req.get("notes") is True \
                and self.notes[2] == "hook":
            # Only with an allowed command (a refused one's answer is about the command), and only
            # to a hook that says it gives the model a note (risk_client.ask_with_note).
            with contextlib.suppress(Exception):
                from harness.entries import steering

                box, point, _kind = self.notes
                taken = box.take()
                if taken:
                    answer["note"] = "\n\n".join(steering.marked(n) for n in taken)
                    box.delivered(taken, via="hook", point=point)
        return answer

    # Returns: Whether the request ``req`` about ``command`` is part of one just allowed: the
    #   shell asking again as it starts it, one of Haskap's shells around it starting (``wrapped``:
    #   it asks itself before it runs the line, so nothing is used up), or its start in bash.
    def _was_checked(self, command: str, req: dict, wrapped: bool) -> bool:
        if req.get("again") is True:
            if not self._was_allowed(command):
                return False
            if req.get("starts") is True:
                self._starts(command)
            return True
        now = time.monotonic()
        with self._allowed_lock:
            self._starting = [a for a in self._starting if a[1] >= now - STARTS_S]
            if wrapped and any(c == command and at >= now - AGAIN_S
                               for c, at in (*self._allowed, *self._starting)):
                return True
            for i, (c, _at) in enumerate(self._starting):
                if c == command and not wrapped:
                    del self._starting[i]
                    return True
        return False

    # Lets ``command`` start once in bash within STARTS_S (its shell was just allowed to run it).
    def _starts(self, command: str) -> None:
        with self._allowed_lock:
            self._starting = [*self._starting, (command, time.monotonic())][-AGAIN_KEPT:]

    # Returns: Whether ``command`` was allowed within AGAIN_S and not asked about again since.
    def _was_allowed(self, command: str) -> bool:
        with self._allowed_lock:
            since = time.monotonic() - AGAIN_S
            self._allowed = [a for a in self._allowed if a[1] >= since]
            for i, (c, _at) in enumerate(self._allowed):
                if c == command:
                    del self._allowed[i]
                    return True
        return False

    # Returns: The notes waiting for the step, taken and recorded as given (via its session,
    #   by its inside point), for an entry whose host program gives each as a user turn of
    #   its own session (adapters/_shared/injail/session_notes.py); [] for any other.
    def _session_notes(self) -> list[str]:
        if self.notes is None or self.notes[2] != "session":
            return []
        from harness.entries import steering

        box, point, _kind = self.notes
        taken = box.take()
        if taken:
            box.delivered(taken, via="session", point=point)
        return [steering.marked(n) for n in taken]

    # Gives the checker, as known hosts, the hosts this run already fetched through Haskap's
    # own fetch (search_service.fetched_hosts: this run's record, public addresses, fetched
    # before now) beside those it was made with. The checker reads known hosts only for its
    # first-seen-host trigger (risk_checker.classify); every other rule, and a download fed
    # to a shell, is as before.
    def _know_fetched(self) -> None:
        run_dir = getattr(self.checker, "run_dir", None)
        if run_dir is None or not hasattr(self.checker, "known_hosts"):
            return
        from harness.entries import search_service

        fetched = search_service.fetched_hosts(run_dir)
        if fetched:
            self.checker.known_hosts = tuple(dict.fromkeys(
                [*self._made_with, *sorted(fetched)]))

    # Returns: The files this run's browser downloaded ([{"path", ...}], from its record in
    #   the run's folder; [] without one).
    def _downloaded(self) -> list[dict]:
        run_dir = getattr(self.checker, "run_dir", None)
        if run_dir is None:
            return []
        from harness.runtime import browser_relay

        return browser_relay.downloads_of(Path(run_dir))

    def _answer(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(30)
                data = b""
                while b"\n" not in data and len(data) < MAX_REQUEST:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                conn.sendall(json.dumps(self.decide(data)).encode() + b"\n")
            except OSError:
                return

    def close(self) -> None:
        self._closed.set()
        if self._srv is not None:
            # Shut down first: a closed listener does not wake a thread blocked in accept().
            from harness.runtime import served

            served.close(self._srv)
        # The loop stopped, then closed: a loop left open keeps its selector and its wake-up
        # socket pair (three descriptors) until it is collected.
        if not self._loop.is_closed():
            if self._loop_thread is not None:
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._loop_thread.join(timeout=5)
            if not self._loop.is_running():
                self._loop.close()
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


# A risk service for one entry run, in a new owner-only directory.
# Yields: The socket's path, to bind into the jail.
@contextlib.contextmanager
def serve(checker: risk_checker.RiskChecker, *, agent: str, goal: str = "",
          parent: Path | None = None, notes=None) -> Iterator[Path]:
    from harness.runtime import socket_path

    socket_path.check_mac_in(parent, "hr-", "risk.sock")
    with tempfile.TemporaryDirectory(prefix="hr-", dir=parent) as d:
        os.chmod(d, 0o700)
        svc = RiskService(Path(d) / "risk.sock", checker, agent=agent, goal=goal,
                          notes=notes).start()
        try:
            yield svc.path
        finally:
            svc.close()
