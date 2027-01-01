# harness/custom_entries/confined.py
# Purpose: The adapter code of a custom entry (its runner, the hooks of its Setup, its senders),
#   called in a sandboxed helper, with everything it answers checked before Haskap uses it.
# Used by: harness.entries.run (load_runner's stand-in for a custom entry), harness.entries
#   .setup and .senders, harness.custom_entries.checking, harness.machines.vm_guest.
#
# An adapter says how its program is started (LaunchPlan) and how its run ended (Outcome), with
# everything a built-in one may say. For a custom entry that is somebody else's word, so:
# * it is called in a jail of its own by an entry broker, with no network at all: its own folder,
#   its installation and Haskap's own code read-only, and only the run's places writable
#   (adapters/_shared/injail/custom_runner.py). Of the person's accounts it is given those the
#   entry declared and the person connected, and nothing else of theirs;
# * what it answers is checked here for its form, and against what the approved manifest gives:
#   the working copy as the entry point has it, the agents it names, the hosts the run's own
#   inputs name. The rest (which places, sockets and needs its program gets) is the broker's
#   check, as for every entry: a plan is refused there, never trimmed;
# * its outputs are the ones Haskap collected and checked itself, and every program its jail
#   starts is checked before it runs, whatever its plan says.
# When the helper cannot be started in its sandbox, the run does not start.

from __future__ import annotations

import ast
import base64
import contextlib
import inspect
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import unicodedata
from functools import cache
from pathlib import Path

from harness.custom_entries.manifest import is_call
from harness.custom_entries.refusals import CustomRefused
from harness.entries.contract import (
    AgentJail,
    KeptDatabase,
    LaunchPlan,
    Outcome,
    RunContext,
)

# How long one call may take, and the most it may answer.
CALL_S = 300
MAX_ANSWER = 8 << 20
MAX_ENV_BYTES = 4 << 20
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.()-]{0,199}$")
# What stands for the entry's own Python in a plan's command.
PYTHON = ("python", "python3")
# The variable that tells its helper where the home it keeps is (adapters/_shared/injail/custom_runner.py).
HOME_ENV = "HASKAP_ENTRY_HOME"
# The kind of each field of a LaunchPlan, and of an AgentJail, as the helper's answer holds it.
_PLAN = {
    "argv": "texts", "env": "env", "chdir": "path", "ro": "paths", "rw": "paths",
    "agents": "names", "hidden": "paths", "sealed": "paths", "swapped": "pairs",
    "own_folders": "pairs", "kept_databases": "databases",
    "system_build_tools": "flag", "container_daemon": "flag", "mac_grants": "texts",
    "agent_jails": "jails",
    "model_names": "names", "role_models": "names", "browser_uploads": "paths",
    "browser_profile": "path?", "offered_skills": "path?", "meter_bound": "number",
    "meter_grace_s": "number", "login_shell": "path?", "exec_check_marked": "flag",
    "preview_exclude": "numbers", "local_port": "number", "exposed_port": "number",
    "gemini_client": "flag", "plan_rehosted": "flag", "direct": "flag", "offline": "flag",
    "accounts": "flag", "keys_outside": "text", "hosted": "texts",
    "hosts": "texts", "http_hosts": "texts", "host_patterns": "texts",
}
_DATABASE = {
    "db": "path", "columns": "names", "counted": "texts",
    "links": "lists", "files": "flag",
}
_JAIL = {
    "host": "text", "command": "text", "connection": "text", "binary": "path", "flags": "texts",
    "env": "env", "ro": "paths", "rw": "paths", "hidden": "paths", "sealed": "paths",
    "workdirs": "paths", "exec_check_marked": "flag", "prefix": "texts",
    "login_shell": "path?", "terminal": "flag", "passes": "texts", "own_grant": "texts",
    "hosts": "texts", "http_hosts": "texts",
}
# The macOS grants any entry's plan may name (harness.platform.macos.macos_seatbelt).
_MAC_GRANTS = ("tls-trust",)


# Returns: ``path`` as it is, whatever links are on the way.
def _real(path) -> Path:
    return Path(os.path.realpath(path))


# Returns: Whether ``path`` is one of ``places`` or inside one, links followed.
def _inside(path, places) -> bool:
    real = _real(path)
    return any(real == p or p in real.parents for p in map(_real, places))


# Returns: Text ``s`` with nothing in it that a page or a terminal acts on, at most ``n`` long.
def plain(s, n: int) -> str:
    return "".join(c for c in str(s) if c in "\n\t" or unicodedata.category(c) not in (
        "Cc", "Cf", "Co", "Cs"))[:n]


# The places a run's program is given when its plan names none: what its approved manifest says
# its entry point has of the working copy, its inputs, its installation and its own folders.
class Places:
    def __init__(self, ctx: RunContext) -> None:
        from harness.entries import homes, install
        from harness.entries.manifest import workspace_of

        self.mode = mode = workspace_of(ctx.entry.manifest, ctx.entry_point)
        interpreter = install.interpreter_root(ctx.install_dir)
        node = shared_node(ctx.install_dir)
        self.ro = [*([ctx.entry.source_dir] if ctx.entry.source_dir is not None else []),
                   ctx.entry.adapter_dir, ctx.install_dir,
                   *([interpreter] if interpreter is not None else []),
                   *([node] if node is not None else []),
                   *(Path(p) for p in ctx.inputs.values() if p is not None),
                   *([ctx.workspace] if mode == "ro" else [])]
        self.home = [homes.home(ctx.entry.id)] if ctx.entry.manifest.sandbox.home else []
        self.rw = [ctx.outputs_dir, ctx.scratch, *self.home,
                   *([ctx.workspace] if mode == "rw" else [])]
        self.start = ctx.workspace if mode != "none" else ctx.scratch


# ------------------------------------------------------------------ the helper

# Returns: The folders of Haskap's own code and libraries the helper reads, and the command that
#   starts it: this Haskap's Python, told where they are.
@cache
def _program() -> tuple[tuple[Path, ...], tuple[str, ...]]:
    import importlib.util

    from harness.paths import harness_root

    root = harness_root()
    sites = []
    for name in ("pydantic", "yaml", "cryptography"):
        found = importlib.util.find_spec(name)
        if found is not None and found.origin:
            sites.append(Path(found.origin).resolve().parent.parent)
    sites = list(dict.fromkeys(sites))
    base = Path(sys.base_prefix).resolve()
    reads = [root / "harness", root / "adapters", root / "config", *sites,
             *([] if base.is_relative_to("/usr") else [base])]
    helper = root / "adapters" / "_shared" / "injail" / "custom_runner.py"
    return (tuple(p.resolve() for p in reads if p.is_dir()),
            (str(Path(sys.executable).resolve()), "-I", "-B", str(helper), str(root),
             *map(str, sites)))


# Returns: What the broker lets the helper of ``entry`` read beside what every launch of an entry
#   may (harness.entries.broker._launch).
def helper_reads(entry) -> list[Path]:
    return [*_program()[0], entry.adapter_dir.resolve().parent]


# Returns: Entry ``entry`` as the broker starts its helper: its folders, installation and home,
#   and none of its network, accounts, needs or controls of a run.
def helper_entry(entry):
    from dataclasses import replace

    from harness.entries.manifest import Compute, Network, Sandbox

    m = entry.manifest
    none = m.models.model_copy(update={"protocol": "none", "tool_routes": (), "intercept": ()}) \
        if m.models is not None else None
    points = tuple(p.model_copy(update={"web": ""}) for p in m.entry_points)
    return replace(entry, manifest=m.model_copy(update={
        "network": Network(), "sandbox": Sandbox(home=m.sandbox.home), "compute": Compute(),
        "accounts": (), "account_use": {}, "models": none, "pack": None, "cache": None,
        "entry_points": points}))


# Returns: Haskap's own places, as the helper's code finds them (harness.paths): their paths
#   alone, since none of them is in its sandbox but its entry's home and the installations.
def _environment(scratch: Path) -> dict[str, str]:
    from harness import paths
    from harness.runtime import toolchains

    return {"PATH": "/usr/bin:/bin", "HOME": str(scratch), "TMPDIR": str(scratch),
            "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8", "HASKAP_SANDBOX": "1",
            "HASKAP_HOME": str(paths.haskap_home()), "HASKAP_DATA_HOME": str(paths.data_dir()),
            "HASKAP_TOOLCHAINS": str(toolchains.install_root()), "HASKAP_REAL_DATA": "1",
            **({"HASKAP_TEST_MODE": "1"} if paths.test_mode() else {})}


# Writes the accounts entry ``entry`` declared and the person connected into a private file in
#   ``folder``, as harness.entries.accounts keeps them, for its helper alone.
# Returns: The file, or None when there is none.
def _accounts_file(entry, folder: Path) -> Path | None:
    from harness.entries import accounts

    if not entry.manifest.accounts:
        return None
    accounts.env_for(entry.manifest)        # (A signed-in one's token is made fresh by this.)
    saved = accounts._read()
    given = {i: {k: v for k, v in saved.get(i, {}).items()
                 if not k.startswith("_") or k == "_oauth_expires"}
             for i in entry.manifest.accounts if accounts.connected(i)}
    if not given:
        return None
    path = folder / f".accounts-{secrets.token_hex(8)}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"accounts": given}, f)
    return path


# Calls the adapter of ``entry`` in the helper with ``request``, through the entry broker at
#   ``broker_path``: ``ro`` and ``rw`` are what it sees beside its own folder and installation,
#   ``scratch`` a writable folder of the run's. ``on_ask`` answers a sender's questions. Of the home
#   it keeps it sees ``project``'s (harness.entries.project_homes).
# Returns: its answer (a mapping).
# Errors: CustomRefused when its sandbox did not start, or what it says it refuses.
def called(entry, broker_path: str, request: dict, *, scratch: Path, ro=(), rw=(),
           seconds: int = CALL_S, on_ask=None, project: str = "") -> dict:
    from harness.entries import homes, install

    reads, argv = _program()
    scratch.mkdir(parents=True, exist_ok=True)
    installed = install.installed(entry)
    home = homes.home(entry.id) if entry.manifest.sandbox.home else None
    folders = [scratch, *([home] if home is not None else []), *rw]
    readable = [*reads, entry.adapter_dir.parent, *ro]
    for one in (installed, *_agents_folders(entry)):
        if one is not None:
            python = install.interpreter_root(one)
            readable += [one, *([python] if python is not None else [])]
    given = _accounts_file(entry, scratch)
    try:
        out, err, code = run_jailed(
            entry, broker_path, list(argv),
            env={**_environment(scratch), **({HOME_ENV: str(home)} if home is not None else {})}, ro=readable,
            rw=folders, chdir=entry.adapter_dir, helper=True, seconds=seconds, on_ask=on_ask, project=project,
            given=json.dumps({"slug": entry.slug, "digest": entry.digest,
                              "where": str(entry.adapter_dir.parent),
                              "install_dir": str(installed or ""),
                              "accounts": str(given or ""), **request}).encode() + b"\n")
    finally:
        if given is not None:
            given.unlink(missing_ok=True)
    name = entry.manifest.name
    try:
        got = json.loads(out.strip().splitlines()[-1])
    except (ValueError, RecursionError, IndexError):
        got = None
    if code != 0 or not isinstance(got, dict):
        raise CustomRefused("{name} could not be run in its sandbox: {why}",
                            name=name, why=plain(err.strip()[-400:] or f"exit {code}", 400))
    for key in ("refused", "broken"):
        if key in got:
            raise CustomRefused("{name}'s adapter says: {why}", name=name,
                                why=plain(got[key], 1000))
    return got


# Returns: The installations of the coding agents ``entry`` starts (its manifest's agents) that
#   are here, which its adapter reads to start them.
def _agents_folders(entry) -> list[Path]:
    from harness.entries import install, registry

    out = []
    for host in entry.manifest.agents:
        e = registry.get(host)
        if e is not None and (found := install.installed(e)) is not None:
            out.append(found)
    return out


# Runs ``argv`` in a jail of entry ``entry``'s through the entry broker, with no network at all:
#   ``ro`` and ``rw`` are what it sees, ``given`` its stdin. ``helper``: it is the entry's
#   adapter helper, which also reads Haskap's own code. ``project`` is the one whose part of the
#   entry's home it sees. With ``on_ask``, a line of its stdout
#   that is {"ask": ...} is answered on its stdin by on_ask(line). With ``on_line``, each line of
#   its stdout is given to on_line, which returns the messages to send next, or None once it has
#   all it wants: the jail is ended then.
# Returns: (its stdout without those lines, the end of its stderr, its exit code).
# Errors: CustomRefused when its jail did not start, or it wrote too much or took too long.
def run_jailed(entry, broker_path: str, argv: list[str], *, env: dict[str, str], ro: list,
               rw: list, chdir: Path, given: bytes = b"", seconds: int = CALL_S,
               helper: bool = False, on_ask=None, on_line=None, project: str = "") -> tuple[str, str, int]:
    from harness.runtime import winsock_unix

    launch = {"op": "launch", "entry": entry.id, "sender": True, "no_way_out": True,
              "stream": True, "proxy_socket": "", "project": project, **({"helper": True} if helper else {}),
              "plan": {"argv": [str(a) for a in argv], "env": env, "chdir": str(chdir),
                       "ro": list(dict.fromkeys(str(p) for p in ro if Path(p).exists())),
                       "rw": [str(p) for p in rw], "hidden": [], "sealed": []}}
    out, err, line_ = bytearray(), bytearray(), bytearray()
    why = "the entry broker did not answer"
    try:
        with winsock_unix.unix_connect(broker_path) as s:
            late = threading.Timer(seconds, lambda: _hang_up(s))
            late.daemon = True
            late.start()
            try:
                # (Read with a buffer: without one a line is read byte by byte.)
                f, lines = s.makefile("wb", buffering=0), s.makefile("rb")

                def send(obj: dict) -> None:
                    f.write(json.dumps(obj).encode() + b"\n")

                def feed(data: bytes) -> None:
                    for i in range(0, len(data), 1 << 16):
                        send({"op": "stdin", "data": base64.b64encode(
                            data[i:i + (1 << 16)]).decode("ascii")})

                send(launch)
                for line in iter(lines.readline, b""):
                    msg = json.loads(line)
                    event = msg.get("event")
                    if event == "refused":
                        why = str(msg.get("reason") or "")
                        break
                    if event == "started":
                        feed(given)
                        if on_ask is None and on_line is None:
                            send({"op": "stdin_eof"})
                    elif event == "out":
                        got = base64.b64decode(str(msg.get("data") or ""))
                        if msg.get("fd") != 1:
                            err = (err + got)[-4000:]
                        elif on_ask is None and on_line is None:
                            out += got
                        else:
                            line_ += got
                            while b"\n" in line_:
                                one, _, rest = bytes(line_).partition(b"\n")
                                line_ = bytearray(rest)
                                if on_line is not None:
                                    said = on_line(one)
                                    if said is None:
                                        return "", err.decode("utf-8", "replace"), 0
                                    for m in said:
                                        feed(json.dumps(m).encode() + b"\n")
                                elif one.startswith(b'{"ask"'):
                                    feed(json.dumps(on_ask(json.loads(one))).encode() + b"\n")
                                else:
                                    out += one + b"\n"
                        if len(out) + len(line_) > MAX_ANSWER:
                            why = "it answered far too much"
                            break
                    elif event == "exited":
                        return (out.decode("utf-8", "replace"), err.decode("utf-8", "replace"),
                                int(msg.get("returncode", -1)))
                else:
                    why = f"it did not answer within {seconds} seconds"
            finally:
                late.cancel()
    except (OSError, ValueError) as exc:
        why = f"it did not answer within {seconds} seconds" if isinstance(exc, OSError) \
            else "its answer could not be read"
    raise CustomRefused("{name} could not be run in its sandbox: {why}",
                        name=entry.manifest.name, why=plain(why, 600))


# Ends connection ``s`` (which ends the jail at its other end).
def _hang_up(s) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


# ------------------------------------------------------------------ a run

# A custom entry's runner, as harness.entries.run uses any runner. ``broker_path`` is the run's
# entry broker's socket.
class ConfinedRunner:
    def __init__(self, entry, broker_path: str) -> None:
        self.entry, self.broker_path = entry, str(broker_path)
        # What its runner says of itself (harness.entries.contract), once it was asked for a plan.
        self.client_env: tuple[str, ...] = ()
        self._ends = False

    # Returns: The checked plan for ``ctx``.
    # Errors: CustomRefused when the helper could not run it, or its answer asks for more than
    #   the manifest gives.
    def prepare(self, ctx: RunContext) -> LaunchPlan:
        if is_call(self.entry.manifest, ctx.entry_point):
            plan = _call_plan(ctx)
        else:
            got = self._call("prepare", ctx, {})
            self._ends = got.get("ended") is True
            self.client_env = tuple(x for x in got.get("client_env") or () if isinstance(x, str))
            plan = checked_plan(got.get("plan"), ctx)
        # Its accounts' variables, when its runner gave none of them itself.
        from dataclasses import replace

        from harness.entries import accounts

        mine = accounts.env_for(self.entry.manifest) if self.entry.manifest.accounts else {}
        return plan if not mine or set(mine) & set(plan.env) else replace(
            plan, env={**mine, **plan.env})

    # Returns: How the run ended by the runner's reading of its exit code: its outputs are those
    #   Haskap collected, and a run with a problem never counts as completed.
    def interpret(self, ctx: RunContext, returncode: int, outputs: tuple, problems: tuple
                  ) -> Outcome:
        if is_call(self.entry.manifest, ctx.entry_point):
            why = "" if returncode == 0 else _said_in(ctx.scratch / CALL_WHY) \
                or f"its MCP server ended with {int(returncode)}"
            return Outcome(status="failed" if why or problems else "completed", outputs=outputs,
                           detail=why, problems=tuple(problems))
        try:
            got = self._call("interpret", ctx, {
                "returncode": int(returncode), "problems": [str(p) for p in problems],
                "outputs": [{"name": o.name, "kind": o.kind, "path": str(o.path),
                             "sha256": o.sha256} for o in outputs]})
            return checked_outcome(got.get("outcome"), outputs, problems)
        except CustomRefused as exc:
            return Outcome(status="failed", outputs=outputs, detail=str(exc),
                           problems=tuple(problems))

    # Its runner's own clean-up once the run is over, when it has one.
    def ended(self, ctx: RunContext) -> None:
        if self._ends:
            self._call("ended", ctx, {})

    # Calls ``op`` of the runner in the helper. Returns: its answer. Errors: CustomRefused.
    def _call(self, op: str, ctx: RunContext, more: dict) -> dict:
        from harness.machines import vm_guest

        places = Places(ctx)
        # (The outputs are Haskap's as it checked them once the program ended.)
        rw = places.rw if op == "prepare" else [p for p in places.rw if p == ctx.scratch
                                                or p in places.home]
        ro = [*places.ro, *(p for p in places.rw if p not in rw),
              *(p for _n, p in ctx.skills)]
        return called(self.entry, self.broker_path,
                      {"op": op, "ctx": vm_guest.context_data(ctx), **more},
                      scratch=ctx.scratch, ro=ro, rw=[p for p in rw if p != ctx.scratch], project=ctx.project)


# Where the way of working "call" (manifest.CALL) reads its call and says what went wrong, in the
# run's scratch.
CALL_FILE, CALL_WHY = "call.json", "call-why.txt"


# Returns: The plan that calls the tool the run's task names (its JSON) of one of the entry's MCP
#   servers, with no agent: Haskap's own (adapters/_shared/injail/mcp_call.py), in the entry's jail.
# Errors: CustomRefused when the task names no tool the manifest gives.
def _call_plan(ctx: RunContext) -> LaunchPlan:
    from dataclasses import replace

    from adapters._shared.injail import mcp_call
    from harness.entries import packs

    name = ctx.entry.manifest.name
    try:
        got = _call_in(Path(ctx.inputs["task"]).read_text(encoding="utf-8"))
        tool, given = str(got["tool"]), got.get("arguments") or {}
        if not isinstance(given, dict):
            raise TypeError("arguments")
    except (KeyError, TypeError, ValueError, OSError, RecursionError) as exc:
        raise CustomRefused("The task of “{name}” is not JSON with a tool and its arguments.",
                            name=name) from exc
    try:
        servers = packs.mcp_servers(ctx.entry)
    except ValueError as exc:
        raise CustomRefused("Its MCP server does not start: {why}", why=str(exc)) from exc
    s = next((s for n, s in servers.items() if tool in s["tools"]
              and got.get("server") in (None, "", n)), None)
    if s is None:
        raise CustomRefused("“{name}” has no tool “{tool}”. It has: {tools}", name=name,
                            tool=tool[:80],
                            tools=", ".join(t for s in servers.values() for t in s["tools"])[:600])
    ctx.scratch.mkdir(parents=True, exist_ok=True)
    call = ctx.scratch / CALL_FILE
    call.write_text(json.dumps({"command": [s["command"], *s["args"]], "env": s["env"],
                                "tool": tool, "arguments": given,
                                "seconds": ctx.entry_point.timeout_s}), encoding="utf-8")
    script = Path(mcp_call.__file__).resolve()
    plan = checked_plan({"argv": ["/usr/bin/python3", "-I", str(script), str(call),
                                  str(ctx.outputs_dir), str(ctx.scratch / CALL_WHY)],
                         "env": {}}, ctx)
    return replace(plan, ro=(*plan.ro, script.parent))


# Returns: The call that step text ``text`` holds: the first JSON object in it that names a tool (a
#   plan's step has the goal and what the step does around it).
# Errors: ValueError when it holds none.
def _call_in(text: str) -> dict:
    reads, at = json.JSONDecoder(), text.find("{")
    for _ in range(1000):
        if at < 0:
            break
        try:
            got, _end = reads.raw_decode(text, at)
        except (ValueError, RecursionError):
            got = None
        if isinstance(got, dict) and isinstance(got.get("tool"), str):
            return got
        at = text.find("{", at + 1)
    raise ValueError("no call")


# Returns: The text a run's program left in its file ``path``, as plain words ("" for none).
def _said_in(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        with open(path, encoding="utf-8", errors="replace") as fh:
            return plain(fh.read(4000), 4000).strip()
    except OSError:
        return ""


# Returns: ``v`` (from the helper's answer) as a value of kind ``kind`` (_PLAN).
# Errors: ValueError for one that is not.
def _typed(v, kind: str):
    if kind.endswith("?"):
        return None if v is None else _typed(v, kind[:-1])
    if kind in ("text", "path"):
        if not isinstance(v, str) or "\0" in v or len(v) > 1 << 20:
            raise ValueError("a text is not one")
        if kind == "path" and not os.path.isabs(v):
            raise ValueError(f"“{v[:80]}” is not a full path")
        return Path(v) if kind == "path" else v
    if kind == "flag" and isinstance(v, bool):
        return v
    if kind == "number" and isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 1 << 40:
        return v
    if kind == "env" and isinstance(v, dict):
        rows = {str(k): _typed(str(x), "text") for k, x in v.items()}
        bad = next((k for k in rows if not _ENV_NAME.match(k)), "")
        if bad or sum(len(k) + len(x) for k, x in rows.items()) > MAX_ENV_BYTES:
            raise ValueError(f"its environment has “{bad[:60]}”" if bad
                             else "its environment is far too large")
        return rows
    if kind == "names" and isinstance(v, dict) and len(v) <= 1000:
        return {_typed(k, "text"): _typed(x, "text") for k, x in v.items()}
    if kind == "lists" and isinstance(v, dict) and len(v) <= 1000:
        return {_typed(k, "text"): _typed(x, "texts") for k, x in v.items()}
    if isinstance(v, list) and len(v) <= 20_000:
        if kind in ("texts", "paths", "numbers"):
            return tuple(_typed(x, kind[:-1]) for x in v)
        if kind == "pairs" and all(isinstance(x, list) and len(x) == 2 for x in v):
            return tuple((_typed(a, "path"), _typed(b, "path")) for a, b in v)
        if kind == "jails" and all(isinstance(x, dict) for x in v):
            return tuple(AgentJail(**_fields(x, _JAIL)) for x in v)
        if kind == "databases" and all(isinstance(x, dict) for x in v):
            return tuple(KeptDatabase(**_fields(x, _DATABASE)) for x in v)
    raise ValueError(f"a value is not {kind}")


# Returns: ``data`` with each of its fields as its kind in ``kinds``. Errors: ValueError.
def _fields(data: dict, kinds: dict[str, str]) -> dict:
    stray = [k for k in data if k not in kinds]
    if stray:
        raise ValueError(f"it has a field “{str(stray[0])[:60]}”")
    out = {}
    for k, v in data.items():
        try:
            out[k] = _typed(v, kinds[k])
        except ValueError as exc:
            raise ValueError(f"{k}: {exc}") from exc
    return out


# Returns: The LaunchPlan Haskap starts for the runner's answer ``data``.
# Errors: CustomRefused for one that is not a plan, or asks for more than the approved manifest
#   gives. (What it may read, write and start is checked again by the broker.)
def checked_plan(data, ctx: RunContext) -> LaunchPlan:
    m = ctx.entry.manifest

    def refuse(why: str):
        raise CustomRefused("{name}'s adapter asks for more than it was approved for: {why}",
                            name=m.name, why=plain(why, 400))

    try:
        got = _fields(data if isinstance(data, dict) else {}, _PLAN)
        if not got.get("argv") or "env" not in got:
            raise ValueError("it starts nothing")
        if got.get("keys_outside", "") not in ("", "read", "full"):
            raise ValueError("keys_outside is read or full")
    except (ValueError, TypeError) as exc:
        refuse(f"its plan is not one ({exc})")
    places = Places(ctx)
    if not got.get("ro") and not got.get("rw"):
        got["ro"], got["rw"] = tuple(places.ro), tuple(places.rw)
        got["env"] = {"HOME": str(ctx.scratch), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                      "PYTHONDONTWRITEBYTECODE": "1", **got["env"]}
    if str(got.get("chdir") or ".") == ".":
        got["chdir"] = places.start
    got["argv"] = (program_of(got["argv"][0], ctx.install_dir), *got["argv"][1:])
    if not got.get("local_port") and len(m.network.local_ports) == 1:
        got["local_port"] = m.network.local_ports[0]
    if (m.network.hosts or m.network.web == "public" or got.get("local_port")
            or m.network.target != "none") \
            and not any(k.upper() == "HTTPS_PROXY" for k in got["env"]):
        # What it may reach, through the run's one way out, which lets nothing else through; a
        # server on this computer too, where it names one.
        way = f"http://127.0.0.1:{ctx.proxy_port}"
        near = "" if got.get("local_port") or m.network.target != "none" \
            else "127.0.0.1,localhost"
        got["env"] = {"HTTPS_PROXY": way, "https_proxy": way, "HTTP_PROXY": way,
                      "http_proxy": way, "NO_PROXY": near, "no_proxy": near, **got["env"]}

    # The working copy, only as its entry point has it.
    def holds_copy(p: Path) -> bool:
        return _inside(p, [ctx.workspace]) or _inside(ctx.workspace, [p])

    apart = [f for own in (ctx.outputs_dir, ctx.scratch) for f in [_real(own)]
             if _inside(own, [ctx.workspace])]
    jails = got.get("agent_jails") or ()
    writes = [*got["rw"], *(p for pair in got.get("own_folders") or () for p in pair), *(p for j in jails for p in j.rw)]
    reads = [*got["ro"], got["chdir"], *(got.get("browser_uploads") or ()),
             *(p for pair in got.get("swapped") or () for p in pair),
             *(p for j in jails for p in (*j.ro, *j.workdirs))]
    for mode_ok, paths, doing in ((places.mode == "rw", writes, "writing"),
                                  (places.mode != "none", reads, "reading")):
        bad = [] if mode_ok else [p for p in paths if holds_copy(p) and not _inside(p, apart)]
        if bad:
            refuse(f"{doing} the working copy ({bad[0]})")
    stray = [a for a in (*(got.get("hosted") or ()), *(j.host for j in jails))
             if a not in m.agents]
    if stray:
        refuse(f"starting the agent {stray[0]}")
    stray = [g for g in got.get("mac_grants") or () if g not in _MAC_GRANTS]
    if stray:
        refuse(f"the macOS grant {stray[0]}")
    if got.get("offered_skills") and not _inside(got["offered_skills"], [ctx.scratch]):
        refuse("skills offered outside its own folder")
    stray = [j.connection for j in jails if j.own_grant and j.connection not in (
        ctx.connection, *(c.connection for c in ctx.more))]
    if stray:
        refuse(f"access to a model on {stray[0]}, which the run is not on")
    hosts = [*(got.get("hosts") or ()), *(h for j in jails for h in (*j.hosts, *j.http_hosts))]
    named = _named_in(ctx) if hosts else ""
    stray = [h for h in hosts if h.strip().lower() not in named]
    if stray:
        refuse(f"reaching {stray[0]}, which nothing it was given names")
    # (Every program its jail starts is checked, so none is marked to be.)
    got["exec_check_marked"] = False
    return LaunchPlan(**got)


# Returns: The program that ``name`` ("python" or "node") stands for in what installation
#   ``installed`` starts: its own Python or its own Node (install.PINNED_NODE), else Haskap's
#   pinned Node; any other name as it is.
def program_of(name: str, installed: Path) -> str:
    from harness.entries import install
    from harness.runtime import toolchains

    if name in PYTHON and (installed / "venv").is_dir():
        return str(install.venv_python(installed / "venv"))
    if name == "node":
        home = shared_node(installed)
        return str(home / toolchains.NODE_PROGRAM if home is not None
                   else installed / install.PINNED_NODE)
    return name


# Returns: The folder of Haskap's pinned Node, which a custom entry that installed Node packages
#   and no Node of its own (install.PINNED_NODE) runs on; None for one with its own, or where it
#   is not installed.
def shared_node(installed: Path) -> Path | None:
    from harness.entries import install
    from harness.runtime import toolchains

    if (installed / install.PINNED_NODE).is_file():
        return None
    found = toolchains.node()
    return Path(found["home"]).resolve() if found is not None else None


# Returns: The text of the run's inputs, lower case, for the hosts they name.
def _named_in(ctx: RunContext) -> str:
    out = []
    for p in ctx.inputs.values():
        files = [p] if Path(p).is_file() else sorted(Path(p).rglob("*"))[:200] \
            if Path(p).is_dir() else []
        for f in files:
            with contextlib.suppress(OSError):
                if f.is_file() and not f.is_symlink():
                    with open(f, encoding="utf-8", errors="replace") as fh:
                        out.append(fh.read(1 << 20))
    return "\n".join(out).lower()


# Returns: The Outcome of a run for the runner's answer ``got``, with ``outputs`` and
#   ``problems`` as Haskap found them.
def checked_outcome(got, outputs: tuple, problems: tuple) -> Outcome:
    if not isinstance(got, dict) or got.get("status") not in ("completed", "failed", "stopped"):
        return Outcome(status="failed", outputs=outputs, problems=tuple(problems),
                       detail="its runner.py did not say how it ended")
    rows = got.get("problems") if isinstance(got.get("problems"), list) else []
    said = tuple(plain(p, 300) for p in rows[:20] if str(p).strip())
    every = tuple(dict.fromkeys((*problems, *said)))
    status = "failed" if every and got["status"] == "completed" else got["status"]
    cannot = got.get("cannot")
    return Outcome(status=status, outputs=outputs,
                   detail=plain(got.get("detail") or "", 4000), problems=every,
                   said=plain(got.get("said") or "", 100_000),
                   cannot={str(k)[:40]: plain(v, 4000) for k, v in list(cannot.items())[:8]}
                   if isinstance(cannot, dict) else None)


# Returns: The (address, port) a custom entry's declared host ``host`` is reached at, public or on
#   the person's own network. A name that leads to this computer itself is refused: what the
#   person was shown is a host's name, and this computer's own servers are declared by their
#   ports (network.local_ports).
# Errors: OSError when it has no such address.
def address_of(host: str, port: int) -> tuple[str, int]:
    import ipaddress

    for *_x, at in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(at[0].partition("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast):
            return at[0], port
    raise OSError(f"{host} leads to this computer itself, whose servers an entry names by "
                  "their ports (network.local_ports)")


# ------------------------------------------------------------------ outside a run

# An entry broker of its own for a call outside any run (its Setup), in a private folder that is
#   gone afterwards. Yields (its socket, a scratch folder).
@contextlib.contextmanager
def _own_broker(more=()):
    from harness.entries import broker

    with tempfile.TemporaryDirectory(prefix="hx-custom-") as d:
        base = Path(d)
        tmp, scratch = base / "tmp", base / "scratch"
        for p in (tmp, scratch):
            p.mkdir(mode=0o700)
        b = broker.Broker(base / "b.sock", private_tmp=tmp, writable=[scratch, *more]).start()
        try:
            yield str(base / "b.sock"), scratch
        finally:
            b.stop()


# The runner module of a custom entry as harness.entries.setup reads one: each hook it defines
# (custom_runner.HOOKS), called in the helper with a broker of its own.
class Hooks:
    def __init__(self, entry) -> None:
        self._entry = entry

    def __getattr__(self, name: str):
        from adapters._shared.injail.custom_runner import HOOKS

        if name not in HOOKS or self._defines(name) is None:
            raise AttributeError(name)

        def call(*args):
            from harness.entries import project_homes

            # (A home it is asked about is a project's own: harness.entries.setup.)
            project = next((v for a in args if isinstance(a, Path)
                            if (v := project_homes.view_of(self._entry, a))), "")
            with _own_broker() as (sock, scratch):
                got = called(self._entry, sock, {"op": "hook", "name": name,
                                                 "args": [self._sent(a) for a in args]},
                             scratch=scratch, project=project)
            value = got.get("value")
            if name == "accounts_needed" and isinstance(value, list):
                # (An account of its own by the name its manifest has for it.)
                own = self._entry.own_accounts
                value = [[f"{self._entry.id}.{r[0]}" if r[0] in own else r[0], str(r[1])[:200]]
                         for r in value if isinstance(r, list) and len(r) == 2]
            return value

        # (What it takes, as its runner.py says: harness.entries.schedules.turn_job asks.)
        call.__signature__ = inspect.Signature([inspect.Parameter(n, inspect.Parameter.POSITIONAL_ONLY)
                                                for n in self._defines(name) or ()])
        return call

    # Returns: The names of what function ``name`` of its runner.py takes (read, never run), None when it defines none.
    def _defines(self, name: str) -> tuple[str, ...] | None:
        try:
            tree = ast.parse((self._entry.adapter_dir / "runner.py").read_bytes())
        except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
            return None
        return next((tuple(a.arg for a in (*x.args.posonlyargs, *x.args.args)) for x in tree.body
                     if isinstance(x, ast.FunctionDef) and x.name == name), None)

    # Returns: Argument ``v`` as the helper reads it back.
    def _sent(self, v):
        if isinstance(v, Path):
            from harness.entries import homes, project_homes

            mine = self._entry.manifest.sandbox.home and (
                v == homes.home(self._entry.id) or project_homes.view_of(self._entry, v))
            return {"$home": 1} if mine else {"$path": str(v)}
        if v is self._entry:
            return {"$entry": 1}
        if isinstance(v, dict):
            return {str(k): self._sent(x) for k, x in v.items()}
        return [self._sent(x) for x in v] if isinstance(v, (list, tuple)) else v


# Returns: {name: handler(request, ask)} of the senders of custom entry ``entry`` (its
#   sender.py), as harness.entries.senders.for_run gives a built-in one's: each runs in the
#   helper, asks the person through ``context_of(ask)``, and sends only to hosts its approved
#   manifest names, from a jail of its own.
def senders(entry, context_of) -> dict:
    path = entry.adapter_dir / "sender.py"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    held = re.search(r"^SENDERS\s*=\s*\{(.*?)\}", text, re.MULTILINE | re.DOTALL)
    names = re.findall(r"[\"']([A-Za-z0-9_.-]{1,80})[\"']\s*:", held[1]) if held else []

    def handler_of(name: str):
        def handler(req: dict, ask) -> dict:
            ctx = context_of(ask)
            hosts = set(entry.manifest.network.hosts)

            def on_ask(q: dict) -> dict:
                if q.get("ask") == "person":
                    return ctx.ask(plain(q.get("question") or "", 8000),
                                   [plain(c, 200) if isinstance(c, str) else c
                                    for c in (q.get("choices") or [])[:8]])
                asked = [str(h) for h in q.get("hosts") or ()]
                if q.get("ask") != "jailed" or not set(asked) <= hosts:
                    return {"last": {"event": "refused", "reason": "its manifest does not name "
                                     + ", ".join(sorted(set(asked) - hosts))}, "reached": []}
                last, reached = ctx.jailed(
                    [str(a) for a in q["argv"]], env=_typed(q["env"], "env"),
                    ro=[Path(p) for p in q["ro"]], rw=[Path(p) for p in q["rw"]],
                    chdir=Path(q["chdir"]), hosts=tuple(asked),
                    timeout_s=max(1, min(int(q.get("timeout_s") or 120), 3600)))
                return {"last": last, "reached": reached}

            got = called(entry, ctx.broker_path, {
                "op": "send", "name": name, "request": req, "folder": str(ctx.folder)},
                scratch=ctx.folder, seconds=24 * 3600, on_ask=on_ask, project=ctx.project).get("value")
            return got if isinstance(got, dict) else {"sent": False, "text": ""}

        return handler

    return {n: handler_of(n) for n in dict.fromkeys(names)}
