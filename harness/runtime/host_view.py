# harness/runtime/host_view.py
# Purpose: The allow-list of host system places a sandbox shows read-only, and the credential folders it hides.
# Used by: harness.runtime.sandbox, harness.runtime.confine_check, harness.subscription.claude_code,
#   harness.subscription.codex_runtime, harness.subscription.kimi_server, and 1 other module.
# What of the host's filesystem a bubblewrap sandbox shows: an allow-list. A source build's
# jail (harness.runtime.sandbox) starts from an empty root made read-only at the end (seal), so
# the rest of the host (/opt, /srv, /var, other people's homes) is not shown. This module
# adds, read-only: SYSTEM_DIRS (/usr and the links or directories beside it), the /sys
# places in SYS (the CPUs' count and topology), the /etc entries in ETC, RESOLVER (with a network), CHROME (Playwright's chrome channel looks
# there; on a Mac mac_chrome and on Windows windows_chrome, the signature-verified Chrome's
# folder alone), and, when the caller passes them, a passwd and group naming only root, this user
# and nobody (identity_files); otherwise the host's own.
# The sandbox itself adds /proc, a minimal /dev and the paths its caller names. Every CREDENTIAL_DIRS entry that the view would show is replaced whole by an
# empty tmpfs, remounted read-only last, so a secret under an unlisted name is hidden too:
# under the allow-list that is the private-key folders under /etc/ssl and /etc/pki; with
# the whole root shown, all of them that exist.
# Fallback: a host whose basic tools (TOOLS) lie outside the system places (Nix, Guix) is
# refused (refusal) unless WHOLE_ROOT_ENV is set to a reason; then the sandbox binds the
# whole root read-only, credential folders still hidden, says so in VIEW_ENV, and the run
# records it (run_start.host_view). A basic tool that is a snap is refused either way.

from __future__ import annotations

import glob
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.platform != "win32":
    import grp
    import pwd

# Set (to the reason, or 1) to bind the host's whole root read-only again.
WHOLE_ROOT_ENV = "HASKAP_SANDBOX_WHOLE_ROOT"
# Set inside a sandbox by the supervisor: ALLOWLIST, or WHOLE_ROOT + ": why".
VIEW_ENV = "HASKAP_SANDBOX_VIEW"
ALLOWLIST = "system places only"
WHOLE_ROOT = "whole root (fallback)"

SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32")
# Of /sys, only these, each with why a tool started in a run reads it (the rest of /sys, its
# devices, networks and kernel, is not shown).
SYS = (
    ("/sys/devices/system/cpu", ("the CPUs a program may use, their count and topology "
                                 "(possible, online: tcmalloc in MediaPipe stops without "
                                 "them; OpenMP and jemalloc size their threads by them), as "
                                 "/proc/cpuinfo already says")),
)

# Each with why a tool started in a run reads it. A glob names a family.
ETC = (
    ("ld.so.cache", "the dynamic linker's library cache"),
    ("ld.so.conf", "the dynamic linker's search path"),
    ("ld.so.conf.d", "the dynamic linker's search path"),
    ("nsswitch.conf", "how user, group and host names are looked up"),
    ("host.conf", "host name lookup order"),
    ("hosts", "localhost and the host's own names (the application under test)"),
    ("gai.conf", "address selection for getaddrinfo"),
    ("services", "port names (getservbyname: npm, git, Python's socket)"),
    ("protocols", "protocol names (getprotobyname)"),
    ("networks", "network names"),
    ("ssl", "TLS trust: the certificate bundle git, uv, pip and Codex use"),
    ("ca-certificates", "TLS trust: what /etc/ssl/certs is made from"),
    ("ca-certificates.conf", "TLS trust: what /etc/ssl/certs is made from"),
    ("pki", "TLS trust where the host keeps it there (Fedora, RHEL)"),
    ("localtime", "the time zone (log and commit times)"),
    ("timezone", "the time zone's name"),
    ("alternatives", "Debian's command links (/usr/bin/x -> /etc/alternatives/x)"),
    ("python3*", "the system Python's own configuration (the bridges run /usr/bin/python3)"),
    ("gitconfig", "the system git configuration"),
    ("fonts", "fontconfig, for Chrome's text rendering in the browser checks"),
    ("mime.types", "file types, for Python's mimetypes and static file servers"),
    ("os-release", "which system this is (Playwright, platform checks)"),
    ("lsb-release", "which system this is"),
    ("mtab", "the mounted filesystems (a link to /proc/self/mounts)"),
)
# Shown only where the sandbox has a network.
ETC_NETWORK = (("resolv.conf", "the DNS resolver"),)
RESOLVER = ("/run/systemd/resolve",)
CHROME = ("/opt/google/chrome",)


# Returns the macOS counterpart of CHROME for the native (Seatbelt) sandbox: the real path of
# the Google Chrome app bundle that toolchain_install.resolve_chrome_app verifies now (Google's
# Developer ID signature, team, bundle id, notarization), shown read-only as that one subtree;
# () off macOS or when no Chrome passes, so an unverified Chrome is never shown. Nothing of
# Linux's view (view, CHROME) changes.
def mac_chrome() -> tuple[Path, ...]:
    from harness.runtime import toolchain_install, toolchains

    if not toolchains.is_darwin():
        return ()
    app = toolchain_install.resolve_chrome_app()
    return (app,) if app is not None else ()


# Returns the Windows counterpart of CHROME for Haskap's Windows sandbox (an AppContainer, which
# reads only the folders it is given): the Application folder of the Google Chrome that
# toolchain_install.resolve_chrome_app verifies now (Windows accepts the Authenticode signature of
# every program and library in it, signed by the pinned signer, Google LLC); () off Windows or
# when no Chrome passes, so an unverified Chrome is never given to a sandbox.
def windows_chrome() -> tuple[Path, ...]:
    from harness.runtime import toolchain_install

    if sys.platform != "win32":
        return ()
    app = toolchain_install.resolve_chrome_app()
    return (app,) if app is not None else ()


# Written for the sandbox (``identity_files``), not the host's.
IDENTITY = ("passwd", "group")

# Directories that hold or unlock credentials: hidden whole wherever the view
# would show them (an empty read-only tmpfs), whatever their files are called.
CREDENTIAL_DIRS = (
    ("/root", "the administrator's home directory"),
    ("/home", "people's home directories: a run's own places there are bound back"),
    ("/run", ("daemon sockets (Docker, Podman, containerd, libvirt, the system bus), each "
              "person's /run/user (D-Bus, keyrings, kwallet, ssh-agent), mounted secrets "
              "and systemd credentials; the resolver is bound back")),
    ("/var/run", "the same, where it is not a link to /run"),
    ("/media", "removable disks"),
    ("/mnt", "mounted disks and shares"),
    ("/etc/ssl/private", "TLS private keys"),
    ("/etc/pki/tls/private", "TLS private keys (Fedora, RHEL)"),
    ("/etc/pki/CA/private", "a certificate authority's keys"),
    ("/etc/ssh", "the host's SSH keys"),
    ("/etc/NetworkManager/system-connections", "Wi-Fi and VPN secrets"),
    ("/etc/kubernetes", "cluster credentials"),
    ("/etc/docker", "registry certificates and keys"),
    ("/etc/containers", "registry credentials (auth.json)"),
    ("/etc/credstore", "systemd credentials"),
    ("/etc/credstore.encrypted", "systemd credentials"),
    ("/var/lib/docker", "containers' data and secrets"),
    ("/var/lib/containers", "containers' data and secrets"),
    ("/var/lib/kubelet", "cluster credentials"),
    ("/var/lib/libvirt", "virtual machines"),
    ("/var/lib/sss", "cached logins"),
    ("/var/lib/NetworkManager", "network secrets"),
    ("/var/lib/iwd", "Wi-Fi secrets"),
    ("/var/lib/polkit-1", "authorisation rules"),
    ("/var/lib/systemd/credential", "systemd credentials"),
    ("/var/lib/private", "services' private state"),
    ("/var/lib/secrets", "secrets kept by configuration management"),
    # Never shown to make a snap work (a snap cannot run in a sandbox anyway:
    # harness.runtime.confine_check.is_snap); its socket is masked besides
    # (sandbox.DAEMON_SOCKETS).
    ("/var/lib/snapd", "snapd's state: its store login and the device's keys"),
)

# The tools a run starts by name from the system: where any is installed
# outside the places shown, the allow-list cannot hold, and refusal() refuses the
# run unless WHOLE_ROOT_ENV is set; then the whole root is shown read-only and
# recorded in the run.
TOOLS = ("sh", "bash", "git", "env")


# A planned view of the host: ops are bwrap mounts (option, source, destination) in order;
# shown lists the host paths shown read-only (sandbox._shown reads it); fallback is the
# reason the whole root is shown, or ""; hidden lists the credential directories covered by
# an empty tmpfs (made read-only by seal or runtime_args). Built by view.
@dataclass
class View:
    # bwrap arguments: (option, source, destination); "" source for none.
    ops: list[tuple[str, str, str]] = field(default_factory=list)
    # The host directories and files shown, read-only (for sandbox._shown).
    shown: list[Path] = field(default_factory=list)
    # Why the whole root is shown, or "".
    fallback: str = ""
    # The credential directories hidden in it (``CREDENTIAL_DIRS``), each an
    # empty tmpfs made read-only last (``seal``).
    hidden: list[Path] = field(default_factory=list)

    # The view's name for VIEW_ENV and the run record: ALLOWLIST, or "WHOLE_ROOT: <reason>".
    @property
    def label(self) -> str:
        return f"{WHOLE_ROOT}: {self.fallback}" if self.fallback else ALLOWLIST


# Whether path p equals one of roots or lies beneath one, compared by name (no resolving).
def _under(p: str, roots) -> bool:
    return any(p == r or p.startswith(r.rstrip("/") + "/") for r in roots)


# Returns the resolved paths of the SYSTEM_DIRS entries that exist on this host.
def _system_roots() -> list[str]:
    return [os.path.realpath(d) for d in SYSTEM_DIRS if os.path.lexists(d)]


# Returns why this host's sandboxes show the whole root: "<WHOLE_ROOT_ENV> is set (<value,
# first 200 characters>)", or "" when the variable is unset or blank (allow-list).
# Inputs: environ defaults to os.environ.
def fallback_reason(environ=None) -> str:
    env = os.environ if environ is None else environ
    asked = (env.get(WHOLE_ROOT_ENV) or "").strip()
    return f"{WHOLE_ROOT_ENV} is set ({asked[:200]})" if asked else ""


# Returns (name, path) for each of TOOLS found on PATH whose resolved path is outside the
# system places (_system_roots).
def outside_tools(environ=None) -> list[tuple[str, str]]:
    roots = _system_roots()
    return [(name, found) for name, found in _tools(environ)
            if not _under(os.path.realpath(found), roots)]


# Returns (name, path) for each of TOOLS that shutil.which finds on os.defpath followed by
# environ's PATH.
def _tools(environ=None) -> list[tuple[str, str]]:
    env = os.environ if environ is None else environ
    out = []
    for name in TOOLS:
        found = shutil.which(name, path=os.defpath + os.pathsep + env.get("PATH", ""))
        if found:
            out.append((name, found))
    return out


# Says why no run sandbox may be made on this host, or "".
# Returns: The snap refusal (confine_check.snap_refusal) for the first basic tool that is a
#   snap, whatever the fallback; else, when a basic tool lies outside the system places and
#   WHOLE_ROOT_ENV is not set, a sentence saying so and how to proceed; else "".
# The whole-root view is therefore only used when someone set WHOLE_ROOT_ENV.
def refusal(environ=None) -> str:
    from harness.runtime import confine_check

    # A snap's command leads to /usr/bin/snap, inside the system places.
    for name, where in _tools(environ):
        why = confine_check.snap_refusal(name, where)
        if why:
            return why
    outside = outside_tools(environ)
    if outside and not fallback_reason(environ):
        name, where = outside[0]
        return (f"{name} is installed at {os.path.realpath(where)}, outside the system places "
                "a sandbox shows (/usr and the links beside it), so the sandbox cannot be "
                f"narrowed to them. Set {WHOLE_ROOT_ENV}=<why> to run with the host's whole "
                "root shown read-only (recorded in each run), or install it under /usr")
    return ""


# Returns the existing /etc paths (links included, dangling ones too) that ETC, and
# ETC_NETWORK when network, name on this host; glob patterns expanded and sorted.
def _etc_entries(network: bool) -> list[str]:
    out: list[str] = []
    for pattern, _why in (*ETC, *(ETC_NETWORK if network else ())):
        out += sorted(glob.glob(os.path.join("/etc", pattern)))
    return [p for p in out if os.path.lexists(p)]


# Builds the View a sandbox shows of the host.
# Inputs: network adds the resolver entries; identity maps "passwd" and "group" to the
#   sandbox's own files (identity_files), bound over /etc/passwd and /etc/group; None binds
#   the host's. chrome adds CHROME. fallback=False ignores WHOLE_ROOT_ENV (a provider
#   runtime's sandbox always gets the allow-list).
# Returns: The View. With the fallback, one read-only bind of / plus the hidden credential
#   directories.
# Errors: KeyError when identity lacks "passwd" or "group".
# A SYSTEM_DIRS entry that is a link stays a link. An /etc link whose target lies in what
# is shown stays a link (so /etc/mtab names the sandbox's own /proc); a link elsewhere is
# bound as its target's content; a dangling one is left out. Credential directories are
# hidden last (_hide_credentials).
def view(*, network: bool = True, identity: dict[str, Path] | None = None,
         chrome: bool = True, fallback: bool = True) -> View:
    why = fallback_reason() if fallback else ""
    if why:
        v = View(ops=[("--ro-bind", "/", "/")], shown=[Path("/")], fallback=why)
        _hide_credentials(v, network)
        return v
    v = View()
    for d in SYSTEM_DIRS:
        if os.path.islink(d):
            v.ops.append(("--symlink", os.readlink(d), d))
        elif os.path.isdir(d):
            v.ops.append(("--ro-bind", d, d))
            v.shown.append(Path(d))
    for d, _why in SYS:
        if os.path.isdir(d) and not os.path.islink(d):
            v.ops.append(("--ro-bind", d, d))
            v.shown.append(Path(d))
    roots = [*_system_roots(), "/proc"]
    extra = [d for d in (*(RESOLVER if network else ()), *(CHROME if chrome else ()))
             if os.path.isdir(d)]
    for d in extra:
        v.ops.append(("--ro-bind", d, d))
        v.shown.append(Path(d))
    roots += extra
    for p in _etc_entries(network):
        if os.path.islink(p):
            target = os.readlink(p)
            real = os.path.realpath(p)
            # A link into what is shown stays a link (/etc/mtab ->
            # ../proc/self/mounts must name the sandbox's own /proc).
            if _under(real, roots) or _under(os.path.normpath(
                    os.path.join("/etc", target)), roots):
                v.ops.append(("--symlink", target, p))
                continue
            if not os.path.exists(real):
                continue
            v.ops.append(("--ro-bind", real, p))
        else:
            v.ops.append(("--ro-bind", p, p))
        v.shown.append(Path(p))
    for name in IDENTITY:
        p = f"/etc/{name}"
        src = str(identity[name]) if identity is not None else p
        if os.path.exists(src):
            v.ops.append(("--ro-bind", src, p))
            if identity is None:
                v.shown.append(Path(p))
    _hide_credentials(v, network)
    return v


# Adds an empty tmpfs over each CREDENTIAL_DIRS directory that v shows (any of them with
# the whole root; beneath a shown path otherwise) and records it in v.hidden. Links (for
# example /var/run) and directories under one already hidden are skipped. With the whole
# root and a network, re-binds the resolver under a hidden /run.
# Side effects: Mutates v.
def _hide_credentials(v: View, network: bool) -> None:
    whole = bool(v.fallback)
    for d, _why in CREDENTIAL_DIRS:
        if os.path.islink(d) or not os.path.isdir(d):
            continue                    # a link (/var/run -> /run) is hidden where it leads
        if not (whole or _under(d, [str(s) for s in v.shown])):
            continue
        if any(_under(d, [str(h)]) for h in v.hidden):
            continue
        v.ops.append(("--tmpfs", "", d))
        v.hidden.append(Path(d))
    if whole and network and Path("/run") in v.hidden:
        for d in RESOLVER:
            if os.path.isdir(d):
                v.ops.append(("--ro-bind", d, d))
                v.shown.append(Path(d))


# Returns what v shows as (path, shown) pairs: the root first (shown only with the
# fallback), then every shown and hidden path sorted by depth; for any path, the deepest
# entry at or above it decides (sandbox._shown).
def layers(v: View) -> list[tuple[Path, bool]]:
    marks = [*((p, True) for p in v.shown if str(p) != "/"), *((h, False) for h in v.hidden)]
    return [(Path("/"), bool(v.fallback)), *sorted(marks, key=lambda m: len(m[0].parts))]


# Returns the bwrap arguments for v.ops. Does not make anything read-only: seal does that
# after the sandbox's own mounts.
def args(v: View) -> list[str]:
    out: list[str] = []
    for op, src, dest in v.ops:
        out += [op, dest] if op == "--tmpfs" else [op, src, dest]
    return out


# Returns the bwrap arguments a provider runtime's sandbox (Claude Code, Codex, Kimi Code)
# gets: the allow-list with a network, no Chrome, never the whole root, the host's own
# passwd and group, then each hidden directory remounted read-only. It does not remount the
# sandbox root read-only. The callers put their own empty /run before these arguments.
# Returns: The resolver service's folders (RESOLVER) that exist here: runtime_args shows them,
#   and through them (systemd-resolved's own socket there, which no network
#   namespace stops) a name is looked up in the host's own network.
def resolver_dirs() -> list[str]:
    return [d for d in RESOLVER if os.path.isdir(d)]


# Returns: The bwrap arguments putting an empty folder over each resolver folder for a jail
#   ``cmd`` with no network of its own (--unshare-net), else none: without them, a jail with
#   no network still looks names up through the host's resolver, a way out for its data.
def resolver_hidden(cmd) -> list[str]:
    if "--unshare-net" not in cmd:
        return []
    return [a for d in resolver_dirs() for a in ("--tmpfs", d)]


def runtime_args() -> list[str]:
    v = view(network=True, chrome=False, fallback=False)
    return [*args(v), *(a for h in v.hidden for a in ("--remount-ro", str(h)))]


# Returns the bwrap arguments that go last: each hidden directory remounted read-only and,
# under the allow-list, the empty root too, so nothing can be put there to be taken for a
# host file. With the fallback the root is already a read-only bind.
def seal(v: View) -> list[str]:
    hidden = [a for h in v.hidden for a in ("--remount-ro", str(h))]
    return hidden if v.fallback else [*hidden, "--remount-ro", "/"]


# Writes a passwd and a group naming only root, this user and nobody (and their groups):
# what getpwuid and git need, without the host's other accounts.
# Inputs: prefix; the files are <prefix>.passwd and <prefix>.group. shell, when given, is
#   this user's login shell there instead of the host's (a jail's checked shell:
#   harness.entries.broker, LaunchPlan.login_shell).
# Returns: {"passwd": path, "group": path}.
# Errors: OSError from writing.
# Side effects: Replaces any existing file at those paths; makes them mode 0444. A user or
#   group this host cannot name is written as "haskap" for this user's own ids and left out
#   for root and nobody.
def identity_files(prefix: Path, shell: str | None = None) -> dict[str, Path]:
    uid, gid = os.getuid(), os.getgid()
    users: dict[int, str] = {}
    for u in (0, uid, 65534):
        try:
            e = pwd.getpwuid(u)
            users[u] = ":".join([e.pw_name, "x", str(e.pw_uid), str(e.pw_gid),
                                 e.pw_gecos.split(",")[0], e.pw_dir,
                                 shell if shell and u == uid else e.pw_shell])
        except KeyError:
            if u == uid:
                users[u] = (f"haskap:x:{uid}:{gid}::{os.path.expanduser('~')}:"
                            f"{shell or '/bin/sh'}")
    groups: dict[int, str] = {}
    for g in (0, gid, 65534):
        try:
            e = grp.getgrgid(g)
            groups[g] = f"{e.gr_name}:x:{e.gr_gid}:"
        except KeyError:
            if g == gid:
                groups[g] = f"haskap:x:{gid}:"
    out: dict[str, Path] = {}
    for name, lines in (("passwd", users.values()), ("group", groups.values())):
        f = prefix.with_name(f"{prefix.name}.{name}")
        f.unlink(missing_ok=True)
        f.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        f.chmod(0o444)
        out[name] = f
    return out
