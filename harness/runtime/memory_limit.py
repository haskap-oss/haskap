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
# Used by: harness.entries.broker (container entries), harness.runtime.browser_relay (the
#   browser's limit; on macOS the polled ``PolledLimit`` below), tests/entries/test_memory_limit.py.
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

from harness.runtime import once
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
@once.ever
def problem() -> str:
    import sys

    if sys.platform == "darwin":
        return ("a memory limit the kernel holds needs Linux cgroups (a systemd scope), which "
                "macOS does not have")
    run, ctl = shutil.which("systemd-run"), shutil.which("systemctl")
    if not run or not ctl:
        return "a memory limit needs systemd-run and systemctl, which are not installed"
    if not current_slice():
        return ("a memory limit needs this user's systemd manager (Haskap is not running in "
                "a slice of it)")
    try:
        r = subprocess.run([*argv(64, unit_name("probe")), "/bin/true"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30, check=False, env={**subprocess_env(harness_tools=False), **bus_env()})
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
#   it has none; Windows has neither uids nor systemd, so there only what it has).
def bus_env() -> dict[str, str]:
    import os

    out = {k: os.environ[k] for k in BUS_VARS if os.environ.get(k)}
    if hasattr(os, "getuid"):
        out.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return out


# Returns: A new unit name for a scope of entry ``entry_id``.
def unit_name(entry_id: str) -> str:
    safe = re.sub(r"[^a-z0-9-]", "-", entry_id.lower())[:60] or "entry"
    return f"haskap-entry-{safe}-{secrets.token_hex(6)}"


# Returns: systemd-run's option that leaves ``$`` in the command as it is, where it has one (254
#   and later, which otherwise replace ${...} in it: the command run would not be the one
#   checked); none before, which changed nothing in a scope's command.
@functools.cache
def literal() -> tuple[str, ...]:
    try:
        said = subprocess.run([shutil.which("systemd-run") or "systemd-run", "--help"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
                              env=subprocess_env(harness_tools=False)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ()
    return ("--expand-environment=no",) if "--expand-environment" in said else ()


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
            *literal(), f"--unit={unit}", f"--slice={where}", "-p", f"MemoryMax={int(limit_mb)}M",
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
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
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
            peak = int((self._dir / "memory.peak").read_text(encoding="utf-8").strip())
            self.peak_mb = max(self.peak_mb, peak // (1024 * 1024))
        with contextlib.suppress(OSError, ValueError):
            for line in (self._dir / "memory.events").read_text(encoding="utf-8").splitlines():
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


# ------------------------------------------------------------------ macOS: a polled limit
#
# macOS has no cgroups, and no unprivileged way to have the kernel hold a group of processes
# to a memory limit: RLIMIT_AS and RLIMIT_DATA are not enforced by XNU, RLIMIT_NPROC is per
# user (not per jail), and the jetsam limits (memorystatus_control) need an entitlement and
# root. So on a Mac Haskap's trusted side holds a jail to its limit itself (``PolledLimit``):
# every POLL_S it lists the jail's processes (its supervisor's descendants, and every member
# of each process group one of them leads or ever led: a confined process cannot change its
# group or session, macos_seatbelt's setsid/setpgid denies, and an orphan keeps its group),
# adds up their physical footprint (proc_pid_rusage's ri_phys_footprint, what Activity
# Monitor shows as Memory, compressed pages included), and kills every one of them with
# SIGKILL when the total passes the limit or their number passes the process limit. This is
# not kernel accounting: a jail can be over its limit for up to one poll before it is ended.
# It is used for the browser relay's browser alone (harness.runtime.browser_relay), never as
# a container's limit: ``problem`` keeps refusing on a Mac, so nothing that needs the kernel's
# limit is ever given this one.

POLL_S = 0.2
# struct rusage_info_v2: uuid[16], then 64-bit counters; ri_phys_footprint is the 8th.
_RUSAGE_INFO_V2 = 2
_RUSAGE_V2_WORDS = 21
_FOOTPRINT_OFFSET = 16 + 7 * 8


# Returns: The physical footprint of ``pid`` in bytes, or None when it cannot be read (gone,
#   or not this user's).
def footprint(pid: int) -> int | None:
    import ctypes
    import struct

    from harness.platform.macos import macos_process

    buf = ctypes.create_string_buffer(16 + 8 * _RUSAGE_V2_WORDS)
    lib = macos_process.library()
    if lib.proc_pid_rusage(ctypes.c_int(int(pid)), ctypes.c_int(_RUSAGE_INFO_V2), buf) != 0:
        return None
    return struct.unpack_from("Q", buf.raw, _FOOTPRINT_OFFSET)[0]


# Returns: Why a polled memory limit cannot be held here ("" when it can): it is macOS's, and
#   this process must be able to read its own footprint and the process table through libproc.
@functools.cache
def polled_problem() -> str:
    import os
    import sys

    if sys.platform != "darwin":
        return "a polled memory limit is Haskap's macOS limit; Linux uses a systemd scope"
    try:
        from harness.platform.macos import macos_process

        if not footprint(os.getpid()) or os.getpid() not in macos_process.pids():
            return "a memory limit could not be read on this Mac (libproc answered nothing)"
    except (OSError, AttributeError) as exc:
        return f"a memory limit could not be read on this Mac ({exc})"
    return ""


# Holds the processes started as ``root`` (a pid this process started) to ``limit_mb``
# megabytes of physical footprint together and to ``tasks_max`` processes, from ``start``
# until ``stop`` (see above). ``table`` (default macos_process.table: {pid: {"ppid", "pgrp",
# "state"}}) and ``footprint`` (bytes of a pid, or None) are the readings; ``kill(pid, sig)``
# and ``killpg(pgrp, sig)`` end them (defaults os.kill, os.killpg). ``on_exceeded(why)`` is
# called once, after everything was killed.
class PolledLimit:

    def __init__(self, root: int, limit_mb: int, *, tasks_max: int | None = None,
                 interval: float = POLL_S, table=None, footprint=None, kill=None,
                 killpg=None, on_exceeded=None, mark: str = "", marked=None) -> None:
        import os

        self.root, self.limit_mb = int(root), int(limit_mb)
        self.tasks_max = int(tasks_max) if tasks_max else None
        self.interval = float(interval)
        if table is None:
            from harness.platform.macos import macos_process

            table = macos_process.table
        self._table = table
        self._footprint = footprint or globals()["footprint"]
        self._kill, self._killpg = kill or os.kill, killpg or os.killpg
        self.on_exceeded = on_exceeded
        # The jail's policy mark (macos_seatbelt.mark_rules) and what reads the processes under
        # it (macos_process.jail_members): one posix_spawned out of the jail's groups is still
        # held to the limit.
        self.mark = mark
        self._marked = marked
        self.peak_mb = 0
        self.oom = False
        self.too_many = False
        self.why = ""
        self._groups: set[int] = set()
        self._own_group = os.getpgrp()
        self._stop = None
        self._thread = None

    # Returns: The pids held now (``rows``, the process table, read when not given): the root's
    #   descendants and every member of a process group one of them leads or led. The caller's
    #   own process group is never one of them.
    def members(self, rows: dict | None = None) -> set[int]:
        rows = self._table() if rows is None else rows
        children: dict[int, list[int]] = {}
        for pid, row in rows.items():
            children.setdefault(int(row.get("ppid") or 0), []).append(pid)
        found, todo = set(), [self.root] if self.root in rows else []
        while todo:
            pid = todo.pop()
            if pid in found:
                continue
            found.add(pid)
            todo.extend(children.get(pid, ()))
        for pid in found:
            pg = int(rows[pid].get("pgrp") or 0)
            if pg > 1 and pg != self._own_group:
                self._groups.add(pg)
        found |= {pid for pid, row in rows.items()
                  if int(row.get("pgrp") or 0) in self._groups and row.get("state") != "Z"}
        if self.mark:
            marked = self._marked
            if marked is None:
                from harness.platform.macos import macos_process

                marked = macos_process.jail_members
            found |= set(marked(self.mark, rows))
        return found

    # Reads the jail once: its footprint and number of processes, and ends it when either is
    # over its limit. Returns: Whether it was ended now.
    def check(self) -> bool:
        if self.why:
            return False
        held = self.members()
        total = sum(self._footprint(pid) or 0 for pid in held)
        self.peak_mb = max(self.peak_mb, total // (1024 * 1024))
        if total > self.limit_mb * 1024 * 1024:
            self.oom = True
            self.why = exceeded_text("its browser", self.limit_mb)
        elif self.tasks_max and len(held) > self.tasks_max:
            self.too_many = True
            self.why = (f"its browser started more than {self.tasks_max} processes and was "
                        "ended")
        else:
            return False
        self.end(held)
        if self.on_exceeded is not None:
            self.on_exceeded(self.why)
        return True

    # Kills every process held (``held``, read now when not given) and each of their groups.
    def end(self, held: set[int] | None = None) -> None:
        import signal

        held = self.members() if held is None else held
        for pg in sorted(self._groups):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                self._killpg(pg, signal.SIGKILL)
        for pid in sorted(held):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                self._kill(pid, signal.SIGKILL)

    # Starts polling on a daemon thread.
    def start(self) -> PolledLimit:
        import threading

        self._stop = threading.Event()

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    if self.check():
                        return
                except Exception:  # noqa: BLE001 - a reading that fails ends the jail
                    self.why = "its browser's memory could not be read, so it was ended"
                    with contextlib.suppress(Exception):
                        self.end()
                    if self.on_exceeded is not None:
                        self.on_exceeded(self.why)
                    return
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=loop, daemon=True, name="memory-limit")
        self._thread.start()
        return self

    # Stops polling. Returns: what to record, as Watch.ended: {"limit_mb", "peak_mb", "oom",
    #   "polled": True}.
    def stop(self) -> dict:
        if self._stop is not None:
            self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        return {"limit_mb": self.limit_mb, "peak_mb": self.peak_mb, "oom": self.oom,
                "polled": True, **({"why": self.why} if self.why else {})}
