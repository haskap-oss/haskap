# harness/entries/agent_jails.py
# Purpose: A jail of its own for each agent an orchestrator starts on a run with two
#   connections (Ralph Orchestrator's reviewers on the Claude plan and the ChatGPT plan; Gas
#   Town's Codex polecats beside its Claude Code ones), so that neither agent can read the
#   other's grant or reach the other's way out. The orchestrator's jail holds neither agent's
#   grant: its "claude" or "codex" on PATH is a relay wrapper (adapters/_shared/host_agents.py,
#   own_jail) that sends its arguments and working folder over one Unix socket bound into
#   that jail. Here, outside every jail, each request is checked as the wrapper of an agent
#   in the same jail would check it (only `claude -p`, `codex exec`, or a version or help
#   check; an orchestrator's options that would replace a control dropped; Codex only in its
#   folders), then started by the run's entry broker as a launch of that host entry of its
#   own: its own adapter's binds and controls, its own connection's grant token, its own way
#   out (the Claude plan's allow-list route, or the proxy relay of its grant), the run's
#   risk check and exec record, and the folders it shares with the orchestrator (its working
#   folder, read-only or writable as the adapter says). Its stdin, stdout and stderr are
#   relayed, and its exit code returned, so the orchestrator sees the agent it started.
#   The run's pause, resume and stop reach every agent jail as they reach the orchestrator's.
#   On Windows a Codex call given a checked copy of its skills gets a CODEX_HOME of its own
#   (codex_call_home), where Codex reads them: it finds user skills there and in the Profile
#   known folder, never by $HOME as on Linux.
#   An agent that works in a terminal (AgentJail.terminal: Gas City's, a pack's agent with a coding
#   agent of its own) is started the same way, each of its sessions in a jail of its own, given a
#   terminal there that is its pane's (adapters/_shared/injail/agent_terminal.py): its command is
#   its whole wrapper, which checks its arguments there as in the orchestrator's jail, and of the
#   folders it may be started in it can write the one it was.
# Used by: harness.entries.run (an entry whose LaunchPlan has agent_jails),
#   tests/entries/test_agent_jails.py.
#
# Protocol with the in-jail client (adapters/_shared/injail/agent_client.py), one JSON object
# per line: it sends {"command", "argv", "cwd"} (and for a terminal "size", [rows, columns], and
# "env", the orchestrator's variables AgentJail.passes names), then {"op": "stdin", "data"} (base64),
# {"op": "stdin_eof"} or {"op": "stop"}; it is sent {"event": "refused", "reason"}, or
# {"event": "started"}, {"event": "out", "fd", "data"} and at the end {"event": "exited",
# "returncode"}.

from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from adapters._shared.injail import unix_client
from harness.entries.contract import AgentJail
from harness.runtime import served, sock_compat

SOCKET_INSIDE = "/run/haskap-agents.sock"
# The longest request line accepted from inside.
MAX_REQUEST = 1 << 20
_VERSION = ("--version", "-v", "-V", "-h", "--help")


# Returns: ``args`` without the options an orchestrator may not pass to ``host``, because
#   they would replace a control its adapter set (host_agents._OVERRIDES): each valued option
#   with its value (written apart, as --opt=value, or attached to its short form: -cvalue),
#   and each option alone.
def drop_overrides(host: str, args: list[str]) -> list[str]:
    from adapters._shared.host_agents import _OVERRIDES

    valued, alone = _OVERRIDES[host]
    short = tuple(v for v in valued if len(v) == 2 and v[0] == "-" and v[1] != "-")
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a in valued:
            skip = True
            continue
        if a in alone or any(a.startswith(v + "=") for v in valued) \
                or any(a.startswith(v) for v in short):
            continue
        out.append(a)
    return out


# Returns: The agent's command for the orchestrator's ``args`` started in ``cwd``, or the
#   reason it is refused: for Claude Code only a headless run (-p/--print) with its controls,
#   for Codex only `codex exec` (or `codex e`) with its controls, and only in one of its
#   workdirs (its last -C/--cd, else ``cwd``); for OpenCode only `opencode run` with its
#   controls; for pi its controls first, its package commands refused; for each a version or
#   help check alone.
def command_for(spec: AgentJail, args: list[str], cwd: str) -> list[str] | str:
    binary = str(spec.binary)
    if spec.host == "roo-cli":
        # Roo Code CLI's command, as its wrapper gives it (--print only, in its own folders).
        from adapters._shared.host_agents import agent_jail_command

        return agent_jail_command(spec, args, cwd)
    name = {"claude-code": "claude", "opencode": "opencode", "pi": "pi",
            "goose": "goose", "aider": "aider"}.get(spec.host, "codex")
    if args[:1] and args[0] in _VERSION:
        return [binary, args[0]]
    if spec.host == "claude-code":
        if any(a in ("-p", "--print") for a in args):
            return [binary, *spec.flags, *drop_overrides("claude-code", args)]
        return (f"claude {args[0] if args else '(interactive)'} is not offered in this "
                "sandbox: only claude -p")
    if spec.host == "codex":
        if args[:1] not in (["exec"], ["e"]):
            return (f"codex {args[0] if args else '(interactive)'} is not offered in this "
                    "sandbox: only codex exec")
        rest = drop_overrides("codex", args[1:])
        folder, take = cwd, False
        for a in rest:
            if take:
                folder, take = a, False
            elif a in ("-C", "--cd"):
                take = True
            elif a.startswith("--cd="):
                folder = a[len("--cd="):]
            elif a.startswith("-C") and len(a) > 2:
                folder = a[2:].removeprefix("=")
        folder = os.path.join(cwd, folder)
        allowed = {os.path.realpath(d) for d in spec.workdirs}
        if os.path.realpath(folder) not in allowed:
            said = ", ".join(str(d) for d in spec.workdirs)
            return (f"{name}: Haskap runs Codex here only in {said}, where it sees only the "
                    f"skills Haskap offers; not in {folder}")
        # (Behind the program serving its MCP servers, where it has one: AgentJail.prefix.)
        return [*spec.prefix, binary, "exec", *spec.flags, *rest]
    if spec.host == "opencode":
        # `opencode run` only, its adapter's controls, nothing the orchestrator would put in
        # their place (its --model, --agent, server and permission-skipping options).
        if args[:1] != ["run"]:
            return (f"opencode {args[0] if args else '(interactive)'} is not offered in this "
                    "sandbox: only opencode run")
        return [binary, "run", *spec.flags, *drop_overrides("opencode", args[1:])]
    if spec.host == "goose":
        # `goose run` only, with its controls; every program its tree starts is checked at
        # exec by its jail's guard (its manifest's execve-audit).
        if args[:1] != ["run"]:
            return (f"goose {args[0] if args else '(interactive)'} is not offered in this "
                    "sandbox: only goose run")
        # (On Linux behind Haskap's relay, which holds the grant for it: AgentJail.prefix.)
        return [*spec.prefix, binary, "run", *spec.flags, *drop_overrides("goose", args[1:])]
    if spec.host == "aider":
        # Aider with its controls (its grant guard and program first), headless on the
        # orchestrator's message; every program its tree starts is checked at exec by its jail's
        # guard (its manifest's execve-audit). Its GUI is not offered here.
        if not any(a.split("=", 1)[0] in ("--message", "--msg", "-m", "--message-file", "-f")
                   for a in args):
            return "aider is offered in this sandbox only with a message (--message)"
        return [binary, *spec.flags, *drop_overrides("aider", args)]
    if spec.host == "pi":
        # pi with its controls (its program first), its package commands refused.
        if args[:1] and args[0] in ("install", "remove", "uninstall", "update", "list", "config"):
            return f"pi {args[0]} is not offered in this sandbox"
        return [binary, *spec.flags, *drop_overrides("pi", args)]
    return f"no agent {spec.host!r}"


# The program that gives an agent a terminal in its jail.
TERMINAL = Path(unix_client.__file__).resolve().with_name("agent_terminal.py")


# Returns: (``spec``, an agent that works in a terminal, as one session of it in ``cwd`` has it:
#   that folder its to write, what is covered there and in what else its jail holds, and of the
#   variables the request ``req`` gives those it may have, never in the place of its own; the
#   command that starts it there with the orchestrator's ``args``).
# Errors: ValueError for a folder that is not one of its own, or a size that is none.
def terminal_for(spec: AgentJail, args: list[str], cwd: str, req: dict) -> tuple[AgentJail, list]:
    import dataclasses

    from adapters._shared.injail import confine

    here = Path(os.path.realpath(cwd))
    if here not in {Path(os.path.realpath(d)) for d in spec.workdirs}:
        raise ValueError(f"{spec.command}: Haskap opens it here only in "
                         f"{', '.join(str(d) for d in spec.workdirs)}; not in {cwd}")
    size = req.get("size")
    if not (isinstance(size, list) and len(size) == 2
            and all(isinstance(n, int) and 0 <= n < 1 << 16 for n in size)):
        raise ValueError(f"{spec.command}: not the size of a terminal")
    given = req.get("env") if isinstance(req.get("env"), dict) else {}
    env = {k: v for k, v in given.items()
           if isinstance(v, str) and "\0" not in v and not confine.is_loader_env(k)
           and any(k == n or (n.endswith("*") and k.startswith(n[:-1])) for n in spec.passes)}
    rw = (*spec.rw, here)
    held = [Path(os.path.realpath(p)) for p in (*spec.ro, *rw)]
    # (Another session's folder is not its to see covered, nor one its jail does not hold.)
    others = {Path(os.path.realpath(d)) for d in spec.workdirs} - {here}
    hidden = tuple(h for h in spec.hidden if any(b in h.parents for b in held)
                   and (here in h.parents or not any(o in h.parents for o in others)))
    covered = [str(h.relative_to(here)) for h in hidden if here in h.parents]
    command = ["/usr/bin/python3", "-I", str(TERMINAL), *(str(n) for n in size),
               *(x for c in covered for x in ("--covered", c)), "--", str(spec.binary), *args]
    return dataclasses.replace(spec, env={**env, **spec.env}, rw=rw, hidden=hidden), command


# The suffix of the folder a Codex agent's calls' own CODEX_HOMEs are made in (call_homes).
CALL_HOMES = "call-homes"


# Returns: The folder Codex's calls' own CODEX_HOMEs are made in, for its own-jail home ``base``
#   (in the agent's scratch, which its jail may write): beside that scratch, never in it
#   (<scratch>.call-homes), so no call's jail can write another call's home; each call is given
#   its own alone (codex_call_home).
def call_homes(base: Path) -> Path:
    scratch = Path(base).parent
    return scratch.with_name(f"{scratch.name}.{CALL_HOMES}")


# Copies what CODEX_HOME ``base`` holds, but its skills, to ``home``: nothing that a link in it leads to outside it, as the
#   agent's jail can write there and the copy is another jail's to read.
# Returns: The names of what was copied.  Errors: OSError when it cannot be, or a folder is swapped for a link meanwhile.
def _copy_home(base: Path, home: Path) -> list[str]:
    from harness.runtime import plain_copy

    out, base = [], Path(os.path.realpath(base))
    for entry in sorted(base.iterdir()) if base.is_dir() else ():
        real = Path(os.path.realpath(entry))
        if entry.name == "skills" or base not in real.parents:
            continue
        # (Taken where it leads to, no link followed then: one put there since leads nowhere.)
        rel = real.relative_to(base).as_posix()
        if real.is_dir():
            plain_copy.copy_tree(base, home / entry.name, rel=rel, links=False)
        elif not plain_copy.copy_file(base, rel, home / entry.name):
            continue
        out.append(entry.name)
    return out


# Returns: (the CODEX_HOME of a Codex call ``argv`` of ``spec`` given a checked copy of its
#   skills, the folders of it to seal), or None where ``argv`` names no such copy (Codex's
#   launcher, host_agents.launcher_text, then refuses it), or not on Windows. On Windows Codex
#   finds user skills in $CODEX_HOME/skills and in the Profile known folder alone, never by
#   $HOME (which the launcher sets to the copy, as on Linux): so the call gets a home of its
#   own (call_homes), outside every folder its jail binds, which the orchestrator's jail does
#   not see either: what that home holds (every file and folder copied, sealed as it is sealed
#   there), and a skills folder holding a directory junction
#   (no administrator or Developer Mode needed) per skill of the copy's .agents/skills, and
#   of the home's own skills folder (its bundled .system), sealed, as Codex's adapter makes
#   its home's skills (adapters/codex_adapter/runner.py: skills.link). The copy is read-only
#   to the jail (its folder of checked copies is bound read-only), so no skill can be changed,
#   added or taken away there. Nothing is readable that was not.
# Errors: OSError where it cannot be made, or would be inside a folder the jail binds.
def codex_call_home(spec: AgentJail, argv: list[str]) -> tuple[Path, tuple[Path, ...]] | None:
    import re

    from adapters._shared import skills
    from adapters._shared.host_agents import SKILLS_HOME_OPTION
    from harness.runtime import file_lock

    if sys.platform != "win32" or spec.host != "codex" or SKILLS_HOME_OPTION not in argv[:-1]:
        return None
    copy = Path(argv[argv.index(SKILLS_HOME_OPTION) + 1])
    given = copy / ".agents" / "skills"
    base = Path(spec.env.get("CODEX_HOME") or "")
    m = re.fullmatch(r"call-(\d+)\.codex", copy.name)
    if m is None or not base.name or not copy.is_absolute() \
            or not _inside(str(copy), spec.ro) or not given.is_dir() \
            or given.is_symlink() or given.is_junction():
        return None
    home = call_homes(base) / f"call-{m.group(1)}"
    if _inside(str(home.parent), (*spec.ro, *spec.rw, *spec.hidden)):
        raise OSError(f"{home.parent} is inside a folder its jail binds")
    file_lock.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    sealed_here = {os.path.normcase(os.path.realpath(s)) for s in spec.sealed}
    sealed: list[Path] = [home / "skills"]
    sealed += [home / name for name in _copy_home(base, home)
               if os.path.normcase(os.path.realpath(base / name)) in sealed_here]
    own = sorted((base / "skills").iterdir()) if (base / "skills").is_dir() else []
    skills.link(tuple((s.name, s) for s in (*own, *sorted(given.iterdir())) if s.is_dir()),
                home / "skills")
    return home, tuple(sealed)


# Returns: Whether ``path`` is ``root`` or inside it.
def _inside(path: str, roots) -> bool:
    # normcase: on Windows either separator and any case name one place; elsewhere a no-op.
    real = os.path.normcase(os.path.realpath(path))
    return any(real == r or real.startswith(r.rstrip(os.sep) + os.sep)
               for r in (os.path.normcase(os.path.realpath(r)) for r in roots))


# The launcher of one entry run's agent jails: serves the socket bound into the
# orchestrator's jail until ``close``. ``specs`` are the agents by command name; ``base`` is
# each one's launch request beside its plan (entry, way out, sign-in, risk socket, exec
# record), as harness.entries.run makes it; ``broker_path`` is the run's entry broker;
# ``emit`` records each agent jail's start and end on the run.
class Launcher:

    def __init__(self, specs: dict[str, AgentJail], base: dict[str, dict], broker_path: str,
                 *, parent: Path | None = None, emit: Callable[[dict], None] | None = None
                 ) -> None:
        self.specs, self.base, self.broker_path = specs, base, broker_path
        self.emit = emit or (lambda _e: None)
        from harness.runtime import socket_path

        socket_path.check_mac_in(parent, "ha-", "agents.sock")
        self._dir = tempfile.mkdtemp(prefix="ha-", dir=parent)
        os.chmod(self._dir, 0o700)
        self.path = Path(self._dir) / "agents.sock"
        if sys.platform == "win32":
            # Winsock's AF_UNIX (harness.runtime.winsock_unix), in its 0700 folder.
            from harness.runtime import winsock_unix

            self._srv = winsock_unix.unix_listen(str(self.path), 16)
        else:
            self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._srv.bind(str(self.path))
            os.chmod(self.path, 0o600)
            sock_compat.no_files(self._srv)
            self._srv.listen(16)
        self._lock = threading.Lock()
        self._live: set = set()
        self._paused = False
        self._closed = threading.Event()
        self.started = 0
        threading.Thread(target=self._accept, daemon=True, name="agent-jails").start()

    # Sends ``op`` ("pause", "resume" or "stop") to every agent jail running now.
    def control(self, op: str) -> None:
        with self._lock:
            if op in ("pause", "resume"):
                self._paused = op == "pause"
            live = list(self._live)
        for w in live:
            w(op)

    # Stops accepting, stops every agent jail still running and removes the socket.
    def close(self) -> None:
        self._closed.set()
        # Shut down first: a closed listener does not wake a thread blocked in accept().
        served.close(self._srv)
        self.control("stop")
        with contextlib.suppress(OSError):
            self.path.unlink()
        with contextlib.suppress(OSError):
            os.rmdir(self._dir)

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            inner = conn.makefile("rb")
            sending = threading.Lock()

            def tell(obj: dict) -> None:
                with sending, contextlib.suppress(OSError):
                    conn.sendall(json.dumps(obj).encode() + b"\n")

            try:
                line = inner.readline(MAX_REQUEST)
                req = json.loads(line or b"{}")
                command = str(req.get("command") or "")
                args = [str(a) for a in req.get("argv") or []]
                cwd = str(req.get("cwd") or "")
            except (ValueError, AttributeError, OSError):
                return tell({"event": "refused", "reason": "not a request to start an agent"})
            spec = self.specs.get(command)
            if spec is None:
                return tell({"event": "refused", "reason": f"no agent {command!r} here"})
            # (A terminal's folder is one of its own: terminal_for.)
            if not os.path.isabs(cwd) or not (spec.terminal
                                              or _inside(cwd, (*spec.ro, *spec.rw))):
                return tell({"event": "refused",
                             "reason": f"{command} may not be started in {cwd}"})
            if spec.terminal:
                try:
                    spec, got = terminal_for(spec, args, cwd, req)
                except (ValueError, OSError) as exc:
                    return tell({"event": "refused", "reason": str(exc)})
            else:
                got = command_for(spec, args, cwd)
            if isinstance(got, str):
                return tell({"event": "refused", "reason": got})
            self._run(spec, got, cwd, inner, tell)

    # Starts ``argv`` of agent ``spec`` in its own jail through the broker and relays it to
    # the in-jail client until it exits (or the client goes, which stops it).
    def _run(self, spec: AgentJail, argv: list[str], cwd: str, inner, tell) -> None:
        env, rw, sealed = dict(spec.env), list(spec.rw), list(spec.sealed)
        # (A Codex call's own CODEX_HOME, where on Windows it reads its checked skills.)
        try:
            made = codex_call_home(spec, argv)
        except OSError as exc:
            return tell({"event": "refused",
                         "reason": f"Codex's home for this call was not made ({exc})"})
        if made is not None:
            env["CODEX_HOME"] = str(made[0])
            rw.append(made[0])
            sealed += made[1]
        launch = {**self.base[spec.command], "op": "launch", "entry": spec.host, "stream": True,
                  "plan": {"argv": argv, "env": env, "chdir": cwd,
                           "ro": [str(p) for p in spec.ro], "rw": [str(p) for p in rw],
                           "hidden": [str(p) for p in spec.hidden],
                           "sealed": [str(p) for p in sealed],
                           # (goose's, for a "goose: --container" line of a run of its own.)
                           "no_container_daemon": True,
                           **({"login_shell": str(spec.login_shell)} if spec.login_shell else {}),
                           **({"exec_check_marked": True} if spec.exec_check_marked else {})}}
        try:
            b = unix_client.connect(self.broker_path)
        except OSError as exc:
            return tell({"event": "refused", "reason": f"the entry broker is gone ({exc})"})
        with b:
            bf = b.makefile("rb")
            to_broker = threading.Lock()

            def op(name: str, **more) -> None:
                with to_broker, contextlib.suppress(OSError):
                    b.sendall(json.dumps({"op": name, **more}).encode() + b"\n")

            b.sendall(json.dumps(launch).encode() + b"\n")
            first = json.loads(bf.readline() or b"{}")
            if first.get("event") == "waits":
                # (The broker sees a stop meanwhile, and has all it is told once it started.)
                with self._lock:
                    self._live.add(op)
                while first.get("event") == "waits":
                    first = json.loads(bf.readline() or b"{}")
            if first.get("event") != "started":
                with self._lock:
                    self._live.discard(op)
                return tell({"event": "refused",
                             "reason": str(first.get("reason") or "it was not started")})
            with self._lock:
                self._live.add(op)
                paused = self._paused
                self.started += 1
            if paused:
                op("pause")
            self.emit({"event": "adapter_control", "control": "agent_jail_started",
                       "agent": spec.host, "connection": spec.connection})
            tell({"event": "started"})

            def from_inner() -> None:
                try:
                    for line in served.lines(inner):
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            continue
                        if msg.get("op") == "stdin":
                            op("stdin", data=str(msg.get("data") or ""))
                        elif msg.get("op") in ("stdin_eof", "stop"):
                            op(msg["op"])
                finally:
                    # The orchestrator's side went away: its agent may not keep running.
                    op("stop")

            threading.Thread(target=from_inner, daemon=True).start()
            code = -1
            try:
                for line in served.lines(bf):
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("event") == "out":
                        tell({"event": "out", "fd": int(msg.get("fd") or 1),
                              "data": str(msg.get("data") or "")})
                    elif msg.get("event") == "exited":
                        code = int(msg.get("returncode", -1))
                        break
            finally:
                with self._lock:
                    self._live.discard(op)
            self.emit({"event": "adapter_control", "control": "agent_jail_exited",
                       "agent": spec.host, "connection": spec.connection, "returncode": code})
            tell({"event": "exited", "returncode": code})


# Yields: A Launcher for ``specs`` (closed at the end, every agent jail stopped).
@contextlib.contextmanager
def serve(specs: dict[str, AgentJail], base: dict[str, dict], broker_path: str, *,
          parent: Path | None = None, emit=None) -> Iterator[Launcher]:
    launcher = Launcher(specs, base, broker_path, parent=parent, emit=emit)
    try:
        yield launcher
    finally:
        launcher.close()
