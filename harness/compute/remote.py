# harness/compute/remote.py
# Purpose: Executes a declared measurement on a machine (harness.machines): in an Incus
#   instance of its own there (no network, its memory limit the instance's), its inputs staged
#   in, its command run with the same limits as on this PC, its outputs fetched, and the
#   instance deleted after.
# Used by: harness.compute.execution and stand-in transports in tests.

from __future__ import annotations

import contextlib
import io
import shlex
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

from .local import check_tree
from .models import Limits, Measurement


class RemoteExecutionError(RuntimeError):
    pass


# One measurement's instance: each command an ``incus exec`` there (harness.machines.placement).
class InstanceShell:

    def __init__(self, instance) -> None:
        self.instance = instance

    def run(self, host: dict, command: str, *, input_bytes: bytes | None = None,
            timeout: float | None = None) -> subprocess.CompletedProcess:
        from harness.machines import incus

        try:
            return subprocess.run(incus.argv(*self.instance.exec_args(command)),
                                  input=input_bytes, capture_output=True, timeout=timeout,
                                  env=incus.subprocess_env(), check=False)
        except (OSError, subprocess.TimeoutExpired, incus.IncusError):
            raise RemoteExecutionError("The machine's instance could not complete.") from None


# Makes the instance a measurement on machine ``name`` runs in, held to ``limits``, and deletes
# it after.
# Yields: Its InstanceShell.
# Errors: RemoteExecutionError when the machine or its Incus cannot be used.
@contextlib.contextmanager
def on_machine(name: str, limits: Limits, *, call=None):
    from harness.machines import incus, placement, registry

    call = call or placement._call
    try:
        t = placement.target(name)
        if t.ssh_only:
            raise registry.MachineError(
                "A measurement here runs in an Incus instance of its own, and that machine is "
                "reached by SSH alone, without Incus (harness.compute.ssh_remote runs it in "
                "that machine's bubblewrap sandbox instead).")
        api = placement.open_api(t)
    except registry.MachineError as exc:
        raise RemoteExecutionError(str(exc)) from None
    inst = placement.Instance(t)
    made = False
    try:
        try:
            placement.ensure_local_image(t, call)
            for c in inst.create_calls(memory_mb=int(limits.mem_mb)):
                call(c)
                made = True
            placement._wait_ready(inst, call)
        except (incus.IncusError, Exception) as exc:  # noqa: BLE001 - refused, nothing ran
            raise RemoteExecutionError(f"The machine's Incus could not start an instance: "
                                       f"{exc}") from None
        yield InstanceShell(inst)
    finally:
        if made:
            with contextlib.suppress(incus.IncusError):
                call(inst.delete_call())
        if api is not None:
            api.close()


def _archive(measurement: Measurement) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        names = set()
        for declared in measurement.inputs:
            source = declared.expanduser().resolve(strict=True)
            check_tree(source)
            if not source.name or source.name in names:
                raise ValueError("measurement inputs need unique, non-empty names")
            names.add(source.name)
            archive.add(source, arcname=source.name)
    return buffer.getvalue()


def _call(transport, host: dict, command: str, *, input_bytes: bytes | None = None,
          timeout: float | None = None) -> subprocess.CompletedProcess:
    try:
        result = transport.run(host, command, input_bytes=input_bytes, timeout=timeout)
    except RemoteExecutionError:
        raise
    except Exception:  # noqa: BLE001 - connection details never enter visible payloads
        raise RemoteExecutionError("The machine could not complete the operation.") from None
    if result.returncode != 0:
        raise RemoteExecutionError("The operation on the machine failed; no connection detail "
                                   "was recorded.")
    return result


def _extract(data: bytes, destination: Path) -> list[str]:
    destination.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            archive.extractall(destination, filter="data")
            return sorted(member.name for member in archive.getmembers() if member.isfile())
    except (tarfile.TarError, OSError, ValueError):
        raise RemoteExecutionError("The remote output archive was unsafe or unreadable.") from None


def run(measurement: Measurement, limits: Limits, *, host: dict, transport,
        output_dir: Path, run_id: str, execution_id: str) -> dict[str, Any]:
    root = f"/tmp/haskap-compute-{execution_id}"
    workspace = root + "/workspace"
    out = root + "/out"
    created = False
    started = time.monotonic()
    try:
        _call(transport, host,
              f"mkdir -m 700 -- {shlex.quote(root)} {shlex.quote(workspace)} "
              f"{shlex.quote(out)} {shlex.quote(root + '/home')} {shlex.quote(root + '/tmp')}")
        created = True
        _call(transport, host, f"tar -xf - -C {shlex.quote(workspace)}",
              input_bytes=_archive(measurement))
        environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
                       "HOME": root + "/home", "TMPDIR": root + "/tmp", "HASKAP_OUT": out,
                       "HASKAP_RUN_ID": run_id, "HASKAP_EXECUTION_ID": execution_id,
                       "HASKAP_WORKSPACE": workspace}
        env = " ".join(f"{key}={shlex.quote(value)}" for key, value in environment.items())
        command = (f"ulimit -v {limits.mem_mb * 1024} && ulimit -t {limits.cpu_s} && "
                   f"cd {shlex.quote(workspace)} && exec /usr/bin/env -i {env} "
                   f"timeout -k 5 {limits.timeout_s} {shlex.join(measurement.argv)}")
        try:
            completed = transport.run(host, command, timeout=limits.timeout_s + 30)
        except Exception:  # noqa: BLE001 - connection details never enter visible payloads
            raise RemoteExecutionError("The measurement on the machine did not complete.") from None
        stdout = (completed.stdout or b"").decode("utf-8", "replace")
        stderr = (completed.stderr or b"").decode("utf-8", "replace")
        outputs = ""
        if measurement.outputs:
            paths = " ".join(shlex.quote(path) for path in measurement.outputs)
            fetched = _call(transport, host,
                            f"tar -cf - --ignore-failed-read -C {shlex.quote(out)} -- {paths}")
            outputs = _extract(fetched.stdout or b"", output_dir)
        return {"exit_code": completed.returncode, "stdout": stdout, "stderr": stderr,
                "seconds": round(time.monotonic() - started, 4),
                "timed_out": completed.returncode == 124,
                "cpu_limit_exceeded": completed.returncode == 152, "outputs": outputs}
    finally:
        if created:
            try:
                transport.run(host, f"rm -rf -- {shlex.quote(root)}", timeout=30)
            except Exception:  # noqa: BLE001,S110 - best-effort cleanup records no connection detail
                pass
