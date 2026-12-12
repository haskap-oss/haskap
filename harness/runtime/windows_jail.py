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
#   string naming Linux's fixed port is rewritten to it.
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
# The folders under the empty home Windows programs keep their settings in.
APPDATA_VARS = {"APPDATA": ("AppData", "Roaming"), "LOCALAPPDATA": ("AppData", "Local")}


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

    # The job holding every process of this launch (windows_sandbox.job_signal).
    @property
    def job_name(self) -> str:
        return "Local\\" + self.name

    # Returns: ``value`` with every named place a jail shows elsewhere (``aliases``, the
    #   longest first) replaced by where it really is on this PC.
    def rewrite(self, value: str) -> str:
        return _rewrite(value, self.aliases)

    # Returns: ``env`` with every value rewritten (``rewrite``), and, where it names none of
    #   them, the jail's own empty home, its application data folders and its temporary folder:
    #   on Linux the jail's $HOME is an empty tmpfs and /tmp its own, so a program that sets
    #   neither still lands in them; here the real home is not readable at all, so the empty
    #   one is named, as Windows programs look for it (USERPROFILE, APPDATA, TEMP).
    def rewrite_env(self, env: dict[str, str]) -> dict[str, str]:
        out = {k: self.rewrite(v) for k, v in env.items()}
        for k, v in self.setenv.items():
            out.setdefault(k, v)
        home = str(self.scratch / "home")
        for k in HOME_VARS:
            out.setdefault(k, home)
        for k, parts in APPDATA_VARS.items():
            out.setdefault(k, str(Path(home).joinpath(*parts)))
        for k in TEMP_VARS:
            out.setdefault(k, str(self.scratch / "tmp"))
        # What a Windows program needs to start at all, from this PC's own (never a person's
        # folder): the system folder and the program search path's system part.
        root = os.environ.get("SystemRoot", "C:\\Windows")
        out.setdefault("SystemRoot", root)
        out.setdefault("windir", root)
        out.setdefault("ComSpec", ntpath.join(root, "System32", "cmd.exe"))
        out.setdefault("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        return out

    # Writes the plan for the launcher, with the handle its program's environment is read
    #   from (None for none: the program then gets exactly ``plan["env"]``).
    def write_plan(self, env_handle: int | None = None) -> Path:
        plan = dict(self.plan, env_handle=env_handle)
        if env_handle is None:
            # No environment is sent: the program gets the jail's own, with its empty home, its
            # application data and temporary folders and what Windows needs (rewrite_env).
            plan["env"] = self.rewrite_env(dict(self.plan["env"]))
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


def _rewrite(value: str, aliases: list[tuple[str, str]]) -> str:
    if not aliases or ("/" not in value and "127.0.0.1" not in value
                       and "localhost" not in value):
        return value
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
    if plan.get("capabilities"):
        found.append("its container would be given capabilities (a network, a device)")
    if found:
        from harness.runtime.confine_check import ConfinementRefused

        raise ConfinementRefused("runtime", found)
    return argv


# Returns: The jail ``layout`` describes for ``inner`` on this PC (WinJail): its plan, its
#   private folders made under ``scratch_parent`` (default ``scratch_root``), and the launcher
#   command that starts it. ``home`` is the home the jail hides (default this user's);
#   ``python`` the trusted interpreter the launcher and the forwarder run with (default this
#   one; its own folder is granted read to the container for the forwarder).
# Errors: Unsupported for what Windows cannot give (nothing is left made).
def build(layout: JailSpec, inner: Sequence[str], *, home: str | None = None,
          scratch_parent: str | None = None, python: str | None = None,
          memory_mb: int | None = None, max_processes: int | None = None) -> WinJail:
    if layout.root is not None:
        raise Unsupported("a container's image as the jail's root has no Windows sandbox yet")
    if layout.forward is not None and (layout.forward.transparent
                                       or layout.forward.intercept is not None):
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
                      memory_mb, max_processes)
    except BaseException:
        file_lock.rmtree(scratch, ignore_errors=True)
        raise


# Returns: A free TCP port on this PC's loopback, for one launch's forwarder.
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _build(layout: JailSpec, inner: Sequence[str], home: str, scratch: Path, name: str,
           python: str, memory_mb: int | None, max_processes: int | None) -> WinJail:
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
        if access == "read":
            outer = [w for w, a in grants.items() if a == "write" and _within(key, w)
                     and w not in own]
            if outer:
                # Bound again read-only inside (or at) a writable bind: sealed. An allow below
                # an inherited write would add nothing, so it is a deny of every write and
                # delete there, and each folder on the way to it cannot be deleted or renamed,
                # so it cannot be moved away and replaced (as a Linux mount point cannot).
                root = max(outer, key=len)
                access = "seal"
                up = os.path.dirname(key)
                while _within(up, root) and _norm(up) != _norm(root):
                    grants.setdefault(up, "pin")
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
        else:
            raise Unsupported(f"the jail asks for {' '.join(g[:1])}, which has no Windows "
                              "sandbox form" + (" (a device: the GPU)" if op == "--dev-bind"
                                                else ""))
        i += 1
    for root, private in roots.items():
        aliases.setdefault(root, str(private))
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
        aliases[_named(layout.forward.inside)] = sock
        for host in ("127.0.0.1", "localhost"):
            aliases[f"{host}:{layout.forward.port}"] = f"{host}:{port}"
        if layout.forward.ca is not None:
            grant(str(layout.forward.ca), "read")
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
    # A hidden place is denied only where the jail could otherwise read it: inside a place it is
    # given, or one every container may read. Anywhere else an AppContainer reads nothing
    # already, and a deny would only rewrite the place's access list for nothing; for a large
    # folder (the home folder a confined check hides, holding the interpreter it is given) that
    # rewrite walks every file beneath it, for many seconds, at every launch.
    from harness.runtime import windows_sandbox

    for key in [k for k, a in grants.items() if a == "deny"]:
        given = any(_within(key, other) and _norm(other) != _norm(key)
                    for other, a in grants.items() if a != "deny")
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
    if not any(_within(chdir, p) for p, a in grants.items() if a not in ("deny", "attrs")):
        raise Unsupported(f"its working directory {layout.chdir} is not one it may use")
    run = [_rewrite(_named(a) if isinstance(a, os.PathLike) else str(a), ordered) for a in inner]
    if not run:
        raise Unsupported("it names no program to run")
    plan = {
        "name": name,
        "argv": run,
        "cwd": chdir,
        "grants": [[p, a] for p, a in grants.items()],
        "forward": forward,
        "python": python,
        "limits": {"memory_mb": memory_mb, "max_processes": max_processes},
        "ledger": str(scratch / LEDGER_NAME),
        "env": {k: _rewrite(v, ordered) for k, v in env.items()},
        "capabilities": [],
    }
    from harness.runtime import windows_launch

    plan_path = scratch / PLAN_NAME
    argv = [python, "-I", os.path.realpath(windows_launch.__file__), str(plan_path)]
    checked(argv, plan, home, scratch)
    return WinJail(argv=argv, plan=plan, scratch=scratch, name=name, aliases=ordered,
                   setenv=plan["env"], port=port)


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
#   macOS's Seatbelt has too), never read a ``hidden`` path inside one of those, and reach no
#   network (``net`` "none"), or only loopback ports its own processes listen on ("loopback":
#   the AppContainer reaches none of this PC's other programs there). It is given the
#   environment it is started with (the caller's, as confine.py's command inherits it), with
#   the jail's own home, application data and temporary folders. The private folder is removed
#   when this process ends.
# Errors: ValueError for a network Windows has no confined form of yet (the proxied registries,
#   or an open network: an AppContainer reaches the internet only with a capability no jail
#   is given); Unsupported for what the jail cannot give; ``missing``-style RuntimeError when
#   this PC cannot sandbox.
def confine_argv(argv: Sequence[str], writable: Sequence[str], *, net: str = "none",
                 hidden: Sequence[str] = (), readable: Sequence[str] = (), proxy: str = "",
                 indexes: Sequence[str] = ()) -> list[str]:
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
    return argv_inheriting(layout, list(argv))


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

    from harness.runtime import switchgate, windows_sandbox, winsock_unix

    if proxy in _ways:
        return _ways[proxy]
    u = urlsplit(proxy)
    if u.hostname not in ("127.0.0.1", "localhost") or not u.port:
        raise ValueError(f"the registry proxy {proxy} is not on this PC's loopback")
    folder = tempfile.mkdtemp(prefix="hx-reg-", dir=switchgate._SHORT_DIR)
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


# Returns: argv(layout, inner) whose program is given the environment its launcher is started
#   with (the jail's own places, from rewrite_env, over it), as confine.py's command is.
# Errors: as argv, with RuntimeError when this PC cannot sandbox.
def argv_inheriting(layout: JailSpec, inner: Sequence[str]) -> list[str]:
    if problem():
        raise RuntimeError(f"the Windows sandbox cannot be used here: {problem()}")
    made = build(layout, inner)
    made.plan["inherit_env"] = True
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
#   needs to start a program added; stdio as subprocess.Popen takes them.
# Errors: OSError when it cannot be started.
def popen(made: WinJail, env_fd: int, *, env: dict[str, str], stdin, stdout, stderr):
    import msvcrt
    import subprocess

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
    started(proc.pid, made.job_name)
    return proc
