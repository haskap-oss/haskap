# harness/compute/ssh_remote.py
# Purpose: Executes a declared measurement on a machine reached by SSH alone, without Incus
#   (harness.machines.ssh_machine), as harness.compute.remote does in an Incus instance: the
#   same limits and the same isolation, the machine's own bubblewrap sandbox in place of the
#   instance:
#   * the command runs in the step user's bubblewrap jail there (the same code that builds a
#     step's jail: harness.entries.remote), with no network of its own (--unshare-net) and no
#     way out, the host's system places read-only, and only its own workspace, outputs and
#     logs writable (shipped for the run, never a pinned tree, the logs and outputs brought
#     back, the workspace dropped);
#   * the jail is held to the measurement's memory in a systemd user scope there (MemoryMax, no
#     swap), and the command to its CPU seconds and wall seconds by the same ulimit and timeout
#     as in an instance (exit 152 and 124 mean the same); the scope's own cgroup says the peak
#     memory it used and whether the kernel killed a process for going over (outcome "memory");
#   * what is different, said here: its stdout and stderr go to files of the run's logs place
#     (kept whole, to LOG_MAX); a measurement that wrote to its workspace has it dropped, as the
#     instance's is; what comes back is checked as the step's places are (no links out) and
#     again as a local measurement's outputs are (plain files only).
#   Nothing is run outside the sandbox: a machine whose sandbox or memory scope does not work is
#   refused with why (harness.machines.ssh_machine.problem) before anything is shipped.
# Used by: harness.compute.execution, tests/compute.

from __future__ import annotations

import contextlib
import shlex
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from . import local
from .models import Limits, Measurement
from .remote import RemoteExecutionError

# What a log is read up to (more is cut, said at its end).
LOG_MAX = 4 * 1024 * 1024
# Seconds beyond the measurement's wall limit before its run there is stopped from here.
GRACE = 30


# Returns: Whether machine ``name`` is one reached by SSH alone (a measurement on it runs in
#   its sandbox, not in an Incus instance); False for any other and for an unknown name.
def is_ssh_only(name: str) -> bool:
    from harness.machines import placement, registry

    try:
        return placement.target(name).ssh_only
    except registry.MachineError:
        return False


# Returns: What a measurement runs as in the jail: ulimits and ``timeout`` as in an instance
#   (harness.compute.remote.run), its streams to files of the logs place.
def _command(measurement: Measurement, limits: Limits, logs: str) -> list[str]:
    script = (f"ulimit -v {int(limits.mem_mb) * 1024} && ulimit -t {int(limits.cpu_s)} && "
              f"exec timeout -k 5 {int(limits.timeout_s)} \"$@\" "
              f">{shlex.quote(logs + '/stdout')} 2>{shlex.quote(logs + '/stderr')}")
    return ["/bin/sh", "-c", script, "haskap-measure", *measurement.argv]


# Returns: harness.entries.remote.Launch for ``measurement`` staged under ``root`` (workspace,
#   out and logs, made here).
def _launch(measurement: Measurement, limits: Limits, root: Path, run_id: str,
            execution_id: str):
    from harness.entries import remote
    from harness.runtime import jail

    workspace, out, logs = root / "workspace", root / "out", root / "logs"
    for d in (out, logs):
        d.mkdir(parents=True)
    local.stage_inputs(measurement, workspace)
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/tmp/home",
           "TMPDIR": "/tmp", "HASKAP_OUT": str(out), "HASKAP_RUN_ID": run_id,
           "HASKAP_EXECUTION_ID": execution_id, "HASKAP_WORKSPACE": str(workspace)}
    spec = jail.JailSpec(
        chdir=workspace,
        mounts=(("--unshare-net",), ("--dir", "/tmp/home"),
                ("--bind", str(workspace), str(workspace)),
                ("--bind", str(out), str(out)), ("--bind", str(logs), str(logs))))
    return remote.Launch(entry_name="the measurement", spec=spec,
                         argv=_command(measurement, limits, str(logs)), env=env,
                         writable=[workspace, out, logs], memory_mb=int(limits.mem_mb))


def _log(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    text = data[:LOG_MAX].decode("utf-8", "replace")
    return text + ("\n[cut: the log was longer]" if len(data) > LOG_MAX else "")


# Runs ``measurement`` on ``machine`` (harness.entries.remote.Machine) in its sandbox, held to
# ``limits``.
# Returns: The same outcome as harness.compute.remote.run, with "memory" ({"limit_mb",
#   "peak_mb", "oom"}) when the machine's scope was read.
# Errors: RemoteExecutionError with the reason in plain words when it was refused or could not
#   run there.
def run_on(machine, measurement: Measurement, limits: Limits, *, output_dir: Path,
           run_id: str, execution_id: str, refit=None) -> dict[str, Any]:
    from harness.entries import remote

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="haskap-compute-") as temporary:
        root = Path(temporary)
        try:
            launch = _launch(measurement, limits, root, run_id, execution_id)
        except ValueError as exc:
            raise RemoteExecutionError(str(exc)) from None
        if refit is not None and (why := refit(launch)):
            raise RemoteExecutionError(why)
        events: list[dict] = []
        done = threading.Event()

        def send(event: dict) -> None:
            events.append(event)
            if event.get("event") == "exited":
                done.set()

        def ops():
            # Stopped from here when the machine does not end it in time.
            if not done.wait(limits.timeout_s + GRACE):
                yield "stop"

        try:
            remote.run(machine, launch, send, ops())
        except remote.RemoteRefused as exc:
            raise RemoteExecutionError(str(exc)) from None
        exited = next((e for e in events if e.get("event") == "exited"), None)
        if exited is None:
            raise RemoteExecutionError("The measurement on the machine did not complete.")
        code = int(exited.get("returncode", -1))
        logs = root / "logs"
        stdout = _log(logs / "stdout")
        stderr = _log(logs / "stderr") if (logs / "stderr").exists() \
            else str(exited.get("output") or "")
        outputs = local.copy_outputs(measurement, root / "out", output_dir)
        outcome = {"exit_code": code, "stdout": stdout, "stderr": stderr,
                   "seconds": round(time.monotonic() - started, 4),
                   "timed_out": code == 124, "cpu_limit_exceeded": code == 152,
                   "outputs": outputs}
        seen = exited.get("memory") or next(
            (e["memory"] for e in events if e.get("memory")), None)
        if seen:
            outcome["memory"] = {k: seen[k] for k in ("limit_mb", "peak_mb", "oom") if k in seen}
        return outcome


# Runs ``measurement`` on machine ``name`` (reached by SSH alone) in its sandbox there.
# Returns: As run_on.
# Errors: RemoteExecutionError as run_on's; also when the machine did not fit, is not ready or
#   its VM cannot be started.
def run(name: str, measurement: Measurement, limits: Limits, *, output_dir: Path,
        run_id: str, execution_id: str, transport=None) -> dict[str, Any]:
    from harness.entries import remote
    from harness.machines import placement, registry, ssh_machine

    try:
        t = placement.target(name)
        if not t.ssh_only:
            raise registry.MachineError("That machine runs measurements in an Incus instance.")
    except registry.MachineError as exc:
        raise RemoteExecutionError(str(exc)) from None

    def refit(launch) -> str:
        return placement.misfit(t, launch)

    with contextlib.ExitStack() as held:
        record = t.machine
        if (record or {}).get("vm") == "kvm":
            # This PC's Linux VM: started for the measurement (and stopped a while after).
            from harness.machines import kvm_vm

            try:
                record = held.enter_context(kvm_vm.use())
            except registry.MachineError as exc:
                raise RemoteExecutionError(str(exc)) from None
        machine = remote.Machine(transport or ssh_machine.SSHTransport(record))
        return run_on(machine, measurement, limits, output_dir=output_dir, run_id=run_id,
                      execution_id=execution_id, refit=refit)
