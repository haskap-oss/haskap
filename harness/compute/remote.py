# harness/compute/remote.py
# Purpose: Executes measurements through pinned SSH with staged inputs and fetched outputs.
# Used by: harness.compute.execution and SSH stand-ins in tests.

from __future__ import annotations

import io
import shlex
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

from harness.runtime import exec_hosts
from harness.runtime.run_env import subprocess_env

from .local import check_tree
from .models import Limits, Measurement


class RemoteExecutionError(RuntimeError):
    pass


class PinnedSSH:
    def run(self, host: dict, command: str, *, input_bytes: bytes | None = None,
            timeout: float | None = None) -> subprocess.CompletedProcess:
        argv = exec_hosts._dies_with_parent(exec_hosts._ssh_argv(host, command))
        try:
            return subprocess.run(argv, input=input_bytes, capture_output=True, timeout=timeout,
                                  env=subprocess_env(base=exec_hosts._base_env()), check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise RemoteExecutionError("The pinned SSH connection could not complete.") from None


def prepare_host(name: str, *, forbidden_roots=()) -> dict:
    try:
        host = exec_hosts.get(name)
    except exec_hosts.HostError:
        matches = [item for item in exec_hosts.load() if str(item.get("label", "")).casefold() == name.casefold()]
        if len(matches) != 1:
            raise RemoteExecutionError("The saved SSH machine is not available.") from None
        host = matches[0]
    if not host.get("pinned"):
        raise RemoteExecutionError("The saved SSH machine has no pinned host key.")
    try:
        why, key = exec_hosts._key_now(host, list(forbidden_roots))
    except exec_hosts.HostError:
        raise RemoteExecutionError("The saved SSH machine's key cannot be checked.") from None
    if why or key is None:
        raise RemoteExecutionError("The saved SSH machine's key cannot be used.")
    return {**host, "key_path": str(key)}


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
        raise RemoteExecutionError("The SSH stand-in could not complete the operation.") from None
    if result.returncode != 0:
        raise RemoteExecutionError("The pinned SSH operation failed; no connection detail was recorded.")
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
            raise RemoteExecutionError("The remote measurement did not complete over SSH.") from None
        stdout = (completed.stdout or b"").decode("utf-8", "replace")
        stderr = (completed.stderr or b"").decode("utf-8", "replace")
        if completed.returncode == 255:
            raise RemoteExecutionError("The remote measurement's SSH connection failed.")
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
