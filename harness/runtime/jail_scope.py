# harness/runtime/jail_scope.py
# Purpose: Gives a sandbox a control group of its own where Haskap has none. Haskap stays in the group of a login (a text
#   console, SSH, startx, Xfce) so that a logout ends no run (harness.runtime.own_group); the person's display server and
#   ssh-agent may be in that group too, and a program in a sandbox that made its connection there could pass for one of
#   those (harness.access.peers tells who called by the group). So there each sandbox leaves it as it starts.
# Used by: harness.runtime.jail (agents, builds, the sandbox check), harness.entries.broker (the same, behind its exec check),
#   py_source_build, harness.custom_entries.steps, harness.runtime.container_engine and service_stack (those without a memory
#   limit: one with a limit has a group already), tests/runtime/test_jail_scope.py.
#
# The person's own systemd makes the group (a scope) and moves the process there that becomes the sandbox: what starts the
# sandbox does it first, in place, so its number, its signals and its open files stay what they were. That takes about 25 ms
# (5 where one sandbox starts right after another): as long as a memory limit takes, which is set the same way.
# The group is gone with the last process in it, however Haskap or the sandbox ends. Everywhere else nothing is put before a
# sandbox's command.
#
# One is left over only where the sandbox was killed while systemd made its group: systemd then takes a process that is dead,
# but not yet taken note of by what started it, and is never told that the group is empty. ``tidy`` has such groups ended, as
# Haskap starts and as it asks for the next group: those that are this Haskap's (its name has a word of this Haskap's folder),
# hold no process, and whose sandbox's process, by its number and when it began (both in the name), is gone. One with a process in it
# is never ended, also where that is only bubblewrap's inner half that waits for ever (harness.runtime.jail_tie).
#
# Where systemd does not do it, after LATEST seconds at most, the sandbox starts as without this: it is as closed as ever, only its
# group is shared. Then no other waits for it for the next AGAIN seconds, in any process of Haskap's, but only where systemd
# has not done it once since this computer started: a program in a sandbox cannot bring that about, by taking up all the time
# there is, as the first sandbox had its group before the program began. (What is noted is in Haskap's own folder, which no
# sandbox is shown.) Programs that Landlock alone confines, such as Haskap's own git and a project's tests, get no group: they
# have no process numbers of their own, so it would tell peers nothing of them, and reach no port of Haskap's.

from __future__ import annotations

import contextlib
import functools
import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from harness.runtime import own_group

_log = logging.getLogger(__name__)
# The longest systemd's answer, and all of it, are waited for; and how long it is not asked after it did not do it.
ANSWERS, LATEST, AGAIN = 2, 3, 600

# What starts a sandbox there: $0 is this Haskap's word (``_whose``), then come the group to leave, where busctl, timeout and the bus
# are, the slice, how many processes there may be, the files that say it was in vain or done, and the command. What is in another
# group by now (one with a memory limit) stays there. systemd answers a moment before it is done. What was started by a
# process that is gone meanwhile does not start: nobody would end it. ("read" and "true" are sh's own: no program more.)
SCRIPT = """
group=$1 busctl=$2 timeout=$3 bus=$4 slice=$5 most=$6 vain=$7 did=$8; shift 8
read -r was </proc/self/cgroup
[ "$was" = "0::$group" ] || exec "$@"
now=$was n=0
read -r _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ began _ </proc/$$/stat
"$timeout" --foreground LATEST "$busctl" --quiet --timeout=ANSWERS "--address=$bus" call org.freedesktop.systemd1 \
  /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager StartTransientUnit "ssa(sv)a(sa(sv))" \
  "haskap-jail-$0-$$-$began.scope" fail COUNT Description s "A sandbox of Haskap" PIDs au 1 $$ CollectMode s inactive-or-failed \
  Slice s "$slice" TasksMax t "$most" MORE 0 </dev/null >/dev/null 2>&1 &&
  while [ "$now" = "$was" ] && [ $n -lt 20000 ]; do read -r now </proc/self/cgroup || now=$was; n=$((n + 1)); done
read -r _ _ _ parent _ </proc/$$/stat
[ "$parent" = "$PPID" ] || exit 125
[ "$now" = "$was" ] || vain=$did
{ true >"$vain"; } 2>/dev/null
exec "$@"
"""


# The name of such a group, and the slice they are made in.
_GROUPS = Path("/sys/fs/cgroup")
_NAME, SLICE = re.compile(r"haskap-jail-([0-9a-f]{12})-(\d+)-(\d+)\.scope"), "app.slice"


# Returns: The word of this Haskap in the names of its groups: another one of the same person's has another folder, and another word.
def _whose() -> str:
    from harness.paths import state_dir

    return hashlib.sha256(os.fsencode(state_dir().resolve())).hexdigest()[:12]


# Returns: Whether process ``pid`` that began at ``began`` (in the kernel's ticks since the computer started) is still there, or
#   may be.
def _there(pid: str, began: str) -> bool:
    try:
        # (Its name, in parentheses, may have a space.)
        return Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()[19] == began.encode()
    except (FileNotFoundError, ProcessLookupError):
        return False
    except (OSError, IndexError):
        return True


# Returns: The names of this Haskap's groups that are left over (see this file's header).
def _left_over() -> list[str]:
    user = os.getuid()
    made_in = _GROUPS / f"user.slice/user-{user}.slice/user@{user}.service" / SLICE
    try:
        names = [n for n in os.listdir(made_in) if (m := _NAME.fullmatch(n)) and m[1] == _whose() and not _there(m[2], m[3])]
    except OSError:
        return []
    left = []
    for name in names:
        # (Looked at after its process was found gone: none can come into it any more.)
        with contextlib.suppress(OSError):
            if "populated 0" in (made_in / name / "cgroup.events").read_text(encoding="ascii").splitlines():
                left.append(name)
    return left


# Has systemd end the groups that are left over. Nobody waits for it, and where it fails the next time does it.
def tidy() -> None:
    if sys.platform != "linux":
        return
    left, systemctl = _left_over(), shutil.which("systemctl")
    if left and systemctl:
        threading.Thread(target=_end, args=(systemctl, left), name="sandbox-groups", daemon=True).start()


def _end(systemctl: str, names: list[str]) -> None:
    from harness.runtime.memory_limit import bus_env
    from harness.runtime.run_env import subprocess_env

    try:
        subprocess.run([systemctl, "--user", "--no-block", "--quiet", "stop", "--", *names], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=10 * ANSWERS, check=False, env={**subprocess_env(harness_tools=False), **bus_env()})
    except (OSError, subprocess.TimeoutExpired):
        _log.debug("%d control groups of sandboxes are left over", len(names), exc_info=True)


# Returns: The files whose times say when systemd last did not do it, and when it did.
def _noted() -> tuple[Path, Path]:
    from harness.paths import state_dir

    return state_dir() / "sandbox-scope-in-vain", state_dir() / "sandbox-scope-done"


# Returns: How many seconds ago file ``path`` was written; more than all of them where it is not there, or is of another time.
def _ago(path: Path) -> float:
    try:
        ago = time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")
    return ago if ago >= 0 else float("inf")


# Returns: The address of this person's own bus, which their systemd is on; "" for none.
def _bus() -> str:
    from harness.runtime.memory_limit import bus_env

    env = bus_env()
    path = Path(env["XDG_RUNTIME_DIR"]) / "bus"
    try:
        if stat.S_ISSOCK(path.stat().st_mode):
            return f"unix:path={path}"
    except OSError:
        pass
    return env.get("DBUS_SESSION_BUS_ADDRESS", "")


# Returns: What else the group is given, as busctl takes it: that systemd ends not all of a sandbox when the kernel ended one
#   program in it for its memory, as in the group of a login; from systemd 253 on, which brought both.
@functools.cache
def _more(busctl: str) -> str:
    from harness.runtime.run_env import subprocess_env

    try:
        said = subprocess.run([busctl, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=ANSWERS, check=False, env=subprocess_env(harness_tools=False)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    version = re.match(r"systemd (\d+)", said)
    return "OOMPolicy s continue" if version and int(version[1]) >= 253 else ""


# Returns: What goes before a sandbox's command so that the sandbox has a group of its own; [] where it needs none, or cannot
#   have one (see this file's header).
def prefix() -> list[str]:
    path = own_group.of_login()
    if not path:
        return []
    busctl, timeout, bus, (vain, did) = shutil.which("busctl"), shutil.which("timeout"), _bus(), _noted()
    since_start = time.clock_gettime(time.CLOCK_BOOTTIME)
    why = ("there is no systemd of the person's here" if not (busctl and timeout and bus)
           else "systemd did not do it a while ago" if _ago(vain) < AGAIN and _ago(did) > since_start else "")
    if why:
        _log.debug("A sandbox starts in the control group of the login: %s", why)
        return []
    tidy()
    with contextlib.suppress(OSError):
        vain.parent.mkdir(parents=True, exist_ok=True)
    more = _more(busctl)
    script = SCRIPT
    for name, value in (("LATEST", LATEST), ("ANSWERS", ANSWERS), ("COUNT", 6 if more else 5), ("MORE", more)):
        script = script.replace(name, str(value))
    return ["/bin/sh", "-c", script, _whose(), path, busctl, timeout, bus, SLICE, own_group.processes(path),
            str(vain), str(did)]


# Returns: ``argv``, the command of a sandbox, behind what gives it a group of its own where it needs one.
def apart(argv: Sequence[str]) -> list[str]:
    return [*prefix(), *argv]


__all__ = ("apart", "prefix", "tidy")
