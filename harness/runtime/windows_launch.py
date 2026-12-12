# harness/runtime/windows_launch.py
# Purpose: Haskap's trusted launcher of one catalog entry's jail on Windows, what bubblewrap is
#   on Linux and sandbox-exec on a Mac: run outside every sandbox as this user, it reads the
#   plan harness.runtime.windows_jail wrote, makes the launch's AppContainer, puts on the grants
#   the plan names, starts the way-out forwarder and then the program inside that container and
#   one job object, waits for the program, and exits with its code. Then (and on every way it
#   ends but a hard kill) it ends the whole job, takes its grants off and deletes the container.
#   A hard kill of this launcher closes its job handle, which ends every process of the jail
#   (kill on job close); what it had granted is in its ledger, which the next broker's sweep
#   undoes (windows_jail.sweep, ``undo_ledger``).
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

from harness.runtime import file_lock

if __name__ == "__main__":
    # Run as a script with -I: the checkout this file is in is the one imported.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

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
    from harness.runtime import windows_sandbox

    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    env = dict(plan.get("env") or {})
    if plan.get("env_handle") is not None:
        env = {**env, **read_env_handle(int(plan["env_handle"]))}
    elif plan.get("inherit_env"):
        # A confined command (windows_jail.confine_argv): the environment this launcher was
        # started with, the jail's own places over it.
        from harness.runtime.windows_jail import _rewrite

        names = [tuple(a) for a in plan.get("aliases") or []]
        env = merged_env({k: _rewrite(v, names) for k, v in os.environ.items()}, env)
    ledger = Ledger(Path(plan["ledger"]))
    container = None
    grants: list = []
    forwarder = None
    started = None
    try:
        container = windows_sandbox.new_container(plan["name"])
        ledger.container(container.name)
        for path, access in plan.get("grants") or []:
            if access == "read":
                if any(os.path.isfile(os.path.join(path, n)) for n in ("python.exe", "pyvenv.cfg")):
                    # An interpreter's folder or a Python environment's (public, read-only code
                    # every jail reads): every container may read it, set once, so no launch
                    # rewrites its thousands of files' access lists twice, at the grant and
                    # again at the revoke (windows_sandbox.share_with_containers).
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
                if exc.winerror == windows_sandbox.ERROR_ACCESS_DENIED and access == "attrs":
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
            r, w = os.pipe()
            import msvcrt

            forwarder = windows_sandbox.start(
                [plan["python"], "-I", fwd["script"], str(fwd["port"]), fwd["socket"]],
                container=container, cwd=os.path.dirname(fwd["script"]),
                env=_base_env(env), limits=limits, job_name=job,
                stdout=msvcrt.get_osfhandle(w))
            os.close(w)
            if not _ready(r, FORWARD_WAIT):
                print("haskap: the jail's way out did not start", file=sys.stderr)
                return SETUP_FAILED
        started = windows_sandbox.start(plan["argv"], container=container, cwd=plan["cwd"],
                                        env=env, limits=limits, job_name=job)
        code = started.wait()
        return int(code if code is not None else 1)
    except Exception as exc:  # noqa: BLE001 - nothing of the entry runs on a failed setup
        print(f"haskap: the Windows sandbox could not be made: {exc}", file=sys.stderr)
        return SETUP_FAILED
    finally:
        for s in (started, forwarder):
            if s is not None:
                with contextlib.suppress(Exception):
                    s.kill()
                with contextlib.suppress(Exception):
                    s.close()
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


# Returns: ``base`` with ``over``'s variables in place of its own, names compared as Windows
#   compares them (without case), so a variable is never given twice ("TEMP" and "Temp").
def merged_env(base: dict[str, str], over: dict[str, str]) -> dict[str, str]:
    out = {k.upper(): (k, v) for k, v in base.items()}
    out.update({k.upper(): (k, v) for k, v in over.items()})
    return dict(out.values())


# Returns: The environment the forwarder starts with: only what Windows needs to start a
#   program (never a token: the program's own environment is not given to it).
def _base_env(env: dict[str, str]) -> dict[str, str]:
    keep = ("SystemRoot", "windir", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA")
    return {k: env[k] for k in keep if k in env}


# Returns: Whether the forwarder wrote "ready" to pipe ``fd`` within ``timeout`` seconds.
def _ready(fd: int, timeout: float) -> bool:
    import threading

    got: list[bytes] = []

    def read() -> None:
        with contextlib.suppress(OSError):
            got.append(os.read(fd, 16))

    t = threading.Thread(target=read, daemon=True)
    t.start()
    end = time.monotonic() + timeout
    while t.is_alive() and time.monotonic() < end:
        t.join(0.05)
    with contextlib.suppress(OSError):
        os.close(fd)
    return bool(got) and got[0].startswith(b"ready")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: windows_launch.py PLAN.json", file=sys.stderr)
        return 2
    return run(Path(argv[0]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
