# harness/custom_entries/confined.py
# Purpose: A custom entry's runner, called in a sandboxed helper, with everything it answers
#   checked before Haskap uses it.
# Used by: harness.entries.run (load_runner's stand-in for a custom entry), harness
#   .custom_entries.checking.
#
# A runner says how its program is started (LaunchPlan) and how its run ended (Outcome). For a
# custom entry that is somebody else's word, so:
# * it is called in a jail of its own by the run's own entry broker, with no network at all, its
#   own folder, its installation and the run's places read-only, and only the run's scratch
#   writable (adapters/_shared/injail/custom_runner.py);
# * it says which program is started, with which arguments and variables. What the program may
#   read and write is Haskap's own list, from the manifest the person approved: a plan that
#   names any other place, network, socket or option is refused, never trimmed;
# * its outputs are the ones Haskap collected and checked itself.
# When the helper cannot be started in its sandbox, the run does not start.

from __future__ import annotations

import base64
import json
import os
import re
import socket
import threading
import unicodedata
from functools import cache
from pathlib import Path

from harness.custom_entries.manifest import env_refused
from harness.custom_entries.refusals import CustomRefused
from harness.entries.contract import LaunchPlan, Outcome, RunContext

# How long one call may take, and the most it may answer.
CALL_S = 60
MAX_ANSWER = 1 << 20
MAX_ARGS, MAX_ARG, MAX_ENV, MAX_ENV_BYTES = 256, 32 << 10, 64, 64 << 10
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
# What stands for the entry's own Python in a plan's command.
PYTHON = ("python", "python3")


# Returns: The sources of the modules a runner may import, as they are in this Haskap.
@cache
def _sources() -> dict[str, str]:
    from harness.entries import contract
    from harness.paths import harness_root

    return {"contract": Path(contract.__file__).read_text(encoding="utf-8"),
            "model_env": (harness_root() / "adapters" / "_shared" / "model_env.py").read_text(
                encoding="utf-8")}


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


# The places of one run of a custom entry: what its program may read and write, from its approved
# manifest alone.
class Places:
    def __init__(self, ctx: RunContext) -> None:
        from harness.entries import install
        from harness.entries.manifest import workspace_of

        mode = workspace_of(ctx.entry.manifest, ctx.entry_point)
        interpreter = install.interpreter_root(ctx.install_dir)
        self.ro = [ctx.entry.source_dir, ctx.entry.adapter_dir, ctx.install_dir,
                   *([interpreter] if interpreter is not None else []),
                   *(Path(p) for p in ctx.inputs.values() if p is not None),
                   *([ctx.workspace] if mode == "ro" else [])]
        self.rw = [ctx.outputs_dir, ctx.scratch, *([ctx.workspace] if mode == "rw" else [])]
        self.start = ctx.workspace if mode != "none" else ctx.scratch


# A custom entry's runner, as harness.entries.run uses any runner. ``broker_path`` and ``tmp``
# are the run's entry broker's socket and private folder.
class ConfinedRunner:
    def __init__(self, entry, broker_path: str, tmp: Path) -> None:
        self.entry, self.broker_path, self.tmp = entry, str(broker_path), Path(tmp)

    # Returns: The checked plan for ``ctx``: the runner's command and variables, with the places
    #   its manifest gives it.
    # Errors: CustomRefused when the helper could not run it, or its answer asks for more than
    #   the manifest gives.
    def prepare(self, ctx: RunContext) -> LaunchPlan:
        got = self._call("prepare", ctx, {})
        return checked_plan(got.get("plan"), ctx)

    # Returns: How the run ended by the runner's reading of its exit code: its outputs are those
    #   Haskap collected, and a run with a problem never counts as completed.
    def interpret(self, ctx: RunContext, returncode: int, outputs: tuple, problems: tuple
                  ) -> Outcome:
        try:
            got = self._call("interpret", ctx, {
                "returncode": int(returncode), "problems": [str(p) for p in problems],
                "outputs": [{"name": o.name, "kind": o.kind, "path": str(o.path),
                             "sha256": o.sha256} for o in outputs]})
            return checked_outcome(got.get("outcome"), outputs, problems)
        except CustomRefused as exc:
            return Outcome(status="failed", outputs=outputs, detail=str(exc),
                           problems=tuple(problems))

    # Calls ``op`` of the runner in the helper. Returns: its answer (a mapping).
    # Errors: CustomRefused.
    def _call(self, op: str, ctx: RunContext, more: dict) -> dict:
        from harness.entries import broker
        from harness.paths import harness_root

        helper = harness_root() / "adapters" / "_shared" / "injail" / "custom_runner.py"
        places = Places(ctx)
        readable = [helper.parent, *places.ro]
        if op == "prepare":
            writable = [ctx.scratch]
            readable += [ctx.workspace] if ctx.workspace in places.rw else []
        else:
            writable = []
            readable += places.rw
        request = {"op": op, "sources": _sources(), "runner": str(ctx.entry.adapter_dir
                                                                  / "runner.py"),
                   "ctx": _plain_context(ctx), **more}
        out, err, code = run_jailed(
            self.entry, self.broker_path, [broker._system_python(), "-I", "-B", str(helper)],
            env={"PATH": "/usr/bin:/bin", "HOME": str(ctx.scratch), "LANG": "C.UTF-8",
                 "PYTHONIOENCODING": "utf-8"},
            ro=readable, rw=writable, chdir=ctx.entry.adapter_dir,
            given=json.dumps(request).encode())
        name = self.entry.manifest.name
        try:
            got = json.loads(out)
        except (ValueError, RecursionError):
            got = None
        if code != 0 or not isinstance(got, dict):
            raise CustomRefused("{name} could not be run in its sandbox: {why}",
                                name=name, why=plain(err.strip()[-400:] or f"exit {code}", 400))
        for key in ("refused", "broken"):
            if key in got:
                raise CustomRefused("{name}'s runner.py says: {why}", name=name,
                                    why=plain(got[key], 600))
        return got


# Runs ``argv`` in a jail of entry ``entry``'s through the run's entry broker, with no network at
#   all: ``ro`` and ``rw`` are what it sees, ``given`` its stdin.
# Returns: (its stdout, the end of its stderr, its exit code).
# Errors: CustomRefused when its jail did not start, or it wrote too much or took too long.
def run_jailed(entry, broker_path: str, argv: list[str], *, env: dict[str, str], ro: list,
               rw: list, chdir: Path, given: bytes = b"", seconds: int = CALL_S
               ) -> tuple[str, str, int]:
    from harness.runtime import winsock_unix

    launch = {"op": "launch", "entry": entry.id, "sender": True, "no_way_out": True,
              "stream": True, "proxy_socket": "",
              "plan": {"argv": [str(a) for a in argv], "env": env, "chdir": str(chdir),
                       "ro": list(dict.fromkeys(str(p) for p in ro if Path(p).exists())),
                       "rw": [str(p) for p in rw], "hidden": [], "sealed": []}}
    out, err = bytearray(), bytearray()
    why = "the entry broker did not answer"
    try:
        with winsock_unix.unix_connect(broker_path) as s:
            late = threading.Timer(seconds, lambda: _hang_up(s))
            late.daemon = True
            late.start()
            try:
                f = s.makefile("rwb", buffering=0)

                def send(obj: dict) -> None:
                    f.write(json.dumps(obj).encode() + b"\n")

                send(launch)
                for line in iter(f.readline, b""):
                    msg = json.loads(line)
                    event = msg.get("event")
                    if event == "refused":
                        why = str(msg.get("reason") or "")
                        break
                    if event == "started":
                        for i in range(0, len(given), 1 << 16):
                            send({"op": "stdin", "data": base64.b64encode(
                                given[i:i + (1 << 16)]).decode("ascii")})
                        send({"op": "stdin_eof"})
                    elif event == "out":
                        got = base64.b64decode(str(msg.get("data") or ""))
                        if msg.get("fd") == 1:
                            out += got
                        else:
                            err = (err + got)[-4000:]
                        if len(out) > MAX_ANSWER:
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
                        name=entry.manifest.name, why=plain(why, 400))


# Ends connection ``s`` (which ends the jail at its other end).
def _hang_up(s) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


# Returns: ``ctx`` as plain data for the helper: no path beyond the run's own places, and of its
#   entry only what its manifest says.
def _plain_context(ctx: RunContext) -> dict:
    m = ctx.entry.manifest
    return {
        "entry": {"id": ctx.entry.id, "adapter_dir": str(ctx.entry.adapter_dir),
                  "source_dir": str(ctx.entry.source_dir),
                  "manifest": m.model_dump(mode="json", include={
                      "id", "name", "models", "network", "sandbox", "compute", "limits"})},
        "entry_point": ctx.entry_point.model_dump(mode="json"),
        "install_dir": str(ctx.install_dir), "workspace": str(ctx.workspace),
        "outputs_dir": str(ctx.outputs_dir), "scratch": str(ctx.scratch),
        "inputs": {k: str(v) for k, v in ctx.inputs.items() if v is not None},
        "connection": ctx.connection, "model": ctx.model, "proxy_port": ctx.proxy_port,
        "proxy_token": ctx.proxy_token, "request_limit": ctx.request_limit,
        "as_check": bool(ctx.as_check)}


# Returns: The LaunchPlan Haskap starts for the runner's answer ``plan``: its command and
#   variables, each checked, with exactly the places the approved manifest gives.
# Errors: CustomRefused for anything beyond them.
def checked_plan(plan, ctx: RunContext) -> LaunchPlan:
    name = ctx.entry.manifest.name

    def refuse(why: str):
        raise CustomRefused("{name}'s runner.py asks for more than it was approved for: {why}",
                            name=name, why=plain(why, 300))

    if not isinstance(plan, dict) or not isinstance(plan.get("argv"), list) \
            or not isinstance(plan.get("env"), dict):
        refuse("its plan is not one")
    if plan.get("extra"):
        refuse("its plan sets " + ", ".join(str(x)[:40] for x in plan["extra"][:8]))
    places = Places(ctx)
    given = [*places.ro, *places.rw]
    for key, allowed in (("ro", given), ("rw", places.rw)):
        for p in plan.get(key) or []:
            if not isinstance(p, str) or not os.path.isabs(p) or not _inside(p, allowed):
                refuse(f"{'reading' if key == 'ro' else 'writing'} {p}")
    argv = [str(a) for a in plan["argv"]]
    if not argv or len(argv) > MAX_ARGS or any("\0" in a or len(a) > MAX_ARG for a in argv):
        refuse("its command is empty or far too long")
    if argv[0] in PYTHON:
        from harness.entries import install

        argv[0] = str(install.venv_python(ctx.install_dir / "venv"))
    elif not os.path.isabs(argv[0]) or not (
            _inside(Path(argv[0]).parent, given) or _system_program(argv[0])):
        refuse(f"starting {argv[0]}")
    chdir = str(plan.get("chdir") or places.start)
    if not os.path.isabs(chdir) or not _inside(chdir, given):
        refuse(f"working in {chdir}")
    return LaunchPlan(argv=tuple(argv), env=_checked_env(plan["env"], ctx, given, refuse),
                      chdir=Path(chdir), ro=tuple(dict.fromkeys(places.ro)),
                      rw=tuple(dict.fromkeys(places.rw)))


# Returns: Whether ``program`` is one of the system's own programs (/usr/bin, /bin).
def _system_program(program: str) -> bool:
    from harness.entries import broker

    return Path(program).parent in broker.SYSTEM_BIN


# Returns: The environment of the entry's program: the runner's variables ``env``, each allowed,
#   with Haskap's own for its home and its one way out.
def _checked_env(env: dict, ctx: RunContext, given: list, refuse) -> dict[str, str]:
    rows = {str(k): str(v) for k, v in env.items()}
    if len(rows) > MAX_ENV or sum(len(k) + len(v) for k, v in rows.items()) > MAX_ENV_BYTES:
        refuse("its environment is far too large")
    for k, v in rows.items():
        if not _ENV_NAME.match(k) or env_refused(k) or "\0" in v:
            refuse(f"setting the variable {k}")
        if k in ("PATH", "PYTHONPATH") and any(
                p and not (_inside(p, given) or _system_program(p + "/x"))
                for p in v.split(os.pathsep)):
            refuse(f"{k} with a folder it was not given")
        if k in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME") \
                and not _inside(v, given):
            refuse(f"{k} in a folder it was not given")
    out = {"HOME": str(ctx.scratch), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", **rows}
    if ctx.entry.manifest.network.hosts:
        # Its declared hosts, through the run's one way out, which lets no other through.
        way = f"http://127.0.0.1:{ctx.proxy_port}"
        out |= {"HTTPS_PROXY": way, "https_proxy": way, "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost"}
    return out


# Returns: The Outcome of a run for the runner's answer ``got``, with ``outputs`` and
#   ``problems`` as Haskap found them.
def checked_outcome(got, outputs: tuple, problems: tuple) -> Outcome:
    if not isinstance(got, dict) or got.get("status") not in ("completed", "failed"):
        return Outcome(status="failed", outputs=outputs, problems=tuple(problems),
                       detail="its runner.py did not say how it ended")
    said = tuple(plain(p, 300) for p in (got.get("problems") or [])[:10] if str(p).strip())
    every = tuple(dict.fromkeys((*problems, *said)))
    return Outcome(status="failed" if every else got["status"], outputs=outputs,
                   detail=plain(got.get("detail") or "", 2000), problems=every,
                   said=plain(got.get("said") or "", 20_000))


# Returns: The address a custom entry's declared host ``host`` is reached at: a public one only,
#   so a name whose owner points it at this computer or its network leads nowhere.
# Errors: OSError when it has none.
def public_address(host: str, port: int) -> tuple[str, int]:
    from harness.paths import local_only
    from harness.runtime import browser_gate

    found, why = browser_gate.vetted(host, port, local=local_only())
    if not found:
        raise OSError(why or "no public address")
    return found[0][1][0], port

