# harness/runtime/own_group.py
# Purpose: Takes Haskap out of the control group it was started in, into one of its own, so that what it starts shares
#   none with other programs of the person's. Started from a terminal, or in a session whose display server and ssh-agent
#   were started by the login (startx), all of them are in one group; and a program in a sandbox that made its connection
#   in that group could pass for one of those (harness.access.peers tells who called by the group too).
# Used by: harness.cli (the window's server, before it serves; installing an entry), harness.host.cli (a run started from a terminal),
#   harness.runtime.jail_scope, tests/runtime/test_own_group.py.
#
# The person's own systemd makes the group (a scope) and moves this process there: nothing is started anew, and its
# terminal, its parent and its signals stay what they were. It takes about 5 to 20 ms, and never more than LATEST seconds.
# The scope is gone with the last process in it: what goes on after Haskap ends, such as a run, keeps it. Where there is
# no such systemd (a container, another init system), it does not answer, or this is not Linux, all stays as it was. And
# nothing leaves a limit that somebody set: see _stays.
#
# Nor does it leave the group of a login itself (session-N.scope: a text console, SSH, startx, and the programs of a desktop that
# starts them there, as Xfce or i3 may): a run goes on after such a logout, as the login lasts as long as something is in its group,
# and with the last login the person's systemd ends, and all that it has. Where the person's systemd outlasts logins
# (`loginctl enable-linger`), it leaves that group too. A desktop that starts each program in a group of the person's systemd
# (GNOME, KDE) ends them with the last logout, before as well as now. There only what runs in a sandbox leaves, each in a group of
# its own (harness.runtime.jail_scope).

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

_log = logging.getLogger(__name__)
_GROUPS = Path("/sys/fs/cgroup")
# The longest the answer, and the move after it, are waited for.
ANSWERS, LATEST = 2, 4
# The groups a desktop, a login, a terminal or tmux makes for what the person starts. One of another name was made for what
# is in it (`systemd-run`, a service), perhaps with rules that no file of the group says.
_STARTED = re.compile(r"(app-|session-|vte-spawn-|ptyxis-spawn-|kitty-|tmux-spawn-|gnome-launched-|dbus-:).*\.(scope|service)"
                      r"|(tab\(\d+\)|main)\.scope")
# The files of a group that say what it is held to, and what they say where it is held to nothing. (How many processes it may
# have is said of every group by systemd itself: that is taken along, see processes.)
_FREE = {"memory.max": ("max",), "memory.high": ("max",), "memory.swap.max": ("max",), "memory.swap.high": ("max",),
         "memory.zswap.max": ("max",), "cpu.max": ("max",), "cpu.weight": ("100",), "cpu.idle": ("0",), "cpuset.cpus": (),
         "cpuset.mems": (), "io.max": (), "io.latency": (), "io.weight": ("default", "100")}
LINGERS = Path("/var/lib/systemd/linger")
# Why Haskap stays in the group of a login.
LOGOUT = "what goes on after a logout would end with it"
# As many processes as there may be, as systemd takes it. And the group that systemd was asked in vain to take Haskap out of: told
# to what Haskap starts (a run), which does not wait for it once more.
UNLIMITED, ASKED = "18446744073709551615", "HASKAP_GROUP_ASKED"


# Returns: What file ``name`` of control group ``path`` says, as its words; None where there is none.
def _said(path: str, name: str) -> list[str] | None:
    try:
        return (_GROUPS / path.strip("/") / name).read_text(encoding="ascii").split()
    except (OSError, ValueError):
        return None


# Returns: Why Haskap stays in control group ``path`` ("/user.slice/.../x.scope"), "" when it is to leave it.
def _stays(path: str) -> str:
    parts = path.strip("/").split("/")
    if parts[0] != "user.slice" or not parts[-1].endswith((".scope", ".service")):
        return "it is in no group of this person's programs"
    # (The installed app's, or one of a run.)
    if "haskap" in parts[-1].lower():
        return "the group is its own already"
    if not _STARTED.fullmatch(parts[-1]):
        return "the group was made for what is in it"
    # (The new one is made in the same slice: what holds that, and all above it, goes on holding Haskap.)
    for deep in range(len(parts), 0, -1):
        if parts[deep - 1].endswith(".slice"):
            break
        for name, free in _FREE.items():
            said = _said("/".join(parts[:deep]), name)
            if said is not None and tuple(said[:len(free)] if free else said) != free:
                return f"the group is held to something ({name})"
    # (What goes on after a logout must go on doing so: see this file's header.)
    if parts[-1].startswith("session-"):
        import pwd

        try:
            if not (LINGERS / pwd.getpwuid(os.getuid()).pw_name).exists():
                return LOGOUT
        except KeyError:
            return LOGOUT
    return ""


# Returns: The control group this process is in; "" where that is not told (more than one tree of groups, no Linux).
def current() -> str:
    try:
        lines = Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return ""
    return lines[0].removeprefix("0::") if len(lines) == 1 and lines[0].startswith("0::/") else ""


# Returns: The group of a login that Haskap shares with other programs of the person's and stays in, so that a logout ends no run;
#   "" where it is in another.
def of_login() -> str:
    path = current() if sys.platform == "linux" else ""
    return path if path and _stays(path) == LOGOUT else ""


# Returns: How many processes control group ``path`` may have, by itself and the groups around it up to the slice, where the new
#   one is made: as many as before, where systemd would give it a number of its own.
def processes(path: str) -> str:
    parts, least = path.strip("/").split("/"), UNLIMITED
    for deep in range(len(parts), 0, -1):
        if parts[deep - 1].endswith(".slice"):
            break
        said = _said("/".join(parts[:deep]), "pids.max")
        if said and said[0].isdigit():
            least = min(least, said[0], key=int)
    return least


# Moves this process into a group of its own, in the slice it is in already.
# Returns: "" once it is there, else why it is not.
def leave() -> str:
    if sys.platform != "linux":
        return "only Linux has control groups"
    path = current()
    why = _stays(path)
    if why:
        return why
    if os.environ.get(ASKED) == path:
        return "systemd was asked in vain by what started this"
    why = _moved(path)
    if why:
        os.environ[ASKED] = path
    return why


# ``more``: what else the group is given, as busctl takes a property ("MemoryMax", "t", "268435456").
def _moved(path: str, more: tuple[str, ...] = ()) -> str:
    from harness.runtime import memory_limit
    from harness.runtime.run_env import subprocess_env

    busctl = shutil.which("busctl")
    if busctl is None:
        return "there is no systemd here"
    more = (*more, "TasksMax", "t", processes(path))
    name = f"haskap-{os.getpid()}-{secrets.token_hex(4)}.scope"
    asked = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
             "StartTransientUnit", "ssa(sv)a(sa(sv))", name, "fail", str(4 + len(more) // 3),
             "Description", "s", "Haskap", "PIDs", "au", "1", str(os.getpid()), "CollectMode", "s", "inactive-or-failed",
             "Slice", "s", memory_limit.current_slice(f"0::{path}") or "app.slice", *more, "0")
    until = time.monotonic() + LATEST
    try:
        got = subprocess.run([busctl, "--user", "--quiet", f"--timeout={ANSWERS}", "call", *asked], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=ANSWERS + 1, check=False,
                             env={**subprocess_env(harness_tools=False), **memory_limit.bus_env()})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"systemd was not asked ({type(exc).__name__})"
    if got.returncode != 0:
        return f"systemd said no: {got.stderr.strip()[:200]}"
    # (It answers a moment before it is done.)
    while not current().endswith("/" + name):
        if time.monotonic() > until:
            return "systemd has not done it yet"
        time.sleep(0.002)
    return ""


# Begins that. Returns: What waits until it is settled, one way or the other (at most LATEST seconds): to be called before
#   anything is started, which would stay in the group Haskap leaves. It never stops Haskap: where it cannot be done, a
#   program in a sandbox is told from the person's as well as without it.
# Inputs: anew: whether systemd is asked also where what started this asked it in vain (the window, which may have been started
#   by an earlier one of itself).
def own(anew: bool = False) -> Callable[[], None]:
    if anew:
        os.environ.pop(ASKED, None)

    def go() -> None:
        try:
            why = leave()
        except Exception:  # noqa: BLE001 - Haskap starts as well without it
            _log.debug("Haskap stays in the control group it was started in", exc_info=True)
            return
        if why:
            _log.debug("Haskap stays in the control group it was started in: %s", why)
        # (What is left over of a Haskap that was killed while a sandbox started.)
        try:
            from harness.runtime import jail_scope

            jail_scope.tidy()
        except Exception:  # noqa: BLE001 - the next start does it
            _log.debug("The control groups left over were not looked for", exc_info=True)

    thread = threading.Thread(target=go, name="own-group", daemon=True)
    thread.start()
    return lambda: thread.join(LATEST)


__all__ = ("current", "leave", "of_login", "own", "processes")
