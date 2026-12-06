# harness/runtime/confine_check.py
# Purpose: Refuses to start agent-controlled execution where it cannot be confined, and probes confinement at run start.
# Used by: harness.runtime.untrusted, harness.runtime.sandbox, harness.runtime.host_git,
#   harness.runtime.host_view, harness.agents.confined_terminal, harness.agents.confined_tools,
#   harness.agents.archive_tool, harness.cli, harness.documents.attachments,
#   harness.specialists.browser, harness.subscription.claude_code,
#   harness.subscription.codex_runtime, harness.subscription.kimi_server.
# The checks a start site calls before it starts something an agent controls, so it
# fails closed instead of running unconfined. Landlock sites (started through
# harness.runtime.confine: the terminal, the file editor, the archive reader, checks,
# documentation examples, git in an agent-writable repository): require_confined
# refuses when Landlock is below MIN_CONFINEMENT, this machine has no seccomp network
# filter, or the kernel lacks seccomp user notification (confine_net's supervisor).
# bubblewrap sites (the browser checks' sandbox, provider runtimes' sandboxes):
# bwrap_problems refuses without bwrap or, for the browser, when host_view.refusal
# refuses the host; jailed checks a runtime's bwrap argument list. probe starts one
# confined process per network mode at run start and checks what each sees of itself.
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
from pathlib import Path

from harness.runtime import confine

# What each start site is, in the words a refusal uses.
SITES = {
    "terminal": "an agent's terminal",
    "editor": "an agent's file editor",
    "archive": "the archive reader",
    "check": "the target's tests or Haskap's check",
    "doc-example": "a documentation example",
    "git": "git in a repository an agent can write",
    "browser": "the browser checks' sandbox",
    "runtime": "a provider runtime's sandbox",
    "run": "the run",
}
# Sites started through confine.py: each names its network, none included,
# and runs under a seccomp filter whose connection supervisor needs user
# notification (``confine_net``).
_CONFINED = ("terminal", "editor", "archive", "check", "doc-example", "git")

_SECCOMP_GET_ACTION_AVAIL = 2
_RET_USER_NOTIF = 0x7FC00000
_SECCOMP_NR = {"x86_64": 317, "aarch64": 277}
_libc = ctypes.CDLL(None, use_errno=True)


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
    nr = _SECCOMP_NR.get(os.uname().machine)
    if nr is None:
        return False
    action = ctypes.c_uint32(_RET_USER_NOTIF)
    return _libc.syscall(ctypes.c_long(nr), _SECCOMP_GET_ACTION_AVAIL, 0,
                         ctypes.byref(action)) == 0


# Why the browser specialist stays refused on macOS although headless Chrome renders under
# the native Chrome tool policy (macos_seatbelt.chrome_rules): its sandbox is built from
# bubblewrap (worker_argv in harness.specialists.browser), whose private network namespace
# gives the application under test and the browser a loopback of their own, joined by the
# testing terminals. Seatbelt has no network namespace: the application's port would be on
# the Mac's own loopback, reachable by every local process, and nothing of that sandbox has a
# Seatbelt port yet.
NATIVE_BROWSER_REASON = ("the browser checks' sandbox needs a private network namespace "
                         "(bubblewrap) for the application and the browser, which macOS "
                         "Seatbelt cannot provide; headless Chrome itself renders under the "
                         "native Chrome tool policy, but the browser specialist has no "
                         "Seatbelt port")


# Returns why a tool may not start headless Chrome here; [] when it may. macOS: every
# same-user control (problems("check")) and every control again under the Chrome tool policy
# (macos_seatbelt.chrome_probe, through the run's executor inside a run); webgl: under the
# WebGL variant (the CAD viewer). Elsewhere [] (Chrome runs in the bubblewrap view there;
# nothing changes).
def chrome_problems(webgl: bool = False) -> list[str]:
    if sys.platform != 'darwin':
        return []
    from harness.runtime import macos_exec, macos_seatbelt
    found = problems('check')
    if os.environ.get(macos_exec.AUTH_ENV):
        _, more = macos_exec.probe(chrome="webgl" if webgl else True)
    else:
        _, more = macos_seatbelt.chrome_probe(webgl=webgl)
    return [*found, *more]


# Returns why site cannot be started confined here; empty when it can.
# Not Linux: refused. "browser" and "runtime": bwrap_problems only. Every other site:
# Landlock at least MIN_CONFINEMENT; for the confine.py sites (_CONFINED) also a seccomp
# network filter for this machine and seccomp user notification; for "git" also
# git_problems.
def problems(site: str) -> list[str]:
    from harness.record.events import MIN_CONFINEMENT

    if sys.platform == 'darwin':
        from harness.runtime import macos_exec, macos_seatbelt
        _, found = macos_exec.probe() if os.environ.get(macos_exec.AUTH_ENV) else macos_seatbelt.probe()
        if site == 'browser':
            return [*found, NATIVE_BROWSER_REASON]
        return [*found, *(git_problems() if site == 'git' else [])]
    if not sys.platform.startswith("linux"):
        return [("this platform is not Linux; Haskap confines agents with Linux's Landlock, "
                "seccomp and namespaces only")]
    out: list[str] = []
    if site in ("browser", "runtime"):
        return bwrap_problems(view=site == "browser")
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


# Returns why a bubblewrap sandbox cannot be made as Haskap needs it here: bwrap not on
# PATH, or (view True) host_view.refusal's reason.
# Inputs: view False for a provider runtime's sandbox, which gets the allow-list whatever
#   the host's tools are (host_view.runtime_args), so host_view.refusal is ignored.
# It does not test that bwrap can create namespaces (sandbox.available does).
def bwrap_problems(*, view: bool = True) -> list[str]:
    from harness.runtime import host_view

    if not shutil.which("bwrap", path=os.environ.get("PATH", "")):
        return ["bubblewrap (bwrap) is not installed: install the `bubblewrap` package"]
    why = host_view.refusal()
    return [why] if why and view else []


# Checks that argv starts a provider runtime inside a bubblewrap sandbox of its own.
# Returns: argv unchanged when every check passes.
# Errors: ConfinementRefused("runtime", ...) when argv[0] is not named bwrap, or it lacks
#   --unshare-pid, --unshare-ipc, --die-with-parent, "--tmpfs $HOME" or a "--", or it
#   binds "/" onto "/".
# A structural check of an argument list Haskap built: flags are looked for among bwrap's
# options only (before the first "--"; the command's own arguments cannot satisfy a
# check), and only $HOME is checked, not the account's own home (the runtime sandbox
# shows the host's system places only, host_view.runtime_args).
def jailed(argv: list[str]) -> list[str]:
    found: list[str] = []
    # A transparent way out starts bubblewrap from harness.runtime.netjail, which only makes
    # the jail's network first (python -I netjail.py TCP DNS [--whois] -- BWRAP ...): what
    # follows it is checked as any jail.
    from harness.runtime import netjail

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
    if len(argv) > 5 and argv[1:3] == ["-I", netjail.__file__]:
        at = 5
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
        home = str(Path(os.path.expanduser("~")))
        if not any(a == "--tmpfs" and b == home for a, b in itertools.pairwise(opts)):
            found.append(f"the home directory {home} is not hidden in it")
        if "--" not in argv:
            found.append("its command is not separated from the sandbox's options")
    if found:
        raise ConfinementRefused("runtime", found)
    return argv


# --------------------------------------------------------------------------
# The run's probe: one process started through each kind of confinement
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
# This process's probe summary, once it passed (``harness.cli``): what the
# run's first record says of its confinement (``run_start.confinement``).
LAST_PROBE = ""


# Starts the probe through confine.py once per network mode (none, registries, open), in
# parallel, and checks what each reports of itself: no_new_privs set, Seccomp in filter
# mode, and a write outside its writable place refused.
# Returns: (summary, []) when all pass; ("", problems) otherwise, including
#   problems("terminal") and git_problems(), which are checked first. harness.cli
#   refuses the run when problems is not empty.
# Side effects: Creates and removes a temporary directory; starts three processes.
def probe() -> tuple[str, list[str]]:
    from concurrent.futures import ThreadPoolExecutor

    if sys.platform == 'darwin':
        from harness.runtime import macos_exec, macos_seatbelt
        summary, found = macos_exec.probe() if os.environ.get(macos_exec.AUTH_ENV) else macos_seatbelt.probe()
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
#   seconds with HASKAP_CONFINE_NET removed from its environment.
def _probe_one(mode: str, flags: list[str], root: Path) -> list[str]:
    mine, outside = root / "own", root / "outside"
    mine.mkdir(parents=True)
    outside.mkdir()
    argv = [sys.executable, *confine.PYTHON_FLAGS, str(confine.CONFINE_PY),
            "--write", str(mine), *flags, "--",
            sys.executable, *confine.PYTHON_FLAGS, "-c", _PROBE, str(outside)]
    from harness.runtime.run_env import subprocess_env

    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=PROBE_TIMEOUT,
                           check=False, stdin=subprocess.DEVNULL, cwd=str(mine),
                           env=subprocess_env({k: v for k, v in os.environ.items()
                                               if k != confine.ENV_NET}))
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


# Reduces PATH entries to absolute, non-snap places the sandbox shows (shown(resolved
# path) -> bool), dropping empty and repeated entries silently.
# Returns: (kept entries in order, a note for each relative, snap or hidden entry dropped).
def filter_path(entries: list[str], shown) -> tuple[list[str], list[str]]:
    kept: list[str] = []
    notes: list[str] = []
    for e in entries:
        if not e or e in kept:
            continue
        if not os.path.isabs(e):
            notes.append(f"{e}: a relative PATH entry is not used in a sandbox")
        elif is_snap(e):
            notes.append(f"{e}: snaps' commands; snaps cannot run inside the sandbox")
        elif not shown(Path(os.path.realpath(e))):
            notes.append(f"{e}: not shown inside the sandbox")
        else:
            kept.append(e)
    return kept, notes


# Set by the sandbox's supervisor: the PATH entries it dropped, with why (JSON).
PATH_NOTES_ENV = "HASKAP_PATH_DROPPED"


# Returns the dropped-PATH notes the supervisor handed in (PATH_NOTES_ENV, a JSON list);
# [] when unset, not JSON, or not a list.
def path_notes() -> list[str]:
    try:
        got = json.loads(os.environ.get(PATH_NOTES_ENV) or "[]")
    except ValueError:
        return []
    return [str(x) for x in got] if isinstance(got, list) else []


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
        from harness.runtime import macos_exec, macos_seatbelt
        summary, found = macos_exec.probe() if os.environ.get(macos_exec.AUTH_ENV) else macos_seatbelt.probe()
        return {'system':'macOS', 'kernel':os.uname().release, 'bwrap':'',
                'landlock':0, 'machine':os.uname().machine, 'seccomp_notify':False,
                'native_confinement':summary, 'problems':found}
    system = ""
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                system = line.partition("=")[2].strip().strip('"')
    except OSError:
        pass
    bwrap = ""
    found = shutil.which("bwrap", path=os.environ.get("PATH", "") + os.pathsep + "/usr/bin")
    if found:
        try:
            from harness.runtime.run_env import subprocess_env

            bwrap = subprocess.run([found, "--version"], capture_output=True, text=True,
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
