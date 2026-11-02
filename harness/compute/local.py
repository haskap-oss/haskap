# harness/compute/local.py
# Purpose: Runs declared measurements in a fresh local workspace under OS-enforced limits.
# Used by: harness.compute.execution.

from __future__ import annotations

import os
import resource
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from harness.runtime.run_env import subprocess_env

from .models import Limits, Measurement


def check_tree(path: Path) -> None:
    paths = [path, *(path.rglob("*") if path.is_dir() else ())]
    for item in paths:
        if item.is_symlink() or not (item.is_file() or item.is_dir()):
            raise ValueError(f"measurement input {item} is not a plain file or directory")


def stage_inputs(measurement: Measurement, workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    names = set()
    for declared in measurement.inputs:
        source = declared.expanduser().resolve(strict=True)
        check_tree(source)
        if not source.name or source.name in names:
            raise ValueError("measurement inputs need unique, non-empty names")
        names.add(source.name)
        target = workspace / source.name
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)


def copy_outputs(measurement: Measurement, source: Path, destination: Path) -> list[str]:
    copied = []
    for relative in measurement.outputs:
        item = source / relative
        if not item.exists():
            continue
        check_tree(item)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)
        copied.append(relative)
    return copied


_LIMITED_EXEC = (
    "import os,resource,sys\n"
    "resource.setrlimit(resource.RLIMIT_AS,(int(sys.argv[1]),int(sys.argv[1])))\n"
    "resource.setrlimit(resource.RLIMIT_CPU,(int(sys.argv[2]),int(sys.argv[2])))\n"
    "os.execvp(sys.argv[3],sys.argv[3:])\n")


def _environment(workspace: Path, out: Path, home: Path, scratch: Path,
                 run_id: str, execution_id: str) -> dict[str, str]:
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
            "HOME": str(home), "TMPDIR": str(scratch), "HASKAP_OUT": str(out),
            "HASKAP_RUN_ID": run_id, "HASKAP_EXECUTION_ID": execution_id,
            "HASKAP_WORKSPACE": str(workspace)}


def run(measurement: Measurement, limits: Limits, workspace: Path, out: Path,
        home: Path, scratch: Path, *, run_id: str, execution_id: str) -> dict[str, Any]:
    environment = _environment(workspace, out, home, scratch, run_id, execution_id)
    argv = [sys.executable, "-I", "-S", "-c", _LIMITED_EXEC,
            str(limits.mem_mb * 1024 * 1024), str(limits.cpu_s), *measurement.argv]
    started = time.monotonic()
    usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    process = subprocess.Popen(argv, cwd=workspace, env=subprocess_env(environment),
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, start_new_session=True)
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=limits.timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout, stderr = process.communicate()
        stderr = (stderr + "\n" if stderr else "") + f"timed out after {limits.timeout_s}s"
    usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_used = ((usage_after.ru_utime - usage_before.ru_utime)
                + (usage_after.ru_stime - usage_before.ru_stime))
    cpu_exceeded = (not timed_out and cpu_used >= limits.cpu_s - 0.05
                    and process.returncode in (-signal.SIGXCPU, -signal.SIGKILL,
                                               128 + signal.SIGXCPU))
    return {"exit_code": 124 if timed_out else process.returncode,
            "stdout": stdout, "stderr": stderr, "seconds": round(time.monotonic() - started, 4),
            "timed_out": timed_out, "cpu_limit_exceeded": cpu_exceeded}
