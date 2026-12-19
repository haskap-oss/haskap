# harness/runtime/windows_launch.py
# Purpose: Haskap's trusted launcher of one catalog entry's jail on Windows, what bubblewrap is
#   on Linux and sandbox-exec on a Mac: run outside every sandbox as this user, it reads the
#   plan harness.runtime.windows_jail wrote, makes the launch's AppContainer, puts on the grants
#   the plan names, starts the way-out forwarder and then the program inside that container and
#   one job object, waits for the program, and exits with its code. Then (and on every way it
#   ends but a hard kill) it ends the whole job, takes its grants off and deletes the container.
#   A hard kill of this launcher closes its job handle, which ends every process of the jail
#   (kill on job close); what it had granted is in its ledger, which the next broker's sweep
#   undoes (windows_jail.sweep, ``undo_ledger``). For an entry that checks mail addresses itself
#   (plan forward "mail"), the forwarder also serves the jail's mail relay, which this launcher
#   tells, as its debugger, where each port-25 connection was made to
#   (harness.runtime.windows_mail_calls); so does one whose programs reach the public web
#   themselves (plan forward "web"), for their connections to ports 80 and 443. A launch that
#   serves ports of this computer's loopback on others of the container's own (plan "loopback":
#   a confirmed target app) has its programs' connections to those ports carried there by the
#   same debugger, so each reaches the target by its real address.
# Used by: harness.runtime.windows_jail (the command it builds), harness.entries.broker.
#
#   python -I windows_launch.py PLAN.json
#
# The program's environment: the plan's own, or, when the plan names a handle, the JSON object
# read from that inherited handle (written by the broker, harness.entries.broker._write_env), so
# no token is ever in this launcher's command line or start environment.

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    # Run as a script with -I: the checkout this file is in is the one imported (set before
    # the first import of it, so another checkout installed in the interpreter is not).
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from harness.runtime import file_lock

# What a launch whose jail could not be made exits with (as bubblewrap's own failures do,
# never the program's code).
SETUP_FAILED = 125
# How long the forwarder has to say it listens.
FORWARD_WAIT = 20.0


# Returns: The environment read as JSON from inherited OS handle ``handle`` (closed after).
# Errors: SystemExit when it is not an object of strings.
def read_env_handle(handle: int) -> dict[str, str]:
    import msvcrt

    fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY)
    chunks = []
    try:
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(fd)
    env = json.loads(b"".join(chunks) or b"{}")
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                            for k, v in env.items()):
        raise SystemExit("windows_launch: the environment given is not an object of strings")
    return env


# The launcher's record of what it changed, written before each change is made, so a launcher
# killed at any point leaves enough to undo it.
class Ledger:

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.data = {"pid": os.getpid(), "container": "", "grants": []}
        self._save()

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data), encoding="utf-8")
        file_lock.replace(tmp, self.path)

    def container(self, name: str) -> None:
        self.data["container"] = name
        self._save()

    # Records a grant about to be made, with what revoking it puts back (``before``:
    #   windows_sandbox.restore_point, "" for a grant that only adds an entry).
    def grant(self, path: str, sid: str, access: str, before: str = "") -> None:
        self.data["grants"].append([path, sid, access, before])
        self._save()

    def remove(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()


# Returns: Whether process ``pid`` is still running on this PC.
def _alive(pid: int) -> bool:
    from harness.runtime import windows_sandbox

    return windows_sandbox.process_alive(pid)


# Undoes what the ledger at ``path`` records: each grant taken off, the container deleted, the
# ledger removed. ``only_dead``: only when the launcher that wrote it is no longer running.
# Returns: Whether it was undone.
def undo_ledger(path: Path, *, only_dead: bool = False) -> bool:
    from harness.runtime import windows_sandbox

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    pid = int(data.get("pid") or 0)
    if only_dead and pid and _alive(pid):
        return False
    if data.get("grants"):
        with contextlib.suppress(Exception), windows_sandbox.one_change():
            for p, sid, access, before in reversed(data.get("grants") or []):
                with contextlib.suppress(Exception):
                    windows_sandbox.Grant(path=p, sid=sid, access=access, before=before).revoke()
    name = str(data.get("container") or "")
    if name:
        with contextlib.suppress(Exception):
            windows_sandbox.Container(name=name, sid="").delete()
    with contextlib.suppress(OSError):
        Path(path).unlink()
    return True


# Runs the plan at ``plan_path``. Returns: the program's exit code (SETUP_FAILED when the jail
#   could not be made: nothing of the entry ran).
def run(plan_path: Path) -> int:
    from harness.runtime import windows_private, windows_sandbox

    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    env = dict(plan.get("env") or {})
    if plan.get("env_handle") is not None:
        env = {**env, **read_env_handle(int(plan["env_handle"]))}
    elif plan.get("inherit_env"):
        # The environment this launcher was started with, the jail's own places over it, as
        # bubblewrap passes its caller's on (windows_jail.argv); for a confined command
        # (windows_jail.confine_argv, "allowed_env") only its allow-listed part, as confine.py
        # passes at its exec on Linux.
        from harness.runtime.windows_jail import _rewrite, with_helpers

        names = [tuple(a) for a in plan.get("aliases") or []]
        given = allowed_env(os.environ) if plan.get("allowed_env") else os.environ
        given = {k: _rewrite(v, names) for k, v in given.items()}
        env = with_helpers(merged_env(given, own_places_given(env, given, plan)))
    ledger = Ledger(Path(plan["ledger"]))
    container = None
    grants: list = []
    forwarder = None
    serving: list = []
    started = None
    guard = None
    desktop = None
    pipes = None
    terminal = None
    # Its mail relay, when its programs check mail addresses (the forwarder's --mail):
    # {"dns", "port", "tell"} once the forwarder is ready.
    mail: dict | None = None
    try:
        container = windows_sandbox.new_container(plan["name"])
        ledger.container(container.name)
        if plan.get("desktop"):
            # Its display: a desktop of its own that only its container may use
            # (windows_sandbox.new_desktop), gone with the launch.
            desktop = windows_sandbox.new_desktop(plan["name"], container.sid)
        # Every grant under one hold of the access-list lock (windows_sandbox.one_change,
        # re-entrant): taken once per launch rather than once per grant, a launch waits
        # its turn once behind the others starting at the same time, not at each grant.
        with windows_sandbox.one_change():
            public = set(plan.get("public") or ())
            for path, access in plan.get("grants") or []:
                if access == "read":
                    if path in public or any(os.path.isfile(os.path.join(path, n))
                                             for n in ("python.exe", "pyvenv.cfg")):
                        # An interpreter's folder, a Python environment's, or one the plan names as
                        # public, read-only code (windows_jail.public_code: an entry's finished
                        # installation, a pinned toolchain's folder, a pinned upstream source):
                        # every container may read it, set once, so no launch rewrites its
                        # thousands of files' access lists twice, at the grant and again at the
                        # revoke, holding every other launch's ACL lock meanwhile
                        # (windows_sandbox.share_with_containers).
                        windows_sandbox.share_with_containers(path)
                    if windows_sandbox.readable_by_every_container(path):
                        continue        # Program Files, Windows, a shared interpreter: nothing to add
                before = windows_sandbox.restore_point(path, access)
                ledger.grant(path, container.sid, access, before)
                try:
                    grants.append(windows_sandbox.grant(path, container.sid, access, before=before))
                except windows_sandbox.WindowsSandboxError as exc:
                    # A system folder (Program Files): its list is the administrator's to change,
                    # and it already lets every container read and run what it holds.
                    if exc.winerror == windows_sandbox.ERROR_ACCESS_DENIED and access in ("attrs", "list"):
                        continue        # a folder that is not this user's (C:\Users): left as it is
                    if not (access == "read" and exc.winerror == windows_sandbox.ERROR_ACCESS_DENIED
                            and windows_sandbox.readable_by_every_container(path)):
                        raise
        limits = windows_sandbox.Limits(**(plan.get("limits") or {}))
        # Windows names an AppContainer program's TMP and TEMP <LOCALAPPDATA>\Packages\<its
        # container>\AC\Temp, from the LOCALAPPDATA it is given (its own, inside the jail's
        # home), and makes no such folder there: a program writing a temporary file (SQLite,
        # Rust's temp_dir) fails. It is made here, where the program may write.
        _container_temp(env, container.name)
        job = "Local\\" + plan["name"]
        fwd = plan.get("forward")
        if fwd:
            # (Its relay serves its programs' own web connections too: fwd "web".)
            mail = {} if fwd.get("mail") or fwd.get("web") else None
            forwarder = _forwarder(plan, fwd, container, env, limits, job, mail=mail)
            if forwarder is None:
                print("haskap: the jail's way out did not start", file=sys.stderr)
                return SETUP_FAILED
        for one in plan.get("serves") or ():
            # A Unix socket of Haskap's served on the container's loopback (windows_jail
            # SERVE_MOUNT: the browser relay's), in the same job as the program.
            served = _forwarder(plan, one, container, env, limits, job)
            if served is None:
                print("haskap: a service of the jail did not start", file=sys.stderr)
                return SETUP_FAILED
            serving.append(served)
        check = plan.get("exec_check")
        if plan.get("pipe_names"):
            # Its programs' named pipes, by whatever name, are the container's own
            # (windows_sandbox.new_pipe_names), given to each process as it starts.
            pipes = windows_sandbox.new_pipe_names(container.sid)
        # A run's grant in its environment is kept from the commands its agent starts: each
        # process that holds it is closed to the others as it starts (windows_private).
        private = windows_private.holds_grant(env)
        # A launch whose programs list every folder above where they run (WinJail.lists_above)
        # lists those it may only look at as the same folders of its tree of the way down
        # (windows_ntdll_calls).
        tree = plan.get("way_down") or None
        # A launch whose programs check mail addresses has their calls for them carried to its
        # mail relay (harness.runtime.windows_mail_calls); one whose programs reach the public
        # web themselves, taking no proxy setting, has those calls carried there too; one that
        # serves ports of this computer's loopback on others has its programs' connections to
        # those carried to where it serves them.
        calls = None
        loopback = {int(p): int(q) for p, q in (plan.get("loopback") or {}).items()}
        if mail is not None or loopback:
            from harness.runtime import windows_mail_calls

            relay = mail or {"dns": "", "port": 0, "dns_port": 53, "tell": lambda line: None}
            calls = windows_mail_calls.MailCalls(dns=relay["dns"],
                                                 relay=(relay["dns"], relay["port"]),
                                                 gate=(fwd or {}).get("socket") or "",
                                                 tell=relay["tell"],
                                                 dns_port=relay["dns_port"],
                                                 mail=bool(mail is not None and fwd.get("mail")),
                                                 web=bool(mail is not None and fwd.get("web")),
                                                 loopback=loopback)
        if check or pipes or private or tree or calls:
            # Every program the jail starts is checked before it runs: this thread is the
            # debugger of the whole tree (harness.runtime.windows_exec_guard).
            from harness.runtime import windows_exec_guard, windows_ntdll_calls

            each = (lambda handle: pipes.give(handle, tree)) if pipes else \
                (lambda handle: windows_ntdll_calls.give(handle, tree=tree)) if tree else None
            sid = container.sid
            keep = (lambda handle: windows_private.keep(handle, sid)) if private else None
            guard = windows_exec_guard.WindowsExecGuard.from_plan(
                check, trusted=[plan["argv"]], each=each, keep=keep, calls=calls) if check \
                else windows_exec_guard.WindowsExecGuard.unchecked(each, keep, calls=calls)
            name, value = windows_exec_guard.NO_DEBUG_HEAP
            env = {**env, name: value}
        if plan.get("terminal"):
            # Its terminal: this launcher's input typed into it, what it prints passed on.
            from harness.runtime import windows_terminal

            terminal = windows_terminal.Terminal()
        started = windows_sandbox.start(plan["argv"], container=container, cwd=plan["cwd"],
                                        env=env, limits=limits, job_name=job,
                                        debug=guard is not None,
                                        desktop=desktop.path if desktop else "",
                                        internet="internet" in (plan.get("capabilities") or ()),
                                        console=terminal.handle if terminal else None,
                                        inherit=tuple(int(h) for h in plan.get("inherit") or ()))
        listed = _list_preview_ports(plan.get("preview"), started, (forwarder, *serving))
        try:
            if guard is not None:
                code = guard.run(started, exempt=[p for s in (forwarder, *serving) if s
                                                  for p in s.pids()])
            else:
                code = started.wait()
        finally:
            listed.set()
        return int(code if code is not None else 1)
    except Exception as exc:  # noqa: BLE001 - nothing of the entry runs on a failed setup
        print(f"haskap: the Windows sandbox could not be made: {exc}", file=sys.stderr)
        return SETUP_FAILED
    finally:
        if guard is not None:
            with contextlib.suppress(Exception):
                guard.close()
        for s in (started, forwarder, *serving):
            if s is not None:
                with contextlib.suppress(Exception):
                    s.kill()
                with contextlib.suppress(Exception):
                    s.close()
        if terminal is not None:
            terminal.close()
        if mail and mail.get("fd") is not None:
            with contextlib.suppress(OSError):
                os.close(mail["fd"])
        if desktop is not None:
            desktop.close()
        if pipes is not None:
            pipes.close()
        if grants:
            # (All of them under one hold of the lock, as they were made.)
            with contextlib.suppress(Exception), windows_sandbox.one_change():
                for g in reversed(grants):
                    with contextlib.suppress(Exception):
                        g.revoke()
        if container is not None:
            with contextlib.suppress(Exception):
                container.delete()
        ledger.remove()


# Makes the folder Windows names as the TMP and TEMP of a program of container ``name`` given
#   the environment ``env`` (its LOCALAPPDATA's Packages\<name>\AC\Temp), when that
#   LOCALAPPDATA is there. Errors: OSError when it cannot be made.
def _container_temp(env: dict[str, str], name: str) -> None:
    local = next((v for k, v in env.items() if k.upper() == "LOCALAPPDATA"), "")
    if local and os.path.isdir(local):
        os.makedirs(os.path.join(local, "Packages", name, "AC", "Temp"), exist_ok=True)


# Returns: What of ``env`` a confined command is given (harness.runtime.confine's
#   untrusted_environment, and its WINDOWS_PASSED_ENV): never a token the harness was started
#   with under a name it does not know.
def allowed_env(env) -> dict[str, str]:
    from harness.runtime.confine import WINDOWS_PASSED_ENV, untrusted_environment

    return merged_env({k: v for k, v in env.items() if k.upper() in WINDOWS_PASSED_ENV},
                      untrusted_environment(env))


# Returns: ``env`` (a plan's) without each of the jail's own places it names only because the
#   plan named none (plan "own_places": its home, application data and temporary folders) where
#   ``given`` (the environment the launcher passes on) names one inside a folder the plan grants
#   write: a run's home the broker named (HOME, its APPDATA under it) is kept, as bubblewrap keeps
#   its caller's $HOME; one the jail cannot write (the person's own home) is still replaced.
def own_places_given(env: dict[str, str], given: dict[str, str],
                     plan: dict) -> dict[str, str]:
    from harness.runtime.windows_jail import _within

    writable = [p for p, access in plan.get("grants") or [] if access == "write"]
    upper = {k.upper(): v for k, v in given.items()}
    keep = {k.upper() for k in plan.get("own_places") or ()
            if upper.get(k.upper()) and any(_within(upper[k.upper()], w) for w in writable)}
    return {k: v for k, v in env.items() if k.upper() not in keep}


# Returns: ``base`` with ``over``'s variables in place of its own, names compared as Windows
#   compares them (without case), so a variable is never given twice ("TEMP" and "Temp").
def merged_env(base: dict[str, str], over: dict[str, str]) -> dict[str, str]:
    out = {k.upper(): (k, v) for k, v in base.items()}
    out.update({k.upper(): (k, v) for k, v in over.items()})
    return dict(out.values())


# Lists the loopback ports the programs of ``started``'s job listen on in the preview folder
# ``preview["dir"]`` (its ports.json, as the preview bridge writes it on Linux, those in
# ``preview["exclude"]`` left out) every second, on a thread, until the returned event is set:
# an AppContainer may not read Windows' table of listeners, and this launcher, outside it, may.
# Those of Haskap's own processes in the job, ``own`` (its way out, whose port the jail picks
# here, and the services it serves), are no page and are left out too. The bridge in the jail
# serves them (adapters/_shared/injail/preview_bridge.py, whose write_ports this is). Nothing
# for no preview.
def _list_preview_ports(preview, started, own=()):
    import importlib.util
    import threading

    done = threading.Event()
    if not preview:
        return done
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "..", "..", "adapters", "_shared", "injail", "preview_bridge.py")
    spec = importlib.util.spec_from_file_location("haskap_preview_bridge",
                                                  os.path.normpath(path))
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    exclude = {int(p) for p in preview.get("exclude") or ()}
    # (Each its own process, in the program's job: that job's processes are all of theirs too.)
    mine = {s.pid for s in own if s}

    def ports():
        try:
            return bridge._windows_listening(exclude, set(started.pids()) - mine)
        except OSError:
            return []

    threading.Thread(target=bridge.write_ports,
                     args=(preview["dir"], ports, lambda: not done.is_set()),
                     daemon=True).start()
    return done


# Returns: The forwarder ``fwd`` of ``plan`` (its "forward", the way out, or one of its "serves")
#   started in ``container`` in the launch's job ``job`` once it says it listens, or None when it
#   does not say so in time (FORWARD_WAIT).
def _forwarder(plan: dict, fwd: dict, container, env: dict[str, str], limits, job: str,
               mail: dict | None = None):
    import msvcrt

    from harness.runtime import windows_sandbox

    r, w = os.pipe()
    more = ["--intercept", fwd["intercept"]] if fwd.get("intercept") else []
    # Its mail relay (windows_forward --mail): told by its standard input, a pipe this launcher
    # keeps the other end of (mail "fd", closed when the launch ends).
    told = os.pipe() if mail is not None else None
    try:
        started = windows_sandbox.start(
            [plan.get("relay_python") or plan["python"], "-I", fwd["script"], str(fwd["port"]), fwd["socket"], *more,
             *(("--mail",) if told else ())],
            container=container, cwd=os.path.dirname(fwd["script"]),
            env=_base_env(env), limits=limits, job_name=job, stdout=msvcrt.get_osfhandle(w),
            stdin=msvcrt.get_osfhandle(told[0]) if told else None)
    except BaseException:
        if told:
            for fd in told:
                os.close(fd)
        raise
    finally:
        os.close(w)
    if told:
        os.close(told[0])
        mail["fd"] = told[1]
    said = _ready(r, FORWARD_WAIT)
    if not said or (mail is not None and not _relay_said(said, mail)):
        started.close()
        return None
    return started


# Returns: Whether the forwarder's "ready" line ``said`` names where its mail relay is
#   ("ready ADDRESS PORT DNSPORT"), which is then put in ``mail`` ("dns", "port", "dns_port"
#   (its DNS server's UDP port), and "tell", which writes a line to the relay's standard input).
def _relay_said(said: bytes, mail: dict) -> bool:
    parts = said.decode("ascii", "replace").split()
    if len(parts) != 4 or not (parts[2].isdigit() and parts[3].isdigit()):
        return False
    fd = mail["fd"]

    def tell(line: str) -> None:
        os.write(fd, line.encode("ascii"))

    mail.update(dns=parts[1], port=int(parts[2]), dns_port=int(parts[3]), tell=tell)
    return True


# Returns: The environment the forwarder starts with: only what Windows needs to start a
#   program (never a token: the program's own environment is not given to it).
def _base_env(env: dict[str, str]) -> dict[str, str]:
    keep = ("SystemRoot", "windir", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA")
    return {k: env[k] for k in keep if k in env}


# Returns: The line the forwarder wrote to pipe ``fd`` within ``timeout`` seconds when it says
#   "ready" (with where its mail relay is, for one that serves it), else b"".
def _ready(fd: int, timeout: float) -> bytes:
    import threading

    got: list[bytes] = []

    def read() -> None:
        line = b""
        with contextlib.suppress(OSError):
            while not line.endswith(b"\n") and len(line) < 128:
                more = os.read(fd, 128 - len(line))
                if not more:
                    break
                line += more
        got.append(line)

    t = threading.Thread(target=read, daemon=True)
    t.start()
    end = time.monotonic() + timeout
    while t.is_alive() and time.monotonic() < end:
        t.join(0.05)
    with contextlib.suppress(OSError):
        os.close(fd)
    return got[0].strip() if got and got[0].startswith(b"ready") else b""


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: windows_launch.py PLAN.json", file=sys.stderr)
        return 2
    return run(Path(argv[0]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
