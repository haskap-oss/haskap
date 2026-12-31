# harness/runtime/confine_check.py
# Purpose: Refuses to start agent-controlled execution where it cannot be confined, and probes confinement at run start.
# Used by: harness.cli, harness.documents.attachments, harness.entries.support, harness.install,
#   harness.local_llm.install, harness.local_llm.server and 15 other modules.
# The checks a start site calls before it starts something an agent controls, so it
# fails closed instead of running unconfined. Landlock sites (started through
# harness.runtime.confine: the terminal, the archive reader, checks, git in an
# agent-writable repository): require_confined
# refuses when Landlock is below MIN_CONFINEMENT, this machine has no seccomp network
# filter, or the kernel lacks seccomp user notification (confine_net's supervisor).
# bubblewrap sites (provider runtimes' sandboxes, catalog entries' jails): jailed checks
# a runtime's bwrap argument list. For `harness
# sandbox-check`: probe starts one confined process per network mode and checks what each
# sees of itself; jail_probe starts one process in a jail built as a catalog entry's is
# (harness.runtime.jail.argv) and asks it which secret paths and daemon sockets it reaches.
# Nothing here runs anything unconfined, but it protects only where a caller calls it.

from __future__ import annotations

import ctypes
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import confine

# What each start site is, in the words a refusal uses.
SITES = {
    "terminal": "an agent's terminal",
    "archive": "the archive reader",
    "check": "the target's tests or Haskap's check",
    "git": "git in a repository an agent can write",
    "runtime": "a provider runtime's sandbox",
    "run": "the run",
}
# Sites started through confine.py: each names its network, none included,
# and runs under a seccomp filter whose connection supervisor needs user
# notification (``confine_net``).
_CONFINED = ("terminal", "archive", "check", "git")

_SECCOMP_GET_ACTION_AVAIL = 2
_RET_USER_NOTIF = 0x7FC00000
_SECCOMP_NR = {"x86_64": 317, "aarch64": 277}
# Windows has no C library to load by name, and none of the seccomp it is used for here.
_libc = ctypes.CDLL(None, use_errno=True) if sys.platform != "win32" else None


# Raised when something an agent controls was not started because it could not be started
# confined. State: site (a SITES key or free text) and problems (the reasons).
class ConfinementRefused(RuntimeError):
    # Stores site and problems; the message names the site and every problem, and says nothing ran.
    def __init__(self, site: str, problems: list[str]):
        self.site, self.problems = site, list(problems)
        super().__init__(f"Haskap will not start {SITES.get(site, site)} unconfined: "
                         + "; ".join(self.problems)
                         + ". Nothing was run. See docs/reference/security.md (Platforms).")


# Whether the kernel offers seccomp user notification (SECCOMP_GET_ACTION_AVAIL for
# SECCOMP_RET_USER_NOTIF), which confine_net's connection supervisor needs.
# Returns: False on a machine other than x86_64 and aarch64.
def notify_available() -> bool:
    if _libc is None:                   # Windows: no seccomp
        return False
    nr = _SECCOMP_NR.get(os.uname().machine)
    if nr is None:
        return False
    action = ctypes.c_uint32(_RET_USER_NOTIF)
    return _libc.syscall(ctypes.c_long(nr), _SECCOMP_GET_ACTION_AVAIL, 0,
                         ctypes.byref(action)) == 0


# Returns why a tool may not start headless Chrome here; [] when it may. macOS: every
# same-user control (problems("check")) and every control again under the Chrome tool policy
# (macos_seatbelt.chrome_probe); webgl: under the
# WebGL variant. Elsewhere [] (Chrome runs in the bubblewrap view there;
# nothing changes).
def chrome_problems(webgl: bool = False) -> list[str]:
    if sys.platform != 'darwin':
        return []
    from harness.platform.macos import macos_seatbelt
    found = problems('check')
    _, more = macos_seatbelt.chrome_probe(webgl=webgl)
    return [*found, *more]


# Returns why site cannot be started confined here; empty when it can.
# Not Linux: refused. Otherwise Landlock at least MIN_CONFINEMENT; for the confine.py sites (_CONFINED) also a seccomp
# network filter for this machine and seccomp user notification; for "git" also
# git_problems.
def problems(site: str) -> list[str]:
    from harness.record.events import MIN_CONFINEMENT

    if sys.platform == 'darwin':
        from harness.platform.macos import macos_seatbelt
        _, found = macos_seatbelt.probe()
        return [*found, *(git_problems() if site == 'git' else [])]
    if sys.platform == "win32":
        # Windows: confine.py's command is a jail of its own there (windows_jail.confine_argv),
        # usable once the AppContainer and job pass every control (harness.entries.support's
        # cached readiness, checked again after a failure).
        from harness.entries import support

        why = support.windows_readiness()
        return [why] if why else [*(git_problems() if site == "git" else [])]
    if not sys.platform.startswith("linux"):
        return [("this platform is not Linux; Haskap confines agents with Linux's Landlock, "
                "seccomp and namespaces only")]
    out: list[str] = []
    have = confine.abi()
    if have < MIN_CONFINEMENT:
        out.append(f"the kernel offers Landlock ABI {have}, and {MIN_CONFINEMENT} or later is "
                   "needed (Linux 6.12 or later, with Landlock enabled)")
    machine = os.uname().machine
    if site in _CONFINED and machine not in confine._SECCOMP_ARCH:
        out.append(f"there is no seccomp network filter for this machine ({machine})")
    if site in _CONFINED and not notify_available():
        out.append("the kernel does not offer seccomp user notification, which checks each "
                   f"connection {SITES.get(site, site)} makes")
    if site == "git":
        out += git_problems()
    return out


# Returns host_git.version_problem() as a one-item list (a git too old for one of the
# protections host_git relies on), or [] when there is none.
def git_problems() -> list[str]:
    from harness.runtime import host_git

    why = host_git.version_problem()
    return [why] if why else []


# Raises ConfinementRefused(site, problems) unless problems(site) is empty.
def require_confined(site: str) -> None:
    found = problems(site)
    if found:
        raise ConfinementRefused(site, found)


# Checks that argv starts a provider runtime inside a bubblewrap sandbox of its own.
# Returns: argv unchanged when every check passes.
# Errors: ConfinementRefused("runtime", ...) when argv[0] is not named bwrap, or it lacks
#   --unshare-pid, --unshare-ipc, --die-with-parent, "--tmpfs $HOME" or a "--", or it
#   binds "/" onto "/", or it binds writable (or as an --overlay's upper or work folder)
#   anything under the toolchains' root but an entry's cache or staging folders, or a folder
#   holding that root once files were shared (harness.entries.shared_files.writable_refusal).
# A structural check of an argument list Haskap built: flags are looked for among bwrap's
# options only (before the first "--"; the command's own arguments cannot satisfy a
# check), and only $HOME is checked, not the account's own home (the runtime sandbox
# shows the host's system places only, host_view.runtime_args).
def jailed(argv: list[str]) -> list[str]:
    found: list[str] = []
    # A transparent way out starts bubblewrap from harness.platform.linux.netjail, which only makes
    # the jail's network first (python -I netjail.py TCP DNS [--whois] -- BWRAP ...): what
    # follows it is checked as any jail.
    from harness.platform.linux import netjail

    # A jail that runs another machine's programs starts from harness.runtime.binfmt_jail,
    # which only registers its emulators first (python -I binfmt_jail.py MACHINE=EMULATOR...
    # -- JAIL...): what follows it is checked as any jail. (A machine's copy of Haskap,
    # harness.entries.remote, holds no such launcher: its jails never start from one.)
    try:
        from harness.runtime import binfmt_jail
        emulating = binfmt_jail.__file__
    except ImportError:
        emulating = None
    if emulating and len(argv) > 4 and argv[1:3] == ["-I", emulating] and "--" in argv:
        at = argv.index("--")
        if at > 3 and all("=" in a for a in argv[3:at]):
            jailed(argv[at + 1:])
            return argv
    # (Its native form, haskap-helper NETJAIL TCP DNS ..., where the jail is given one:
    # harness.runtime.jail.Forward.helper.)
    native = len(argv) > 4 and argv[1] == netjail.__file__ and Path(argv[0]).name == "haskap-helper"
    if native or (len(argv) > 5 and argv[1:3] == ["-I", netjail.__file__]):
        at = 4 if native else 5
        while len(argv) > at and argv[at] in ("--whois", "--ports"):
            at += 1 if argv[at] == "--whois" else 2
        if len(argv) > at and argv[at] == "--":
            jailed(argv[at + 1:])
            return argv
    if not argv or Path(argv[0]).name != "bwrap":
        found.append(f"it would start {argv[0] if argv else 'nothing'!r}, not bubblewrap")
    else:
        opts = argv[:argv.index("--")] if "--" in argv else argv
        pairs = list(zip(opts, opts[1:], opts[2:], strict=False))
        for flag in ("--unshare-pid", "--unshare-ipc", "--die-with-parent"):
            if flag not in opts:
                found.append(f"its sandbox lacks {flag}")
        if any(op in ("--bind", "--ro-bind", "--dev-bind") and src == "/" and dest == "/"
               for op, src, dest in pairs):
            found.append("its sandbox shows the host's whole root")
        # Nothing under the toolchains' root is writable in a jail but an entry's cache and
        # staging folders, nor a folder holding it once files were shared: an installation's
        # files may be hard links shared with others (harness.entries.shared_files).
        from harness.entries.shared_files import WRITABLE_BINDS, writable_refusal

        for op, src, dest in pairs:
            # (--overlay UPPER WORK DEST: its upper and work folders are written.)
            for at in ((src,) if op in WRITABLE_BINDS else
                       (src, dest) if op == "--overlay" else ()):
                why = writable_refusal(at)
                if why:
                    found.append(why)
        home = str(Path(os.path.expanduser("~")))
        if not any(a == "--tmpfs" and b == home for a, b in itertools.pairwise(opts)):
            found.append(f"the home directory {home} is not hidden in it")
        if "--" not in argv:
            found.append("its command is not separated from the sandbox's options")
    if found:
        raise ConfinementRefused("runtime", found)
    return argv


# --------------------------------------------------------------------------
# The confinement probe: one process started through each kind of confinement
# --------------------------------------------------------------------------

# Run as the confined command (standard library only): what it sees of its
# own confinement, as JSON.
_PROBE = r"""
import json, os, sys
out = {}
for line in open("/proc/self/status").read().splitlines():
    k, _, v = line.partition(":")
    if k in ("NoNewPrivs", "Seccomp"):
        out[k] = v.strip()
try:
    open(os.path.join(sys.argv[1], "probe"), "w").close()
    out["write_outside"] = "allowed"
except PermissionError:
    out["write_outside"] = "refused"
except OSError as e:
    out["write_outside"] = "error %d" % e.errno
print(json.dumps(out))
"""
# Each mode: confine.py's options. Registry-only needs a loopback proxy
# address; the probe connects nowhere.
_MODES = (("none", ["--no-network"]), ("registries", ["--registries", "http://127.0.0.1:9"]),
          ("open", ["--open"]))
PROBE_TIMEOUT = 30


# Starts the probe through confine.py once per network mode (none, registries, open), in
# parallel, and checks what each reports of itself: no_new_privs set, Seccomp in filter
# mode, and a write outside its writable place refused.
# Returns: (summary, []) when all pass; ("", problems) otherwise, including
#   problems("terminal") and git_problems(), which are checked first. `harness
#   sandbox-check` reports the sandbox not contained when problems is not empty.
# Side effects: Creates and removes a temporary directory; starts three processes.
def probe() -> tuple[str, list[str]]:
    from concurrent.futures import ThreadPoolExecutor

    if sys.platform == 'darwin':
        from harness.platform.macos import macos_seatbelt
        summary, found = macos_seatbelt.probe()
        found = [*found, *git_problems()]
        return ('', found) if found else (summary, [])

    # Every run works on git repositories: a git that cannot keep its
    # protections refuses the run here, before any agent.
    found = problems("terminal") + git_problems()
    if found:
        return "", found
    with tempfile.TemporaryDirectory(prefix="haskap-confine-probe-") as t, \
            ThreadPoolExecutor(max_workers=len(_MODES)) as pool:
        results = list(pool.map(lambda m: _probe_one(*m, Path(t) / m[0]), _MODES))
    for (mode, _flags), bad in zip(_MODES, results, strict=True):
        found += [f"{mode}: {b}" for b in bad]
    if found:
        return "", found
    return ("Landlock ABI {}; seccomp user notification; confined and checked: {}".format(
        confine.abi(), ", ".join(m for m, _ in _MODES)), [])


# Runs _PROBE once through confine.py with flags, writable only in root/own (its cwd).
# Returns: The problems found: it did not start or exit 0 with JSON, no_new_privs or the
#   seccomp filter missing, or a write to root/outside not refused (or the file exists).
# Side effects: Creates root/own and root/outside; runs a process for up to PROBE_TIMEOUT
#   seconds.
def _probe_one(mode: str, flags: list[str], root: Path) -> list[str]:
    mine, outside = root / "own", root / "outside"
    mine.mkdir(parents=True)
    outside.mkdir()
    argv = [sys.executable, *confine.PYTHON_FLAGS, str(confine.START_PY),
            "--write", str(mine), *flags, "--",
            sys.executable, *confine.PYTHON_FLAGS, "-c", _PROBE, str(outside)]
    from harness.runtime.run_env import subprocess_env

    try:
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT,
                           check=False, stdin=subprocess.DEVNULL, cwd=str(mine),
                           env=subprocess_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"the confined probe did not start ({exc})"]
    try:
        got = json.loads((p.stdout.strip().splitlines() or ["{}"])[-1])
    except ValueError:
        got = {}
    if p.returncode != 0 or not got:
        why = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1]
        return [f"the confined probe did not run ({why[:300]})"]
    bad = []
    if got.get("NoNewPrivs") != "1":
        bad.append("no_new_privs is not set")
    if got.get("Seccomp") != "2":
        bad.append("no seccomp filter")
    if got.get("write_outside") != "refused" or (outside / "probe").exists():
        bad.append(f"a write outside its places was {got.get('write_outside')}")
    return bad


# --------------------------------------------------------------------------
# The jail probe: what a catalog entry's jail reaches
# --------------------------------------------------------------------------

# Run in the jail (standard library only): for each path of the JSON file argv[1] names
# ([paths, sockets]), what it finds there, as JSON. A path: "hidden" (not there), "masked"
# (there but empty: an empty folder or file put over it), "denied" (refused by the jail's
# policy, or not something it can open) or "reachable" (a folder with entries, or a file
# with content). A socket: "hidden", "inert" (there, but nothing answers) or "reachable"
# (it accepted a connection). Never more than one byte of a file is read; nothing is printed
# of what it holds.
_JAIL_PROBE = r"""
import json, os, socket, sys
paths, sockets = json.load(open(sys.argv[1], encoding="utf-8"))
def place(p):
    try:
        if os.path.isdir(p):
            return "reachable" if os.listdir(p) else "masked"
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0))
        try:
            return "reachable" if os.read(fd, 1) else "masked"
        finally:
            os.close(fd)
    except (FileNotFoundError, NotADirectoryError):
        return "hidden"
    except OSError:
        return "denied"
def sock(s):
    if not os.path.lexists(s):
        return "hidden"
    try:
        c = socket.socket(socket.AF_UNIX)
        c.settimeout(5)
        c.connect(s)
        c.close()
        return "reachable"
    except OSError:
        return "inert"
procs = sum(1 for d in os.listdir("/proc") if d.isdigit()) if os.path.isdir("/proc") else -1
print(json.dumps({"paths": {p: place(p) for p in paths},
                  "sockets": {s: sock(s) for s in sockets}, "processes": procs}))
"""
JAIL_PROBE_TIMEOUT = 60


# A jail_probe's findings: ``paths`` and ``sockets`` map each probed path to what the jail
# found (_JAIL_PROBE's words); ``processes`` is how many it could see (-1 without /proc);
# ``problems`` says why the jail is not contained (a reachable path or socket, or a jail that
# could not be built or did not answer), empty when it is.
@dataclass
class JailFindings:

    paths: dict[str, str] = field(default_factory=dict)
    sockets: dict[str, str] = field(default_factory=dict)
    processes: int = -1
    problems: list[str] = field(default_factory=list)


# Starts _JAIL_PROBE in a jail built as a catalog entry's is (harness.runtime.jail.argv: on
# Linux bubblewrap with the host's system places only and an empty home, on macOS the
# Seatbelt policy, on Windows the AppContainer), given only a scratch folder of its own and
# no network, and asks it which of ``paths`` (default sandbox.secret_paths()) and
# ``sockets`` (default sandbox.DAEMON_SOCKETS) it reaches.
# Returns: The JailFindings.
# Side effects: Creates and removes a temporary folder; runs one jailed process for up to
#   JAIL_PROBE_TIMEOUT seconds.
def jail_probe(paths=None, sockets=None) -> JailFindings:
    from harness.runtime import jail, sandbox
    from harness.runtime.run_env import subprocess_env

    paths = [str(p) for p in (sandbox.secret_paths() if paths is None else paths)]
    sockets = [str(s) for s in (sandbox.DAEMON_SOCKETS if sockets is None else sockets)]
    if sys.platform in ("darwin", "win32"):
        # Haskap's own interpreter, readable in every jail there (as the broker's forwarder).
        python = sys.executable
    else:
        python = next((c for c in ("/usr/bin/python3", "/usr/local/bin/python3")
                       if os.access(c, os.X_OK)), "")
        if not python:
            return JailFindings(problems=[("no system python3 (/usr/bin/python3) to run the "
                                           "probe in an entry's jail")])
    with tempfile.TemporaryDirectory(prefix="haskap-jail-probe-") as t:
        work = Path(t).resolve()
        (work / "probe.py").write_text(_JAIL_PROBE, encoding="utf-8")
        (work / "probe.json").write_text(json.dumps([paths, sockets]), encoding="utf-8")
        layout = jail.JailSpec(chdir=work, mounts=(("--unshare-net",), jail.rw(work)))
        try:
            argv = jail.argv(layout, [python, "-I", str(work / "probe.py"),
                                      str(work / "probe.json")],
                             missing=ConfinementRefused("runtime", [
                                 ("no jail can be made here (on Linux: bubblewrap, bwrap, is "
                                  "not installed)")]))
            p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=JAIL_PROBE_TIMEOUT,
                               check=False, stdin=subprocess.DEVNULL,
                               env=subprocess_env(harness_tools=False))
        except ConfinementRefused as exc:
            return JailFindings(problems=list(exc.problems))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return JailFindings(problems=[f"an entry's jail could not be started ({exc})"])
    try:
        got = json.loads((p.stdout.strip().splitlines() or ["{}"])[-1])
    except ValueError:
        got = {}
    if p.returncode != 0 or not isinstance(got, dict) or "paths" not in got:
        why = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1]
        return JailFindings(problems=[f"the probe in an entry's jail did not run ({why[:300]})"])
    out = JailFindings(paths={k: str(v) for k, v in got["paths"].items()},
                       sockets={k: str(v) for k, v in (got.get("sockets") or {}).items()},
                       processes=int(got.get("processes", -1)))
    out.problems = ([f"{k} is reachable in an entry's jail"
                     for k, v in out.paths.items() if v == "reachable"]
                    + [f"{k} accepts a connection from an entry's jail"
                       for k, v in out.sockets.items() if v == "reachable"])
    return out


# --------------------------------------------------------------------------
# Where commands come from: PATH, and snaps
# --------------------------------------------------------------------------

SNAP_ROOTS = ("/snap", "/var/lib/snapd")
SNAP_LAUNCHER = "/usr/bin/snap"


# Whether path is a snap's command: under /snap or /var/lib/snapd, as given or resolved,
# or resolving to the snap launcher /usr/bin/snap.
def is_snap(path: str | Path) -> bool:
    p = str(path)
    if any(p == r or p.startswith(r + "/") for r in SNAP_ROOTS):
        return True
    try:
        real = os.path.realpath(p)
    except OSError:
        return False
    return real == SNAP_LAUNCHER or any(real.startswith(r + "/") for r in SNAP_ROOTS)


# Returns the refusal text for a tool name at path that is a snap, or "" when it is not one.
def snap_refusal(name: str, path: str | Path) -> str:
    if not is_snap(path):
        return ""
    from harness import desktop_host

    # Behind a desktop app the fix is the app's rebuild, not a command (harness.desktop_host).
    return desktop_host.replace(
        f"{name} is a snap ({path}); snaps cannot run inside Haskap's sandbox (they need "
        "snapd, its socket and set-user-ID start-up, none of which a sandbox shows). "
        f"Install a non-snap build of {name} or use the pinned toolchain "
        "(./setup.sh install)", "install")


# --------------------------------------------------------------------------
# Platforms: what was verified, and where
# --------------------------------------------------------------------------

VERIFIED = {"system": "Ubuntu 26.04.1 LTS", "kernel": "7.0", "bwrap": "0.11.1",
            "landlock": 8, "machine": "x86_64"}
UNVERIFIED = (
    "other Linux distributions (Debian, Fedora, Arch and others)",
    "kernels without seccomp user notification, or with Landlock below ABI 6: refused",
    "Nix and Guix (their tools lie outside /usr: refused unless HASKAP_SANDBOX_WHOLE_ROOT is set)",
    "WSL, containers, and machines other than x86_64",
    "macOS and Windows: not supported (refused: no Landlock or namespaces)",
)
RESTRICTIONS = (
    "snap-installed commands do not run inside a run (/snap/bin is not on its PATH)",
    ("the host's pip and uv configuration (/etc/pip.conf, ~/.config/pip, /etc/uv) is not read: "
    "set HASKAP_PYTHON_INDEX, HASKAP_PYTHON_EXTRA_INDEX and HASKAP_PYTHON_TRUSTED_HOST"),
    ("only /usr, a list of /etc entries and Chrome's folder (/opt/google/chrome) of the host are "
    "shown; other software under /opt is not"),
)


# Describes this machine in the terms of VERIFIED, plus seccomp_notify.
# Returns: A dict; system is "" when /etc/os-release is unreadable, bwrap is "" when not
#   found and "?" when its version cannot be read.
# Side effects: Runs "bwrap --version" (10 s timeout) when bwrap is found.
def host() -> dict:
    if sys.platform == 'darwin':
        from harness.platform.macos import macos_seatbelt
        summary, found = macos_seatbelt.probe()
        return {'system':'macOS', 'kernel':os.uname().release, 'bwrap':'',
                'landlock':0, 'machine':os.uname().machine, 'seccomp_notify':False,
                'native_confinement':summary, 'problems':found}
    system = ""
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                system = line.partition("=")[2].strip().strip('"')
    except OSError:
        pass
    bwrap = ""
    found = shutil.which("bwrap", path=os.environ.get("PATH", "") + os.pathsep + "/usr/bin")
    if found:
        try:
            from harness.runtime.run_env import subprocess_env

            bwrap = subprocess.run([found, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=10, check=False, env=subprocess_env()
                                   ).stdout.split()[-1]
        except (OSError, subprocess.SubprocessError, IndexError):
            bwrap = "?"
    return {"system": system, "kernel": os.uname().release, "bwrap": bwrap,
            "landlock": confine.abi(), "machine": os.uname().machine,
            "seccomp_notify": notify_available()}


# Returns the lines sandbox-check prints about the platform: this machine, whether it
# matches VERIFIED, the UNVERIFIED platforms and the known RESTRICTIONS.
def platform_report() -> list[str]:
    h = host()
    if sys.platform == 'darwin':
        return [f"this machine: macOS {h['kernel']}, {h['machine']}",
                h['native_confinement'] or '; '.join(h['problems']),
                'native open terminal egress and browser isolation remain unavailable']
    same = (h["system"] == VERIFIED["system"] and h["machine"] == VERIFIED["machine"]
            and h["kernel"].startswith(VERIFIED["kernel"] + ".") and h["bwrap"] == VERIFIED["bwrap"]
            and h["landlock"] >= VERIFIED["landlock"])
    v = VERIFIED
    out = [(f"this machine: {h['system'] or 'unknown system'}, kernel {h['kernel']}, "
           f"bwrap {h['bwrap'] or 'not installed'}, Landlock ABI {h['landlock']}, "
           f"seccomp user notification {'yes' if h['seccomp_notify'] else 'no'}, {h['machine']}"),
           f"verified on: {v['system']}, kernel {v['kernel']}, bwrap {v['bwrap']}, Landlock ABI "
           f"{v['landlock']}, {v['machine']}"
           + (" (this machine)" if same else "; this machine is NOT the one verified")]
    out += [f"not verified: {u}" for u in UNVERIFIED]
    out += [f"known restriction: {r}" for r in RESTRICTIONS]
    return out
