# harness/runtime/memory_limit.py
# Purpose: The memory limit of a catalog entry that runs on its pinned OCI image (manifest
#   sandbox.needs "container"), rootless: its jail is started in a transient systemd user
#   scope of its own (`systemd-run --user --scope`), with MemoryMax at the manifest's
#   compute.memory_mb and no swap, so the kernel's cgroup v2 accounting holds the whole jail
#   (every process in it, whatever it forks or daemonizes) to that limit. The scope is made
#   in the slice the caller already runs in, so it stays inside every limit already set
#   above it. Going over the limit ends the entry: the kernel ends the jail's processes and
#   systemd records the scope's result as "oom-kill", which ``ended`` reads (and clears).
#   ``peak_mb`` reads the most the scope used while it runs.
# Used by: harness.entries.broker (container entries), tests/entries/test_memory_limit.py.
#
# Why a systemd user scope and not a cgroup made by hand: a process may only create cgroups
# in a subtree delegated to it, and the cgroup Haskap runs in usually is not (an app's scope
# has processes in it, so it cannot have child cgroups with controllers). The user's own
# systemd manager owns its subtree and makes the scope for us; no root is needed.

from __future__ import annotations

import contextlib
import functools
import re
import secrets
import shutil
import subprocess
from pathlib import Path

from harness.runtime.run_env import subprocess_env

# The scope's unit name: "haskap-entry-<entry>-<random>.scope".
_UNIT = re.compile(r"haskap-entry-[a-z0-9-]{1,60}-[0-9a-f]{12}")
_CGROUP_ROOT = Path("/sys/fs/cgroup")


class Unavailable(RuntimeError):
    pass


# Returns: The innermost systemd slice of this process's cgroup under the user's manager
#   ("app.slice", "haskap-work.slice"), or "" when it is not under one.
def current_slice(cgroup_text: str | None = None) -> str:
    if cgroup_text is None:
        try:
            cgroup_text = Path("/proc/self/cgroup").read_text(encoding="utf-8")
        except OSError:
            return ""
    path = next((ln.split("::", 1)[1] for ln in cgroup_text.splitlines()
                 if ln.startswith("0::")), "")
    parts = path.strip("/").split("/")
    if not any(p.startswith("user@") and p.endswith(".service") for p in parts):
        return ""
    after = parts[next(i for i, p in enumerate(parts) if p.startswith("user@")) + 1:]
    slices = [p for p in after if p.endswith(".slice")]
    return slices[-1] if slices else ""


# Returns: Why a memory limit cannot be set here ("" when it can): systemd-run and
#   systemctl must be installed and this user's systemd manager reachable, with this
#   process in a slice of it. Probed once per process with a real scope of 64 MB.
@functools.cache
def problem() -> str:
    run, ctl = shutil.which("systemd-run"), shutil.which("systemctl")
    if not run or not ctl:
        return "a memory limit needs systemd-run and systemctl, which are not installed"
    if not current_slice():
        return ("a memory limit needs this user's systemd manager (Haskap is not running in "
                "a slice of it)")
    try:
        r = subprocess.run([*argv(64, unit_name("probe")), "/bin/true"], capture_output=True,
                           text=True, timeout=30, check=False, env={**subprocess_env(harness_tools=False), **bus_env()})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"a memory limit could not be set here ({exc})"
    if r.returncode != 0:
        why = (r.stderr or "").strip().splitlines()[-1:] or [f"exit {r.returncode}"]
        return f"a memory limit could not be set here: {why[0]}"
    return ""


# The variables systemd-run needs to reach the user's manager; they are given to it alone
# and removed again before the jail starts (argv), so nothing of them reaches the entry.
BUS_VARS = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


# Returns: Those variables as this process has them (the runtime folder found by uid when
#   it has none).
def bus_env() -> dict[str, str]:
    import os

    out = {k: os.environ[k] for k in BUS_VARS if os.environ.get(k)}
    out.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return out


# Returns: A new unit name for a scope of entry ``entry_id``.
def unit_name(entry_id: str) -> str:
    safe = re.sub(r"[^a-z0-9-]", "-", entry_id.lower())[:60] or "entry"
    return f"haskap-entry-{safe}-{secrets.token_hex(6)}"


# Returns: The command prefix that starts what follows it in scope ``unit`` (unit_name)
#   held to ``limit_mb`` megabytes and no swap (and to ``tasks_max`` processes and threads
#   when given), in this process's own slice. systemd-run
#   then runs the command in its own place (the same process), so its pid, its signals
#   and its open descriptors are the caller's as before.
# Errors: Unavailable when this process is in no slice of the user's manager.
def argv(limit_mb: int, unit: str, tasks_max: int | None = None) -> list[str]:
    where = current_slice()
    if not where:
        raise Unavailable("a memory limit needs this user's systemd manager")
    tasks = ["-p", f"TasksMax={int(tasks_max)}"] if tasks_max else []
    return [shutil.which("systemd-run") or "systemd-run", "--user", "--scope", "--quiet",
            f"--unit={unit}", f"--slice={where}", "-p", f"MemoryMax={int(limit_mb)}M",
            "-p", "MemorySwapMax=0", *tasks, "--",
            "/usr/bin/env", *(x for k in BUS_VARS for x in ("-u", k))]


# Returns: The cgroup folder of scope ``unit`` while it runs, or None.
def _cgroup(unit: str) -> Path | None:
    if not _UNIT.fullmatch(unit):
        return None
    got = _show(unit, "ControlGroup")
    return _CGROUP_ROOT / got.lstrip("/") if got else None


def _show(unit: str, prop: str) -> str:
    try:
        r = subprocess.run([shutil.which("systemctl") or "systemctl", "--user", "show",
                            f"{unit}.scope", "-p", prop, "--value"],
                           capture_output=True, text=True, timeout=15, check=False,
                           env={**subprocess_env(harness_tools=False), **bus_env()})
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip()


# Watches one scope while its jail runs: the most it used (memory.peak) and whether the
# kernel ended a process in it for going over its limit (memory.events oom_kill).
class Watch:

    def __init__(self, unit: str, limit_mb: int) -> None:
        self.unit, self.limit_mb = unit, int(limit_mb)
        self.peak_mb = 0
        self.oom_kills = 0
        self._dir: Path | None = None

    # Reads the scope's figures now (nothing when it is gone or not yet made).
    def sample(self) -> None:
        if self._dir is None:
            self._dir = _cgroup(self.unit)
            if self._dir is None:
                return
        with contextlib.suppress(OSError, ValueError):
            peak = int((self._dir / "memory.peak").read_text().strip())
            self.peak_mb = max(self.peak_mb, peak // (1024 * 1024))
        with contextlib.suppress(OSError, ValueError):
            for line in (self._dir / "memory.events").read_text().splitlines():
                k, _, v = line.partition(" ")
                if k == "oom_kill":
                    self.oom_kills = max(self.oom_kills, int(v))

    # Returns: After the jail ended, what to record: {"limit_mb", "peak_mb", "oom", "unit"};
    #   "oom" when the kernel ended a process for going over the limit (its events, or the
    #   scope's result "oom-kill", which is then cleared so no failed unit is left).
    def ended(self) -> dict:
        self.sample()
        result = _show(self.unit, "Result")
        if result and result != "success":
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run([shutil.which("systemctl") or "systemctl", "--user",
                                "reset-failed", f"{self.unit}.scope"],
                               capture_output=True, timeout=15, check=False, env={**subprocess_env(harness_tools=False), **bus_env()})
        return {"unit": self.unit, "limit_mb": self.limit_mb, "peak_mb": self.peak_mb,
                "oom": self.oom_kills > 0 or result == "oom-kill"}


# Returns: The line for the person when an entry was ended for going over its limit.
def exceeded_text(name: str, limit_mb: int) -> str:
    return (f"{name} used more than its memory limit of {limit_mb} MB and was ended "
            "(compute.memory_mb in its manifest)")
