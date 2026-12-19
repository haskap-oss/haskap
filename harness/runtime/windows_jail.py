# harness/runtime/windows_jail.py
# Purpose: The Windows counterpart of harness.runtime.jail for a catalog entry: the same
#   JailSpec the entry broker builds for bubblewrap, applied as an AppContainer of this launch's
#   own inside a job object (harness.runtime.windows_sandbox), started by Haskap's trusted
#   launcher (harness.runtime.windows_launch) as this user. No administrator, no helper service,
#   no virtual machine, no Docker.
# Used by: harness.runtime.jail (argv on Windows), harness.entries.broker (_Launch.cmd on
#   Windows), harness.entries.support (whether this PC can give the sandbox at all),
#   tests/native_runtime/test_windows_jail.py.
#
# An AppContainer has no mounts and no namespaces, and it sees nothing of the person's files
# unless an access entry for its own SID is put on them, so what bubblewrap does by placing
# things is done here by granting them and by naming them where they really are:
# * A bind shown at its own place ("--bind X X", "--ro-bind X X") is a grant on X for this
#   launch's container (read and run; or read, run, write and delete), inherited by everything
#   below X, and taken off again when the launch ends (windows_launch; leftovers of a launcher
#   that was killed are swept, ``sweep``).
# * A bind shown somewhere else is allowed only under the places a Linux jail makes for itself:
#   /run, /tmp and the empty home. Each of those is a private folder of this launch
#   (``scratch``), and every string of the command and its environment that names a place there
#   is rewritten to where it really is (``rewrite``): Windows makes no link without Developer
#   Mode, so nothing is shown at the named place itself. Anything else shown at another place
#   (a passwd over /etc/passwd) is refused: Windows cannot show it there.
# * The program is given its environment by an inherited handle the launcher reads (never in
#   the launcher's command line or its start environment), as on Linux by descriptor; the
#   working directory is the launcher's to set (CreateProcess takes one).
# * A folder covered empty and read-only (``--tmpfs X --remount-ro X``: a hidden skills folder)
#   and a file covered by an empty device ("--ro-bind /dev/null X") are denied to the container
#   outright: it cannot read, run or write them. Linux shows them empty; here they are
#   unreadable.
# * No network ("--unshare-net", or no way out): the container is given no capability at all,
#   so Windows lets it open no connection to anything off this PC nor to any program of this PC
#   outside it. The way out (jail.Forward) is the same Unix socket the Linux forwarder reaches:
#   the container is granted that socket file alone (Windows 10 1803 and later have Unix
#   sockets), and the stdlib forwarder (harness.runtime.windows_forward) runs inside the same
#   container, listening on loopback for the container's own programs, which Windows allows
#   between processes of one container and refuses to every other program. Ports are this
#   PC's, not a namespace's, so the port is this launch's own (free from the kernel) and every
#   string naming Linux's fixed port is rewritten to it. An entry that checks mail addresses
#   itself (jail.Forward mail: manifest network.mail) has the forwarder serve the jail's mail
#   relay too, and its programs' calls for those checks carried there by the launch's debugger
#   (harness.runtime.windows_mail_calls): still no network of its own. So has one whose
#   programs reach the public web themselves, taking no proxy setting (jail.Forward web:
#   manifest sandbox.windows_web_calls): their look-ups and connections to ports 80 and 443.
#   A confirmed target app on this PC's loopback (JailSpec.loopback_ports) holds its own port,
#   which the container shares, so its in-jail forwarder listens on another of the launch's own,
#   and the launch's debugger carries each connection to the target's real port there (plan
#   "loopback"): its programs are told the target's real address, never another.
# * Pause, resume and stop act on the job: every process the entry started is in it and cannot
#   leave it, and closing the job ends them all (windows_sandbox.job_signal).
# Every jail built here is checked as the sandbox it must be before it is returned
# (``checked``). What has no Windows form is refused here, never approximated: a container's
#   image as the root, a transparent way out (an entry that reads the public web itself),
#   devices (a GPU), a file shown at a place a jail cannot make. The broker refuses the rest
#   before it builds anything (harness.entries.needs: a display, containers, a GPU, a browser,
#   the public web, interception; and a live preview, a login shell, commands checked at exec).

from __future__ import annotations

import contextlib
import json
import ntpath
import os
import re
import secrets
import socket
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import file_lock
from harness.runtime.jail import JailSpec

# The mount group that gives a launch a desktop of its own (its display: harness.runtime.display
# WindowsDesktop.mounts), where a Linux jail is given its X display's socket.
DESKTOP_MOUNT = "--haskap-desktop"
# The mount group ("--haskap-serve", SOCKET, PORT) that serves a Unix socket of Haskap's (the
# browser relay's: harness.runtime.browser_relay) to the jail's programs at 127.0.0.1:PORT, where
# a Linux jail binds the socket in and runs a forwarder of its own in front of the program: here
# a forwarder in the container (harness.runtime.windows_forward), on a port of this launch's own
# that every string naming PORT is rewritten to.
SERVE_MOUNT = "--haskap-serve"
# The mount group that gives a vendor's own sign-in (harness.entries.vendor_signin_session) the
# internet it signs in over, where its Linux jail keeps the host's network: connections out to the
# internet alone (windows_sandbox.INTERNET_SID). No entry's run is given it: a run's only way out
# is Haskap's, and a jail that asks for both is refused (checked).
INTERNET_MOUNT = "--haskap-internet"
# The mount group that runs the jail's program on a terminal of its own, its launcher's input and
# output (harness.runtime.windows_terminal).
TERMINAL_MOUNT = "--haskap-terminal"
# The places a Linux jail makes for itself, mapped to folders of this launch.
JAIL_ROOTS = ("/run", "/tmp")
# The loopback port a Linux jail's forwarder listens on (harness.entries.broker.PROXY_PORT):
# here only the name to rewrite, never a port anything binds (every launch takes its own).
WANTED_PORT = 18080
# A launch's container and job are named with this and the launch's own random part.
NAME_PREFIX = "haskap.jail."
# What the launcher's plan file is called in a launch's private folder.
PLAN_NAME = "plan.json"
# The launcher's record of what it changed (its container, each grant), read by ``sweep``.
LEDGER_NAME = "ledger.json"
# The environment names a Windows program reads its home and temporary folder from.
HOME_VARS = ("HOME", "USERPROFILE")
TEMP_VARS = ("TMPDIR", "TEMP", "TMP")
# What Windows tells every program about the computer: its system drive and processor.
PROCESSOR_ENV = ("SystemDrive", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
                 "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION")
# The folders under the empty home Windows programs keep their settings in.
APPDATA_VARS = {"APPDATA": ("AppData", "Roaming"), "LOCALAPPDATA": ("AppData", "Local")}
# The system Python a Linux jail's helpers name (bound there from the host): here the trusted
# interpreter the jail is built with.
SYSTEM_PYTHON = "/usr/bin/python3"
# What every Node program in a jail loads first (NODE_OPTIONS --require): without it Node cannot
# start a program with pipes in an AppContainer, and stops for good at its first try (the
# file's header says why).
NODE_STDIO = Path(__file__).resolve().with_name("windows_node_stdio.cjs")
# What every Python program in a jail loads first (first on PYTHONPATH, as sitecustomize):
# without it Python cannot make a private folder in an AppContainer, and tempfile.mkdtemp tries
# without end (its header says why).
PYTHON_SITE = Path(__file__).resolve().with_name("windows_python")
# The Node options every Node program in a jail needs: its links kept as named (Node otherwise
# resolves each path from the drive's root up, and an AppContainer may not look at the root:
# EPERM before its first line runs), and its stdio help (NODE_STDIO). Node's own option parser
# reads a backslash in quotes as an escape: "/" it is.
NODE_NEEDS = ("--preserve-symlinks --preserve-symlinks-main "
              f'--require "{NODE_STDIO.as_posix()}"')


# Returns: ``env`` with what every program in a jail needs added to what it names already: the
#   Node options (NODE_NEEDS) after its own NODE_OPTIONS, and PYTHON_SITE before its own
#   PYTHONPATH. Names are matched as Windows does, in any case.
def with_helpers(env: dict[str, str]) -> dict[str, str]:
    out = dict(env)

    def key(name: str) -> str:
        return next((k for k in out if k.upper() == name), name)

    node = key("NODE_OPTIONS")
    if NODE_NEEDS not in out.get(node, ""):
        out[node] = (out.get(node, "") + " " + NODE_NEEDS).strip()
    py = key("PYTHONPATH")
    parts = [p for p in out.get(py, "").split(";") if p]
    if os.path.normcase(str(PYTHON_SITE)) not in (os.path.normcase(p) for p in parts):
        out[py] = ";".join([str(PYTHON_SITE), *parts])
    return out


class Unsupported(ValueError):
    """Something the jail asks for that Windows cannot give: never started without it."""


# Returns: Why this PC cannot start a jail, or "" when it can (harness.runtime.windows_sandbox
#   .problem: Windows 10 1809 or later with the AppContainer and job object functions).
def problem() -> str:
    if sys.platform != "win32":
        return "the Windows sandbox is only on Windows"
    from harness.runtime import windows_sandbox

    return windows_sandbox.problem()


# Returns: Where this user's launches keep their private folders: a short folder (Unix socket
#   paths are at most 107 bytes) in this user's local application data, never a folder another
#   user can write.
def scratch_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "Haskap" / "j"


# One jail as built for a launch on this PC: the launcher command, its private folder (its
# plan, its ledger, and the folders standing for /run, /tmp and the empty home), the strings
# rewritten in its command and environment, and the names of its container and job.
# ``close`` removes the private folder; the launcher itself takes its grants off and deletes
# its container when the program ends.
@dataclass
class WinJail:

    argv: list[str]
    plan: dict
    scratch: Path
    name: str
    aliases: list[tuple[str, str]] = field(default_factory=list)
    # What the jail's own groups set ("--setenv"), rewritten; never over the program's own.
    setenv: dict[str, str] = field(default_factory=dict)
    # The port its forwarder listens on in the container (0 without a way out).
    port: int = 0
    # {port of this computer's loopback it names: the port it is served on in the container}
    # (JailSpec.loopback_ports).
    loopback: dict[int, int] = field(default_factory=dict)

    # The job holding every process of this launch (windows_sandbox.job_signal).
    @property
    def job_name(self) -> str:
        return "Local\\" + self.name

    # Lets its programs list the folders above the places it is given (the drive's root,
    #   C:\Users, the person's own folder), which they may at most look at (not even that at
    #   C:\ and C:\Users, whose access lists only an administrator may change): each lists, opens
    #   and is looked at as the same folder of a tree of the jail's own, given to it read-only, holding the way down to
    #   each place it is given and nothing else, as a Linux jail's folders above its mounts do
    #   (windows_ntdll_calls): an empty folder for a folder, an empty file for a file, under
    #   its drive's letter (C:\Users\me\work as <tree>\C\Users\me\work). For a launch whose
    #   programs list every folder above where they run (esbuild, as every Vite build does;
    #   LibreOffice, finding each folder's name as it is written): manifest
    #   sandbox.windows_lists_above; and for git, which looks at every folder above a
    #   repository (confine.command ways_down).
    def lists_above(self) -> None:
        from harness.runtime import windows_sandbox

        tree = self.scratch / "above"
        # Its folders let in this user, SYSTEM and the Administrators by their own names, as the
        # folders they stand for do (a profile's, a drive's root), not the private folder's
        # OWNER RIGHTS (tempfile.mkdtemp's list): a program that checks no other identity may
        # replace a folder on the way to its own (Codex Security's credential home) trusts them.
        tree.mkdir(exist_ok=True)
        windows_sandbox.make_owner_only(str(tree))
        for path, access in self.plan["grants"]:
            drive, rest = os.path.splitdrive(path)
            if access in ("deny", "attrs") or len(drive) != 2 or not rest.strip("\\") \
                    or not os.path.exists(path):
                continue
            # (Its long form: the way down to a deep place is longer than a Windows path.)
            there = "\\\\?\\" + str(tree.joinpath(drive[0], rest.strip("\\")))
            os.makedirs(there if os.path.isdir(path) else os.path.dirname(there), exist_ok=True)
            if not os.path.isdir(path):
                open(there, "a").close()
        self.plan["grants"].append([str(tree), "read"])
        self.plan["way_down"] = str(tree)

    # Returns: ``value`` with every named place a jail shows elsewhere (``aliases``, the
    #   longest first) replaced by where it really is on this PC.
    def rewrite(self, value: str) -> str:
        return _rewrite(value, self.aliases)

    # Returns: ``env`` with every value rewritten (``rewrite``), and, where it names none of
    #   them, the jail's own empty home, its application data folders and its temporary folder:
    #   on Linux the jail's $HOME is an empty tmpfs and /tmp its own, so a program that sets
    #   neither still lands in them; here the real home is not readable at all, so the empty
    #   one is named, as Windows programs look for it (USERPROFILE, APPDATA, TEMP). A home the
    #   launch names (a run's, kept across its commands) holds its application data folders
    #   too, as a Linux program's ~/.cache and ~/.local are in its $HOME: what a tool caches
    #   there (numba's compiled functions, a package manager's downloads) is kept for the run's
    #   next command, not made again by each.
    def rewrite_env(self, env: dict[str, str], helpers: bool = True) -> dict[str, str]:
        out = {k: self.rewrite(v) for k, v in env.items()}
        for k, v in self.setenv.items():
            out.setdefault(k, v)
        # A home given as $HOME (as on Linux) is where a Windows program looks for one too.
        if out.get("HOME") and "USERPROFILE" not in out:
            out["USERPROFILE"] = out["HOME"]
        home = str(self.scratch / "home")
        for k in HOME_VARS:
            out.setdefault(k, home)
        for k, parts in APPDATA_VARS.items():
            if k not in out:
                out[k] = str(Path(out["USERPROFILE"]).joinpath(*parts))
                # (Made in a home the launch named, as the jail's own has them: Windows names
                # an AppContainer's TEMP under its LOCALAPPDATA, made only where that is there,
                # windows_launch._container_temp.)
                if os.path.isdir(out["USERPROFILE"]):
                    with contextlib.suppress(OSError):
                        os.makedirs(out[k], exist_ok=True)
        for k in TEMP_VARS:
            out.setdefault(k, str(self.scratch / "tmp"))
        # What a Windows program needs to start at all, from this PC's own (never a person's
        # folder): the system folder and the program search path's system part.
        root = os.environ.get("SystemRoot", "C:\\Windows")
        out.setdefault("SystemRoot", root)
        out.setdefault("windir", root)
        out.setdefault("ComSpec", ntpath.join(root, "System32", "cmd.exe"))
        out.setdefault("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        # And what Windows gives every program about the computer it runs on (never a secret):
        # its processor and system drive. Python's platform.machine() reads
        # PROCESSOR_ARCHITECTURE where Windows' WMI is closed to an AppContainer, so a program
        # without it would name no processor (mini-swe-agent's prompt names it).
        for k in PROCESSOR_ENV:
            if os.environ.get(k):
                out.setdefault(k, os.environ[k])
        # What every Node and Python program needs here (with_helpers), unless the launcher adds
        # it to the environment it inherits.
        return with_helpers(out) if helpers else out

    # Writes the plan for the launcher, with the handle its program's environment is read
    #   from (None for none: the program then gets exactly ``plan["env"]``).
    def write_plan(self, env_handle: int | None = None) -> Path:
        plan = dict(self.plan, env_handle=env_handle)
        if env_handle is None:
            # No environment is sent: the program gets the jail's own, with its empty home, its
            # application data and temporary folders and what Windows needs (rewrite_env).
            # A launcher that passes on its own environment adds the helpers to it there, so
            # the NODE_OPTIONS and PYTHONPATH it is given are kept (windows_launch.run).
            plan["env"] = self.rewrite_env(dict(self.plan["env"]),
                                           helpers=not plan.get("inherit_env"))
            # Which of them are only the jail's own places, named because the plan named
            # none (its home, application data and temporary folders): a launcher that passes
            # its own environment on keeps one of those it was given that the jail may write
            # (windows_launch.own_places_given), as bubblewrap keeps its caller's $HOME.
            named = {k.upper() for k in (*self.plan["env"], *self.setenv)}
            plan["own_places"] = sorted(
                k for k in plan["env"] if k.upper() not in named
                and k in (*HOME_VARS, *APPDATA_VARS, *TEMP_VARS))
        path = self.scratch / PLAN_NAME
        data = json.dumps(plan, indent=1).encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0),
                     0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return path

    def close(self) -> None:
        file_lock.rmtree(self.scratch, ignore_errors=True)


_BEFORE = r"(?:(?<=^)|(?<=[=:,;\s\"'(\[])|(?<=://))"
_AFTER = r"(?=$|[/\\:,;\s\"')\]])"
# The rest of a path after a named place, up to where the path ends.
_TAIL = r"((?:[/\\][^\s:,;\"')\]]*)?)"


# Returns: ``value`` (a place named in a jail's layout) as a Linux-style name: on Windows a
#   pathlib path of one ("/tmp/w" made a WindowsPath is "\tmp\w": rooted, with no drive) is
#   given back with "/" again; anything else (a real path of this PC: "C:\...", "\\server\...")
#   unchanged.
def _named(value) -> str:
    s = str(value)
    if os.sep == "\\" and s.startswith("\\") and not s.startswith("\\\\"):
        return s.replace("\\", "/")
    return s


# Returns: ``value`` (one argument or variable) with each place of ``aliases`` (longest name
#   first) it names given as where that really is on this PC. One that is JSON stays JSON: the
#   strings in it are what is rewritten, since a Windows path has backslashes to escape there.
def _rewrite(value: str, aliases: list[tuple[str, str]]) -> str:
    if not aliases or ("/" not in value and "127.0.0.1" not in value
                       and "localhost" not in value):
        return value
    if value.lstrip()[:1] in ("{", "["):
        try:
            doc = json.loads(value)
        except ValueError:
            pass
        else:
            new = _rewrite_json(doc, aliases)
            return value if new == doc else json.dumps(new, ensure_ascii=False)
    pattern = re.compile(_BEFORE + "(" + "|".join(re.escape(k) for k, _v in aliases) + ")"
                         + _AFTER + _TAIL)
    table = dict(aliases)

    # The real place, and the rest of the path below it with this PC's separator when the real
    # place is a Windows path ("/tmp/mine" -> "C:\...\tmp\mine"; a host:port's path stays).
    def sub(m: re.Match) -> str:
        real, tail = table[m.group(1)], m.group(2)
        if tail and "\\" in real and ntpath.isabs(real):
            tail = tail.replace("/", "\\")
        return real + tail

    return pattern.sub(sub, value)


# Returns: ``doc`` (a JSON document, read) with each string in it, but an object's names,
#   rewritten (_rewrite).
def _rewrite_json(doc, aliases: list[tuple[str, str]]):
    if isinstance(doc, str):
        return _rewrite(doc, aliases)
    if isinstance(doc, list):
        return [_rewrite_json(x, aliases) for x in doc]
    if isinstance(doc, dict):
        return {k: _rewrite_json(v, aliases) for k, v in doc.items()}
    return doc


# Returns: Whether Linux-style named place ``path`` is ``parent`` or below it.
def _under(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("/") + "/")


# Returns: ``path`` as this PC names it, resolved (links and short names followed) and
#   compared case-insensitively on Windows (ntpath.normcase), for grants and checks.
def _norm(path: str) -> str:
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        real = os.path.abspath(path)
    return os.path.normcase(real)


# Returns: Whether real path ``path`` is ``parent`` or below it on this PC.
def _within(path: str, parent: str) -> bool:
    p, q = _norm(path), _norm(parent)
    return p == q or p.startswith(q.rstrip("\\/") + os.sep)


# Returns: Every drive root and the user profile's own folders a grant must never be: a jail
#   given one of these sees (or writes) the whole of it.
def _forbidden(home: str) -> list[str]:
    out = [_norm(home), _norm(os.path.dirname(home.rstrip("\\/")) or home)]
    if sys.platform == "win32":
        import string

        out += [f"{d}:\\".lower() for d in string.ascii_uppercase]
    else:
        out.append("/")
    return out


# Checks a jail built here as the sandbox it must be, as harness.runtime.confine_check.jailed
# checks a bubblewrap one: Haskap's launcher starts it, nothing of the real home, the folder of
# all homes or a whole drive is granted, its own empty home and temporary folder are writable
# and the folder standing for its /run is not.
# Returns: ``argv`` unchanged when every check passes.
# Errors: confine_check.ConfinementRefused("runtime", ...) naming what is wrong (nothing runs).
def checked(argv: list[str], plan: dict, home: str, scratch: Path) -> list[str]:
    found: list[str] = []
    from harness.runtime import windows_launch

    if len(argv) < 3 or argv[1] != "-I" or _norm(argv[2]) != _norm(windows_launch.__file__):
        found.append(f"it would start {argv[:3]!r}, not Haskap's Windows launcher")
    grants = plan.get("grants") or []
    bad = set(_forbidden(home))
    for path, access in grants:
        if access in ("read", "write", "use") and _norm(path) in bad:
            found.append(f"it grants {path}, which no entry's jail may have")
    writes = {_norm(p) for p, a in grants if a == "write"}
    for need in ("home", "tmp"):
        if _norm(str(scratch / need)) not in writes:
            found.append(f"its own {'empty home' if need == 'home' else 'temporary folder'} "
                         "is not writable in it")
    # A write grant is inherited by everything below it, so one on a folder around these is
    # one on them too.
    if any(_within(str(scratch / "run"), w) for w in writes):
        found.append("it could change the folder that stands for the places it is shown")
    if any(_within(str(scratch), w) for w in writes):
        found.append("it could change its own launch plan")
    if plan.get("capabilities") not in (None, [], ["internet"]):
        found.append("its container would be given capabilities (a network, a device)")
    if plan.get("capabilities") and (plan.get("forward") or plan.get("serves")):
        found.append("it would reach the internet beside its way out")
    reads = {_norm(p) for p, a in grants if a == "read"}
    for path in plan.get("public") or ():
        if _norm(path) not in reads or not public_code(path):
            found.append(f"it would share {path} with every container, which is not public code "
                         "it reads")
    if found:
        from harness.runtime.confine_check import ConfinementRefused

        raise ConfinementRefused("runtime", found)
    return argv


# The files that make a folder under Haskap's toolchains public, read-only code (public_code):
# a finished catalog entry installation's (harness.entries.install.MARKER), a pinned
# toolchain's (harness.runtime.toolchains.MARKER) and an optional data set's
# (install.OPTIONAL_MARK); and a pinned upstream source's record in the checkout
# (harness.entries.upstream.RECORD, under catalog_upstream/).
TOOLCHAIN_MARKS = (".haskap-entry.json", ".haskap-sha256", ".haskap-optional")
UPSTREAM_MARK = ".haskap-upstream.json"
# What such a folder may hold that is not for every container: a gated model set fetched with
# the person's account (install.GATED_RECORD), whose licence they accepted for themselves.
NOT_PUBLIC_MARKS = (".haskap-hub-sha256.json",)


# Returns: Whether the folder ``path`` holds only public, read-only code that every container
#   may read for good, as Program Files: a folder directly holding one of TOOLCHAIN_MARKS under
#   Haskap's toolchains (an entry's installation, a pinned toolchain), or UPSTREAM_MARK under the
#   checkout's catalog_upstream/ (a pinned source), and none of NOT_PUBLIC_MARKS. Shared once
#   (windows_launch), no launch rewrites its files' access lists at its grant and its revoke.
#   A folder elsewhere (a person's workspace) is never public, whatever it holds.
def public_code(path: str) -> bool:
    from harness.paths import harness_root
    from harness.runtime import toolchains

    if not os.path.isdir(path) or any(os.path.lexists(os.path.join(path, n))
                                      for n in NOT_PUBLIC_MARKS):
        return False
    try:
        tools = os.path.realpath(toolchains.install_root())
        upstream = os.path.realpath(harness_root() / "catalog_upstream")
    except OSError:
        return False
    if _within(path, tools) and _norm(path) != _norm(tools):
        return any(os.path.isfile(os.path.join(path, n)) for n in TOOLCHAIN_MARKS)
    if _within(path, upstream) and _norm(path) != _norm(upstream):
        return os.path.isfile(os.path.join(path, UPSTREAM_MARK))
    return False


# How many folders below Haskap's toolchains folder _spread_tools looks for public code: a
# pinned toolchain sits directly in it, a catalog entry's installation two below
# (entries/<id>/<version>).
_SPREAD_DEPTH = 3


# Returns: Whether ``folder`` is public code (public_code) or holds some within ``depth``
#   folders below it.
def _holds_public(folder: str, depth: int) -> bool:
    if public_code(folder):
        return True
    if depth <= 0:
        return False
    try:
        names = os.listdir(folder)
    except OSError:
        return False
    return any(_holds_public(os.path.join(folder, n), depth - 1) for n in names
               if os.path.isdir(os.path.join(folder, n))
               and not os.path.islink(os.path.join(folder, n)))


# Replaces a read grant on Haskap's whole toolchains folder in ``grants`` (path -> access, as
#   jail_plan builds them) with the same reach in parts Windows gives cheaply: each folder on
#   the way down is listed only ("list", set on that folder alone), each public code folder in
#   it (a pinned toolchain, an entry's installation) is read, shared with every container once
#   by the launcher, and anything else in it is read as before. A read of the whole folder is an
#   access list rewritten on every file in it, at each launch's grant and again at its revoke:
#   with a few entries installed that is gigabytes, for many minutes, holding every other
#   launch's access-list lock meanwhile. ``shown`` (real path -> named path) gains each part.
# Side effects: Lists the toolchains folder and the folders in it, _SPREAD_DEPTH deep at most.
def _spread_tools(grants: dict[str, str], shown: dict[str, str]) -> None:
    from harness.runtime import toolchains

    try:
        tools = os.path.realpath(toolchains.install_root())
    except OSError:
        return
    key = next((k for k, a in grants.items() if a == "read" and _norm(k) == _norm(tools)), None)
    if key is None or not os.path.isdir(key):
        return
    del grants[key]
    shown.pop(key, None)

    def spread(folder: str, depth: int) -> None:
        grants[folder] = "list"
        shown[folder] = folder
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return
        for name in names:
            path = os.path.join(folder, name)
            if path in grants:
                continue
            if (depth > 0 and os.path.isdir(path) and not os.path.islink(path)
                    and not public_code(path) and _holds_public(path, depth - 1)):
                spread(path, depth - 1)
            else:
                grants[path] = "read"
                shown[path] = path

    spread(key, _SPREAD_DEPTH)


# Returns: The jail ``layout`` describes for ``inner`` on this PC (WinJail): its plan, its
#   private folders made under ``scratch_parent`` (default ``scratch_root``), and the launcher
#   command that starts it. ``home`` is the home the jail hides (default this user's);
#   ``python`` the trusted interpreter the launcher and the forwarder run with (default this
#   one; its own folder is granted read to the container for the forwarder).
# Errors: Unsupported for what Windows cannot give (nothing is left made).
def build(layout: JailSpec, inner: Sequence[str], *, home: str | None = None,
          scratch_parent: str | None = None, python: str | None = None,
          memory_mb: int | None = None, max_processes: int | None = None,
          listable: Sequence[str] = ()) -> WinJail:
    if layout.root is not None:
        raise Unsupported("a container's image as the jail's root has no Windows sandbox yet")
    if layout.forward is not None and layout.forward.transparent:
        # (The public web and interception go through its forwarder, as a proxy: the broker
        # asks for no transparent way out on Windows.)
        raise Unsupported("reaching the public web through the jail's own network needs a "
                          "network namespace, which Windows does not give a program without "
                          "an administrator")
    if inner and str(inner[0]).rstrip(". ").lower().endswith((".bat", ".cmd")):
        # Windows runs a batch file through cmd.exe, which reads its own metacharacters in the
        # arguments however they are quoted (CVE-2024-24576); run the program it wraps instead.
        raise Unsupported(f"a batch file cannot be the jail's program: {inner[0]}")
    home = os.path.realpath(home or os.path.expanduser("~"))
    parent = Path(scratch_parent) if scratch_parent else scratch_root()
    parent.mkdir(parents=True, exist_ok=True)
    name = NAME_PREFIX + secrets.token_hex(8)
    scratch = Path(tempfile.mkdtemp(prefix="w", dir=str(parent))).resolve()
    try:
        return _build(layout, inner, home, scratch, name, python or sys.executable,
                      memory_mb, max_processes, listable)
    except BaseException:
        file_lock.rmtree(scratch, ignore_errors=True)
        raise


# Returns: The interpreter ``python`` starts: itself, or, for a virtual environment's python.exe
#   (which only starts its base interpreter, keeping a handle to it with every right), that base
#   interpreter. A forwarder runs on it (stdlib alone, -I), so that no program of the jail can
#   open such a starter and take its handle to the forwarder, closed to them
#   (windows_forward.protect_self), through which every request passes with the run's grant.
def relay_python(python: str) -> str:
    if os.path.realpath(python) == os.path.realpath(sys.executable):
        base = getattr(sys, "_base_executable", "") or ""
        if base and os.path.isfile(base):
            return base
    return python


# Returns: A free TCP port on this PC's loopback, for one launch's forwarder; with ``both``, one
#   free on ::1 too where this PC has IPv6 (a target's forwarder listens on both).
# Errors: OSError when none is found.
def free_port(both: bool = False) -> int:
    for _ in range(64):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if not both:
            return port
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s6:
                s6.bind(("::1", port))
            return port
        except OSError as exc:
            # (WSAEADDRNOTAVAIL, WSAEAFNOSUPPORT: no IPv6 here, its loopback 127.0.0.1 alone.)
            if getattr(exc, "winerror", None) in (10047, 10049):
                return port
    raise OSError("no port of this PC's loopback is free on both 127.0.0.1 and ::1")


def _build(layout: JailSpec, inner: Sequence[str], home: str, scratch: Path, name: str,
           python: str, memory_mb: int | None, max_processes: int | None,
           listable: Sequence[str] = ()) -> WinJail:
    roots = {"/run": scratch / "run", "/tmp": scratch / "tmp", home: scratch / "home"}
    for d in roots.values():
        d.mkdir()
    for parts in APPDATA_VARS.values():
        (scratch / "home").joinpath(*parts).mkdir(parents=True, exist_ok=True)
    # Path -> "read" | "write" | "use" | "deny", in the order given (a later group wins, as the later
    # mount does on Linux).
    grants: dict[str, str] = {}
    shown: dict[str, str] = {}

    def grant(path: str, access: str) -> None:
        key = os.path.realpath(path)
        if access in ("read", "deny"):
            outer = [w for w, a in grants.items() if a == "write" and _within(key, w)
                     and w not in own]
            if outer:
                # Bound again read-only inside (or at) a writable bind: sealed. An allow below
                # an inherited write would add nothing, so it is a deny of every write and
                # delete there. Hidden there (covered empty, "deny") it is nothing to the jail.
                # Either way each folder on the way to it cannot be deleted or renamed, so it
                # cannot be moved away and replaced (as a Linux mount point cannot), up to the
                # outermost writable bind: a folder on the way bound again writable at its own
                # place (broker._covers binds each so) is a mount point on Linux too, so it is
                # pinned, keeping its write for what is inside it.
                root = min(outer, key=len)
                if access == "read":
                    access = "seal"
                up = os.path.dirname(key)
                while _within(up, root) and _norm(up) != _norm(root):
                    if grants.get(up) in (None, "write"):
                        grants[up] = "pin"
                    up = os.path.dirname(up)
        grants.pop(key, None)
        grants[key] = access
        shown[key] = path

    own = {str(roots["/tmp"]), str(roots[home])}
    grant(str(roots["/tmp"]), "write")
    grant(str(roots[home]), "write")
    grant(str(roots["/run"]), "read")
    env: dict[str, str] = {}
    # Named place -> real place, for the rewrite (identity for one shown at its own place, so
    # a longer named place is never taken for the home or /tmp around it).
    aliases: dict[str, str] = {}
    dirs: list[Path] = []
    net = True
    desktop = False
    internet = False
    terminal = False
    # (socket, the port it is named by) of each SERVE_MOUNT.
    served: list[tuple[str, int]] = []

    def mapped(named: str) -> Path:
        for root, private in sorted(roots.items(), key=lambda r: -len(r[0])):
            if _under(named, root) or (root == home and _within(named, home)):
                rel = os.path.relpath(named, root) if _under(named, root) else \
                    os.path.relpath(_norm(named), _norm(home))
                return private / rel.replace("/", os.sep)
        raise Unsupported(f"Windows cannot show anything at {named}: a jail here shows other "
                          "places only under /run, /tmp and its empty home")

    def bind(real: str, named: str, write: bool) -> None:
        if not os.path.exists(real):
            raise Unsupported(f"{real} is not on this PC, so it cannot be given to the jail")
        if _norm(named) == _norm(real):
            aliases.setdefault(named, named)
        else:
            # (Inside a place given at its own place, the program would read what really is
            # there, not ``real``: refused, never only renamed in its command.)
            given = [n for n, r in aliases.items() if n == r and _within(named, n)]
            if given:
                raise Unsupported(f"Windows cannot show {real} in place of {named}, which is "
                                  f"inside {given[0]}, given as it is")
            mapped(named)  # refused unless it is under a place the jail makes for itself
            aliases[named] = os.path.realpath(real)
        grant(real, "write" if write else "read")

    groups = list(layout.mounts)
    i = 0
    while i < len(groups):
        g = tuple(_named(x) for x in groups[i])
        op = g[0]
        if op in ("--bind-try", "--ro-bind-try") and len(g) == 3:
            # Bound when it is there, left out when it is not, as bubblewrap's -try does.
            if os.path.exists(g[1]):
                groups[i] = (op[:-len("-try")], g[1], g[2])
                continue
        elif op in ("--bind", "--ro-bind") and len(g) == 3:
            if g[1] in ("/dev/null", "NUL", "nul") and op == "--ro-bind":
                # A program covered by an empty device: it is not there for the jail.
                if os.path.exists(g[2]):
                    grant(g[2], "deny")
            else:
                bind(g[1], g[2], op == "--bind")
        elif op == "--tmpfs" and len(g) == 2:
            nxt = tuple(_named(x) for x in groups[i + 1]) if i + 1 < len(groups) else ()
            if nxt == ("--remount-ro", g[1]):
                # Covered empty and read-only (hidden): denied outright, when it is there.
                if os.path.exists(g[1]):
                    grant(g[1], "deny")
                i += 1
            elif any(_under(g[1], r) for r in JAIL_ROOTS) or _within(g[1], home):
                dirs.append(mapped(g[1]))
                aliases.setdefault(g[1], str(mapped(g[1])))
            else:
                raise Unsupported(f"Windows cannot make an empty folder at {g[1]}")
        elif op == "--remount-ro":
            pass  # what is not granted is not writable
        elif op == "--dir" and len(g) == 2:
            dirs.append(mapped(g[1]))
            aliases.setdefault(g[1], str(mapped(g[1])))
        elif op == "--symlink" and len(g) == 3:
            # A link at a named place: the place is rewritten to what it leads to.
            mapped(g[2])
            aliases[g[2]] = g[1]
        elif op == "--setenv" and len(g) == 3:
            env[g[1]] = g[2]
        elif op == "--unshare-net" and len(g) == 1:
            net = False
        elif op == DESKTOP_MOUNT and len(g) == 1:
            # Its display (harness.runtime.display.WindowsDesktop): a desktop of its own.
            desktop = True
        elif op == INTERNET_MOUNT and len(g) == 1:
            internet = True
        elif op == TERMINAL_MOUNT and len(g) == 1:
            terminal = True
        elif op == SERVE_MOUNT and len(g) == 3 and str(g[2]).isdigit():
            served.append((g[1], int(g[2])))
        else:
            raise Unsupported(f"the jail asks for {' '.join(g[:1])}, which has no Windows "
                              "sandbox form" + (" (a device: the GPU)" if op == "--dev-bind"
                                                else ""))
        i += 1
    for root, private in roots.items():
        aliases.setdefault(root, str(private))
    # The system Python a Linux jail runs its standard-library helpers with is the trusted
    # interpreter here (granted read below).
    aliases.setdefault(SYSTEM_PYTHON, python)
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
    forward = None
    port = 0
    if layout.forward is not None and net:
        from harness.runtime import windows_forward

        sock = os.path.realpath(layout.forward.socket)
        if not os.path.exists(sock):
            raise Unsupported(f"its way out {sock} is not there")
        if len(sock.encode("utf-8")) > 107:
            raise Unsupported(f"its way out's socket path is longer than Windows allows "
                              f"(107 bytes): {sock}")
        grant(sock, "use")
        script = os.path.realpath(windows_forward.__file__)
        grant(os.path.dirname(script), "read")
        port = free_port()
        forward = {"port": port, "socket": sock, "script": script}
        if layout.forward.mail:
            # Its programs' own mail checks, carried to its mail relay (the forwarder's --mail)
            # by the launch's debugger (harness.runtime.windows_mail_calls).
            forward["mail"] = True
        if layout.forward.web:
            # Its programs' own public web connections, carried to the same relay.
            forward["web"] = True
        if layout.forward.intercept is not None:
            # The hosts its tools hard-code, stood in for by the forwarder (their routes and
            # certificates, read only), named where a Linux jail binds them.
            where = os.path.realpath(layout.forward.intercept)
            grant(where, "read")
            forward["intercept"] = where
            aliases[layout.forward.intercept_inside] = where
        aliases[_named(layout.forward.inside)] = sock
        for host in ("127.0.0.1", "localhost"):
            aliases[f"{host}:{layout.forward.port}"] = f"{host}:{port}"
        if layout.forward.ca is not None:
            grant(str(layout.forward.ca), "read")
    # This computer's loopback ports it names (a target app's, a service on this computer):
    # the container shares this computer's ports, where the server itself holds each, so its
    # in-jail forwarder (injail/target_forward.py, told by HASKAP_LOOPBACK_PORTS) listens on a
    # free one instead, on 127.0.0.1 and ::1, and each connection its programs make to the port
    # it names is carried to that one by the launch's debugger (plan "loopback",
    # harness.runtime.windows_mail_calls): its programs are told the real address, as without
    # a jail.
    loopback: dict[int, int] = {}
    for p in layout.loopback_ports:
        if forward is None:
            raise Unsupported("a port of this computer's loopback is reached through its way "
                              "out, and it has none")
        loopback[int(p)] = free_port(both=True)
    targets = dict(loopback)
    # Each Unix socket served on loopback (SERVE_MOUNT): a forwarder in the container on a port
    # of its own, named where the jail names the port it stands for.
    serves: list[dict] = []
    for sock, wanted in served:
        from harness.runtime import windows_forward

        real = os.path.realpath(sock)
        if not os.path.exists(real):
            raise Unsupported(f"the socket {real} it is to be served is not there")
        grant(real, "use")
        script = os.path.realpath(windows_forward.__file__)
        grant(os.path.dirname(script), "read")
        loopback[wanted] = free_port()
        serves.append({"port": loopback[wanted], "socket": real, "script": script})
        for host in ("127.0.0.1", "localhost"):
            aliases[f"{host}:{wanted}"] = f"{host}:{loopback[wanted]}"
    if loopback:
        # And for a Python program, wherever it read the address (its sitecustomize), and for
        # the target's forwarder, the port it listens on.
        env["HASKAP_LOOPBACK_PORTS"] = ",".join(f"{p}={q}" for p, q in loopback.items())
    # Node's stdio help (NODE_STDIO) and Python's (PYTHON_SITE), named in every jailed
    # program's NODE_OPTIONS and PYTHONPATH.
    grant(str(NODE_STDIO), "read")
    grant(str(PYTHON_SITE), "read")
    # The trusted interpreter (for the forwarder and env reading) must be readable in it.
    grant(os.path.dirname(os.path.realpath(python)), "read")
    if os.path.realpath(python) == os.path.realpath(sys.executable):
        # A virtual environment's python.exe starts its base interpreter, which must be
        # readable too (its standard library), and finds it through the environment's
        # pyvenv.cfg, beside its Scripts folder: that one file is granted, the environment's
        # own folder is not.
        base = getattr(sys, "_base_executable", "") or sys.executable
        grant(os.path.dirname(os.path.realpath(base)), "read")
        cfg = os.path.join(sys.prefix, "pyvenv.cfg")
        if sys.prefix != sys.base_prefix and os.path.isfile(cfg):
            grant(cfg, "read")
    _spread_tools(grants, shown)
    # A folder whose names alone may be listed (confine.LIST_ONLY, as Landlock's listing-only
    # grant: Python finds a package given read in it), unless it is given more already.
    for p in listable:
        if os.path.isdir(p):
            grants.setdefault(os.path.realpath(p), "list")
            shown.setdefault(os.path.realpath(p), p)
    # A hidden place is denied only where the jail could otherwise read it: inside a place it is
    # given, or one every container may read. Anywhere else an AppContainer reads nothing
    # already, and a deny would only rewrite the place's access list for nothing; for a large
    # folder (the home folder a confined check hides, holding the interpreter it is given) that
    # rewrite walks every file beneath it, for many seconds, at every launch. A folder that is
    # only listed ("list", set on that folder alone and inherited by nothing) gives nothing
    # inside it either: the checkout listed for a confined reader's imports holds the person's
    # data folder, and with it every installed entry.
    from harness.runtime import windows_sandbox

    for key in [k for k, a in grants.items() if a == "deny"]:
        given = any(_within(key, other) and _norm(other) != _norm(key)
                    for other, a in grants.items() if a not in ("deny", "list"))
        if not given and not windows_sandbox.readable_by_every_container(key):
            del grants[key]
            shown.pop(key, None)
    # Each folder above a place it is given may be looked at (its attributes, never what is in
    # it), as Landlock and Seatbelt let a program stat anything: git, pytest and Node look at
    # every folder above where they run, and stop at the first they cannot.
    for key in [k for k, a in grants.items() if a != "deny"]:
        up = os.path.dirname(key)
        while up and os.path.dirname(up) != up:
            if up not in grants:
                grants[up] = "attrs"
            up = os.path.dirname(up)
    ordered = sorted(aliases.items(), key=lambda kv: -len(kv[0]))
    # A real folder of this PC is used where it is; a place the jail makes (its /tmp) is
    # rewritten to its private folder.
    raw = _named(layout.chdir)
    made_here = any(_under(raw, r) and not os.path.isdir(r) for r in JAIL_ROOTS)
    chdir = raw if os.path.isdir(raw) and not made_here else _rewrite(raw, ordered)
    if not any(_within(chdir, p) for p, a in grants.items() if a not in ("deny", "attrs", "list")):
        raise Unsupported(f"its working directory {layout.chdir} is not one it may use")
    run = [_rewrite(_named(a) if isinstance(a, os.PathLike) else str(a), ordered) for a in inner]
    if not run:
        raise Unsupported("it names no program to run")
    if run[0].startswith(("/usr/", "/bin/", "/sbin/")):
        raise Unsupported(f"its program {run[0]} is a Linux system program, which Windows does "
                          "not have")
    if terminal:
        from harness.runtime import windows_terminal

        script = os.path.realpath(windows_terminal.__file__)
        grant(script, "read")
        run = [python, "-I", script, *run]
    plan = {
        "name": name,
        "argv": run,
        "cwd": chdir,
        "grants": [[p, a] for p, a in grants.items()],
        "forward": forward,
        "python": python,
        # Its forwarders' interpreter (relay_python).
        "relay_python": relay_python(python),
        "limits": {"memory_mb": memory_mb, "max_processes": max_processes},
        "ledger": str(scratch / LEDGER_NAME),
        "env": {k: _rewrite(v, ordered) for k, v in env.items()},
        "capabilities": ["internet"] if internet else [],
        # Its read grants on public, read-only code, which its launcher shares with every
        # container once rather than granting at each launch (public_code).
        "public": [p for p, a in grants.items() if a == "read" and public_code(p)],
    }
    if desktop:
        plan["desktop"] = True
    if terminal:
        plan["terminal"] = True
    if serves:
        plan["serves"] = serves
    if targets:
        plan["loopback"] = {str(p): q for p, q in targets.items()}
    from harness.runtime import windows_launch

    plan_path = scratch / PLAN_NAME
    argv = [python, "-I", os.path.realpath(windows_launch.__file__), str(plan_path)]
    checked(argv, plan, home, scratch)
    return WinJail(argv=argv, plan=plan, scratch=scratch, name=name, aliases=ordered,
                   setenv=plan["env"], port=port, loopback=loopback)


# Every jail ``argv`` made (never ``build``, which the caller closes itself): closed at exit.
_kept: list[WinJail] = []


# Returns: What runs ``inner`` in the jail ``layout`` describes on this PC, as
#   harness.runtime.jail.argv returns a bubblewrap command line on Linux: the launcher command
#   alone (its plan written, giving the program exactly the jail's own environment), for a
#   caller that wants nothing else of it. Its private folder is removed when this process
#   ends; a caller that needs the rewritten environment of its program uses ``build``.
# Errors: ``missing`` (as given) when this PC cannot sandbox at all, so nothing ever runs
#   unconfined; Unsupported for what Windows cannot give.
def argv(layout: JailSpec, inner: Sequence[str], *, missing: Exception) -> list[str]:
    if problem():
        raise missing
    made = build(layout, inner)
    if layout.ways_down:
        made.lists_above()
    # As bubblewrap passes its caller's environment on, the program is given the environment
    # its launcher is started with (its named places rewritten), the jail's own places over it.
    made.plan["inherit_env"] = True
    made.plan["aliases"] = [list(a) for a in made.aliases]
    made.write_plan(None)
    _kept.append(made)
    if len(_kept) == 1:
        import atexit

        atexit.register(_close_kept)
    return list(made.argv)


# Returns: confine.command's argv on Windows: ``argv`` in a jail of its own (an AppContainer and
#   job, as an entry's), where it may write beneath ``writable``, read beneath ``readable`` and
#   its own program's folder (Windows denies every other read: the deny-by-default read scope
#   macOS's Seatbelt has too), list the names in a ``listable`` folder (confine.LIST_ONLY:
#   never what they hold), never read a ``hidden`` path inside one of those, and reach no
#   network (``net`` "none"), or only loopback ports its own processes listen on ("loopback":
#   the AppContainer reaches none of this PC's other programs there). It is given the
#   allow-listed part of the environment it is started with (the caller's: what confine.py
#   passes at its exec, confine.untrusted_environment, with what Windows needs,
#   confine.WINDOWS_PASSED_ENV), with the jail's own home, application data and temporary
#   folders. The private folder is removed when this process ends. ``ways_down``: the folders
#   above its places listed and looked at as holding the way down alone (WinJail.lists_above).
#   ``pipes``: its programs' named pipes, by whatever name, are its container's own (the plan's
#   pipe_names, windows_sandbox.new_pipe_names), for a program that makes one outside
#   \\.\pipe\LOCAL\ (Google Chrome's crash reporter, which stops Chrome when it is refused).
# Errors: ValueError for a network Windows has no confined form of yet (the proxied registries,
#   or an open network: an AppContainer reaches the internet only with a capability no jail
#   is given); Unsupported for what the jail cannot give; ``missing``-style RuntimeError when
#   this PC cannot sandbox.
def confine_argv(argv: Sequence[str], writable: Sequence[str], *, net: str = "none",
                 hidden: Sequence[str] = (), readable: Sequence[str] = (), proxy: str = "",
                 indexes: Sequence[str] = (), listable: Sequence[str] = (),
                 ways_down: bool = False, pipes: bool = False) -> list[str]:
    if net not in ("none", "loopback", "registries"):
        raise ValueError(f"a confined process with the {net!r} network has no Windows form yet")
    if net == "registries" and indexes:
        raise ValueError("a package index on this PC's loopback has no Windows form yet: "
                         "a program in Windows' sandbox reaches none of this PC's programs there")
    if not argv:
        raise ValueError("no program to confine")
    from harness.runtime import jail

    mounts: list[tuple[str, ...]] = []
    program = str(argv[0])
    if os.path.isabs(program) and os.path.isfile(program):
        mounts.append(jail.ro(os.path.dirname(program)))
    mounts += [jail.ro(p) for p in readable if os.path.exists(p)]
    mounts += [jail.rw(p) for p in writable if os.path.exists(p)]
    for h in hidden:
        if os.path.exists(h):
            mounts += [jail.tmpfs(h), ("--remount-ro", str(h))]
    here = [str(p) for p in (*writable, *readable) if os.path.isdir(p)]
    forward = None
    if net == "registries":
        # Registry-only (harness.runtime.terminal_net's allow-listing proxy): the container
        # reaches no program of this PC on loopback, so the proxy is reached as an entry's way
        # out is, through its forwarder and a Unix socket this process joins to the proxy.
        from harness.runtime import jail, windows_forward

        if not proxy:
            raise ValueError("a registry-only process needs the proxy's address")
        sock = _registry_way(proxy)
        forward = jail.Forward(socket=Path(sock), forwarder=Path(windows_forward.__file__),
                               port=REGISTRY_PORT, python=sys.executable)
        url = f"http://127.0.0.1:{REGISTRY_PORT}"
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            mounts.append(jail.setenv(name, url))
        for name in ("NO_PROXY", "no_proxy"):
            mounts.append(jail.setenv(name, "localhost,127.0.0.1,::1"))
    layout = JailSpec(chdir=Path(here[0]) if here else Path("/tmp"), mounts=tuple(mounts),
                      forward=forward)
    return argv_inheriting(layout, list(argv), listable=list(listable), ways_down=ways_down,
                           pipes=pipes)


# The port a registry-only process is told its proxy is on (rewritten to its forwarder's own).
REGISTRY_PORT = 3128
_ways: dict[str, str] = {}


# Returns: A Unix socket (in this user's own short folder) whose every connection this process
#   joins to the proxy at ``proxy`` (an http://127.0.0.1:PORT URL), made once per proxy.
# Errors: OSError when it cannot listen; ValueError for a proxy not on this PC's loopback.
def _registry_way(proxy: str) -> str:
    import socket
    import tempfile
    import threading
    from urllib.parse import urlsplit

    from harness.runtime import socket_path, windows_sandbox, winsock_unix

    if proxy in _ways:
        return _ways[proxy]
    u = urlsplit(proxy)
    if u.hostname not in ("127.0.0.1", "localhost") or not u.port:
        raise ValueError(f"the registry proxy {proxy} is not on this PC's loopback")
    folder = tempfile.mkdtemp(prefix="hx-reg-", dir=socket_path.SHORT_DIR)
    windows_sandbox.make_owner_only(folder)
    path = os.path.join(folder, "r.sock")
    srv = winsock_unix.unix_listen(path, 64)

    def pipe(a, b) -> None:
        try:
            while chunk := a.recv(65536):
                b.sendall(chunk)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                up = socket.create_connection(("127.0.0.1", u.port), timeout=10)
                up.settimeout(None)
            except OSError:
                conn.close()
                continue
            threading.Thread(target=pipe, args=(conn, up), daemon=True).start()
            threading.Thread(target=pipe, args=(up, conn), daemon=True).start()

    threading.Thread(target=serve, daemon=True, name="registry-way").start()
    _ways[proxy] = path
    return path


# Returns: argv(layout, inner) whose program is given the allow-listed part of the environment
#   its launcher is started with (the jail's own places, from rewrite_env, over it), as
#   confine.py's command is (windows_launch.allowed_env); ``ways_down`` and ``pipes`` as
#   confine_argv's.
# Errors: as argv, with RuntimeError when this PC cannot sandbox.
def argv_inheriting(layout: JailSpec, inner: Sequence[str],
                    listable: Sequence[str] = (), ways_down: bool = False,
                    pipes: bool = False) -> list[str]:
    if problem():
        raise RuntimeError(f"the Windows sandbox cannot be used here: {problem()}")
    made = build(layout, inner, listable=listable)
    if ways_down:
        made.lists_above()
    if pipes:
        made.plan["pipe_names"] = True
    made.plan["inherit_env"] = True
    made.plan["allowed_env"] = True
    made.plan["aliases"] = [list(a) for a in made.aliases]
    made.write_plan(None)
    _kept.append(made)
    if len(_kept) == 1:
        import atexit

        atexit.register(_close_kept)
    return list(made.argv)


def _close_kept() -> None:
    while _kept:
        with contextlib.suppress(Exception):
            _kept.pop().close()


# The job of each launch started by the broker, by the launcher's pid, so a pause, a resume or
# a stop of that pid reaches every process of the jail (harness.entries.broker._signal_tree).
_jobs: dict[int, str] = {}


# Records that the launcher ``pid`` holds the job ``job_name``.
def started(pid: int, job_name: str) -> None:
    _jobs[int(pid)] = job_name


# Returns: The job the launcher ``pid`` holds, or None for none known.
def job_of(pid: int) -> str | None:
    return _jobs.get(int(pid))


# Forgets the launcher ``pid`` (its run ended).
def ended(pid: int) -> None:
    _jobs.pop(int(pid), None)


SWEEP_MIN_AGE = 300


def _older_than(d: Path, seconds: float) -> bool:
    try:
        return time.time() - d.stat().st_mtime > seconds
    except OSError:
        return False


# Takes off what launchers that are no longer running left behind (each grant they recorded,
# their container profile) and removes their private folders: a launcher killed before it
# could clean up leaves its ledger. Run when the broker starts.
# Returns: How many launches were cleaned up.
def sweep(scratch_parent: str | None = None) -> int:
    parent = Path(scratch_parent) if scratch_parent else scratch_root()
    if sys.platform != "win32" or not parent.is_dir():
        return 0
    from harness.runtime import windows_launch

    done = 0
    for d in parent.iterdir():
        ledger = d / LEDGER_NAME
        if not d.is_dir():
            continue
        if ledger.exists():
            if windows_launch.undo_ledger(ledger, only_dead=True):
                file_lock.rmtree(d, ignore_errors=True)
                done += 1
        elif not (d / PLAN_NAME).exists() and _older_than(d, SWEEP_MIN_AGE):
            # (A launch under way has its folder before its plan: only an old one is left over.)
            file_lock.rmtree(d, ignore_errors=True)
    return done


# Returns: The launcher of ``made`` started (subprocess.Popen), its plan written naming the
#   handle of ``env_fd`` (a pipe's read end the broker writes the program's environment to), that
#   handle the only one it inherits besides its standard ones, and its job recorded for
#   ``job_of``. ``env`` is the launcher's own start environment (no token), with what Windows
#   needs to start a program added; stdio as subprocess.Popen takes them. No input
#   (subprocess.DEVNULL) is an empty pipe, not Windows' NUL device: a program reads its end at
#   once either way, but NUL is a character device, which Windows calls a terminal (isatty), so
#   a program asking whether it may prompt (mini-swe-agent at its limits) would prompt and fail,
#   where Linux's /dev/null is no terminal.
# Errors: OSError when it cannot be started.
def popen(made: WinJail, env_fd: int, *, env: dict[str, str], stdin, stdout, stderr):
    import msvcrt
    import subprocess

    empty = None
    if stdin == subprocess.DEVNULL:
        empty, w = os.pipe()
        os.close(w)
        stdin = empty
    handle = msvcrt.get_osfhandle(env_fd)
    os.set_handle_inheritable(handle, True)
    made.write_plan(handle)
    start_env = dict(env)
    for k in ("SystemRoot", "windir", "SystemDrive", "LOCALAPPDATA", "TEMP", "TMP"):
        if k in os.environ:
            start_env.setdefault(k, os.environ[k])
    start_env["PATH"] = os.pathsep.join(
        p for p in (os.path.dirname(made.plan["python"]),
                    os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32"))
        if p)
    info = subprocess.STARTUPINFO()
    info.lpAttributeList = {"handle_list": [handle]}
    try:
        proc = subprocess.Popen(made.argv, env=start_env, stdin=stdin, stdout=stdout,
                                stderr=stderr, close_fds=True, startupinfo=info,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                                | subprocess.CREATE_NO_WINDOW)
    finally:
        # Only the launcher was to inherit it; no later process of this one may.
        os.set_handle_inheritable(handle, False)
        if empty is not None:
            os.close(empty)
    started(proc.pid, made.job_name)
    return proc
