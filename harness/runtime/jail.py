# harness/runtime/jail.py
# Purpose: Builds the bubblewrap sandbox an unmodified outside program runs in (a
#   catalog entry, or one of the pinned agent CLIs): an empty home, the host's system
#   places read-only, only the paths a caller names bound in, and optionally no network
#   but a forwarder to one Unix socket. Every command is checked by
#   confine_check.jailed before it is returned. For a catalog entry that needs a
#   container, the root is its pinned image instead of the host's places (Root).
# Used by: harness.subscription.codex_runtime, claude_code and kimi_server (their
#   jail_argv); harness.entries.broker (catalog entries).
#
# On macOS there is no bubblewrap: ``argv`` builds the same jail as a deny-by-default Seatbelt
# policy instead (harness.runtime.macos_jail, which refuses what macOS has no form for). The
# Linux command line below is untouched by that, argument for argument. On Windows it is built
# as an AppContainer inside a job object instead (harness.runtime.windows_jail), likewise.
#
# The order of the arguments is the caller's: ``mounts`` are added in the order given,
# after the empty home, so a jail built here is argument for argument the one its caller
# built by hand before (tests/entries/test_jail_goldens.py pins them).

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

# What every jail starts with: dies with its parent, a session, pid, IPC and UTS
# namespaces of its own, fresh /proc, /dev, /tmp and /run.
BASE_FLAGS = ("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
              "--unshare-uts", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
              "--tmpfs", "/run")


# Returns: The bwrap arguments binding ``path`` read-only at the same place.
def ro(path) -> tuple[str, ...]:
    return ("--ro-bind", str(path), str(path))


# Returns: The bwrap arguments binding ``path`` read-write at the same place.
def rw(path) -> tuple[str, ...]:
    return ("--bind", str(path), str(path))


# Returns: The bwrap arguments putting an empty, writable directory at ``path``.
def tmpfs(path) -> tuple[str, ...]:
    return ("--tmpfs", str(path))


# Returns: The bwrap arguments setting ``name`` to ``value`` in the jail's environment.
def setenv(name: str, value) -> tuple[str, ...]:
    return ("--setenv", name, str(value))


# The jail's only way out: no network of its own, the host-side Unix ``socket`` bound at
# ``inside``, and the program started behind ``forwarder`` (a stdlib script, run by the
# system ``python``), which listens on loopback ``port`` and relays every connection to
# that socket. ``ca`` is a certificate the program must trust, bound read-only.
#
# ``transparent``: for an entry whose tools reach the public web without honouring a proxy
# setting (manifest network.web: public), the jail's network namespace is made by
# harness.runtime.netjail before bubblewrap starts (which then makes a user namespace of its
# own inside it, so the program holds no capability over it): every connection to ports 80
# and 443 and every DNS query are redirected to the in-jail relay, which takes them to the
# same socket (``forwarder`` is then harness.runtime.netjail_forward), and nothing else
# reaches out.
@dataclass(frozen=True)
class Forward:

    socket: Path
    forwarder: Path
    port: int
    python: str
    inside: str = "/run/haskap-forward.sock"
    script_inside: str = "/run/haskap-forward.py"
    ca: Path | None = None
    transparent: bool = False
    # A transparent way out's interception folder (harness.entries.intercept), bound
    # read-only at ``intercept_inside`` and given to the forwarder; None for none.
    intercept: Path | None = None
    intercept_inside: str = "/run/haskap-intercept"
    # A transparent way out that carries the entry's WHOIS look-ups too (port 43: manifest
    # network.whois).
    whois: bool = False
    # A transparent way out that carries these TCP ports too, for the person's own service
    # hosts its accounts name (manifest network.account_ports): a mail server's, IRC's.
    extra_ports: tuple[int, ...] = ()
    # On Windows, which has no transparent way out: a way out that carries the entry's own mail
    # checks (manifest network.mail: their MX look-ups and port-25 connections), through the
    # jail's mail relay and the launch's debugger (harness.runtime.windows_mail_calls). A
    # Linux jail carries them by its transparent way out (port 25 in ``extra_ports``).
    mail: bool = False
    # On Windows: a way out that carries its programs' own public web connections too, for a
    # program that takes no proxy setting (manifest sandbox.windows_web_calls: SteamCMD), their
    # look-ups and their connections to ports 80 and 443, through the same relay and the
    # launch's debugger (harness.runtime.windows_mail_calls). A Linux jail carries them by its
    # transparent way out.
    web: bool = False

    # Returns: The bwrap arguments for the way out (in the order the forwarder needs).
    def mounts(self) -> tuple[str, ...]:
        if self.transparent:
            # The namespace is netjail's; bubblewrap's own user namespace inside it maps this
            # user back to itself.
            # The host's resolver service is hidden, so every name is looked up through the
            # in-jail resolver, and so through the gate.
            # A resolver configuration naming the in-jail resolver stands where the host's
            # was, for a client that reads it rather than the C library's defaults (hickory's
            # MX look-ups: lychee's --include-mail); every DNS query is redirected there anyway.
            out = ("--unshare-user", "--uid", str(os.getuid()), "--gid", str(os.getgid()),
                   "--tmpfs", "/run/systemd/resolve",
                   *(a for name in RESOLV_NAMES
                     for a in ("--ro-bind", str(RESOLV_CONF), f"/run/systemd/resolve/{name}")),
                   "--bind", str(self.socket), self.inside,
                   "--ro-bind", str(self.forwarder), self.script_inside)
        else:
            out = ("--unshare-net", "--bind", str(self.socket), self.inside,
                   "--ro-bind", str(self.forwarder), self.script_inside)
        if self.ca is not None:
            out += ro(self.ca)
        if self.transparent and self.intercept is not None:
            out += ("--ro-bind", str(self.intercept), self.intercept_inside)
        return out

    # Returns: ``inner`` started behind the forwarder (given its environment from descriptor
    #   ``env_fd`` when there is one: JailSpec.env_fd).
    def wrap(self, inner: Sequence[str], env_fd: int | None = None) -> list[str]:
        env = ["--env-fd", str(env_fd)] if env_fd is not None else []
        if self.transparent:
            more = ["--intercept", self.intercept_inside] if self.intercept is not None else []
            return [self.python, "-I", self.script_inside, *env, str(self.port),
                    str(WEB_TCP_PORT), str(WEB_DNS_PORT), self.inside, *more, "--", *inner]
        return [self.python, "-I", self.script_inside, *env, str(self.port), self.inside,
                "--", *inner]

    # Returns: The command that makes the jail's network before ``bwrap_argv`` (netjail),
    #   for a transparent way out; ``bwrap_argv`` itself otherwise.
    def launcher(self, bwrap_argv: list[str]) -> list[str]:
        if not self.transparent:
            return bwrap_argv
        from harness.runtime import netjail

        return [self.python, "-I", netjail.__file__, str(WEB_TCP_PORT), str(WEB_DNS_PORT),
                *(("--whois",) if self.whois else ()),
                *(("--ports", ",".join(str(p) for p in self.extra_ports))
                  if self.extra_ports else ()), "--", *bwrap_argv]


# The in-jail ports a transparent way out's redirections go to (harness.runtime.netjail).
WEB_TCP_PORT = 18443
WEB_DNS_PORT = 18053
# The resolver configuration a transparent jail is given at systemd-resolved's places (which
# the host's /etc/resolv.conf links to), naming the in-jail resolver.
RESOLV_CONF = Path(__file__).with_name("netjail_resolv.conf")
RESOLV_NAMES = ("stub-resolv.conf", "resolv.conf")


# A container's root filesystem as the jail's root, in place of the host's system places
# (harness.runtime.container): the unpacked image ``rootfs`` is the lower layer of an
# overlay whose writable layer is a tmpfs, so what the program writes outside its bound
# places is gone when the jail ends and the image is never changed. The program runs as
# root of its own user namespace (this user outside, with no capabilities: bwrap drops
# them), as a container's programs expect.
#
# The forwarder of the way out is the host's own Python, which the image may not have:
# the host's /usr is bound read-only at ``host_prefix``/usr, and the forwarder is started
# by the host's dynamic ``loader`` with the host's ``libdirs`` as its library path (an
# argument to the loader, not the environment), so the program it then starts inherits
# nothing of the host's.
@dataclass(frozen=True)
class Root:

    rootfs: Path
    loader: str
    libdirs: tuple[str, ...]
    host_prefix: str = "/run/haskap-host"

    # Returns: The bwrap arguments that make the image the root; they go before the base
    #   flags, so /proc, /dev, /tmp and /run are mounted on top of it.
    def before(self) -> tuple[str, ...]:
        return ("--unshare-user", "--uid", "0", "--gid", "0",
                "--overlay-src", str(self.rootfs), "--tmp-overlay", "/")

    # Returns: The bwrap arguments binding the host's /usr at ``host_prefix`` (after the
    #   base flags' empty /run).
    def after(self) -> tuple[str, ...]:
        return ("--ro-bind", "/usr", self.host_prefix + "/usr")

    # Returns: Host path ``path`` (under /usr) as the jail sees it.
    # Errors: ValueError for a path outside the host's /usr.
    def host(self, path: str) -> str:
        real = os.path.realpath(path)
        if not real.startswith("/usr/"):
            raise ValueError(f"{path} is not in the host's /usr")
        return self.host_prefix + real

    # Returns: Host program ``argv`` (its first item a host path under /usr) started by the
    #   host's dynamic loader inside the container.
    def through_host(self, argv: Sequence[str]) -> list[str]:
        libs = ":".join(self.host(d) for d in self.libdirs)
        return [self.host(self.loader), "--library-path", libs, self.host(argv[0]),
                *argv[1:]]


# What a jail binds and where it starts: ``mounts`` are bwrap argument groups added in
# order after the empty home (``ro``, ``rw``, ``tmpfs``, ``setenv``); ``chdir`` is the
# working directory inside; ``forward`` is the network way out, or None to share the
# host's network as the caller decided; ``root`` is a container's root filesystem, or None
# for the host's system places (harness.runtime.host_view); ``root_ro`` makes the jail's
# own root read-only once everything is mounted (its bound places, /tmp, /run and the
# empty home keep their own access), so nothing can be made outside them, not even a
# folder in /etc or beside a bound place.
#
# ``env_fd``: a descriptor the jail inherits holding the program's environment as JSON
# (harness.runtime.env_exec): the program is started with exactly that environment by the
# forwarder, or without a way out by env_exec (bound at ENV_EXEC_INSIDE, run by
# ``env_python``), so bubblewrap and the forwarder (which the caller starts with an
# environment of its own, holding no token) never carry it in the environment they were
# started with. None: the program inherits bubblewrap's environment, as the caller gave it.
# ``env_exec``: where env_exec is on the computer that runs bubblewrap ("" for this checkout's:
# harness.entries.remote names the copy shipped to a machine).
@dataclass(frozen=True)
class JailSpec:

    chdir: Path
    mounts: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    forward: Forward | None = None
    root: Root | None = None
    root_ro: bool = False
    env_fd: int | None = None
    env_python: str = "/usr/bin/python3"
    env_exec: str = ""
    # macOS only: named extra Seatbelt grants (macos_seatbelt.NAMED_GRANTS); bubblewrap has none.
    mac_grants: tuple[str, ...] = ()
    # Linux only: another machine's programs it runs through an emulator, as (machine,
    # emulator program) pairs ("x86_64", a pinned qemu-x86_64): registered in a binfmt_misc of
    # the jail's own user namespace before bubblewrap starts (harness.runtime.binfmt_jail);
    # () for none. ``emulate_python`` is the system Python that launcher is run by.
    emulate: tuple[tuple[str, str], ...] = ()
    emulate_python: str = "/usr/bin/python3"
    # Windows only: ports of this computer's loopback its programs name (a target app's, a
    # service on this computer), which its in-jail forwarder serves. A container shares this
    # computer's ports, so each is served on a free port of its own instead, and every
    # "127.0.0.1:PORT" and "localhost:PORT" it is given is rewritten to that one
    # (harness.runtime.windows_jail); a Linux jail's own network has the port itself.
    loopback_ports: tuple[int, ...] = ()
    # Windows only: the folders above its places listed and looked at as holding the way down
    # alone (WinJail.lists_above), for a program that looks at every folder above its files (Node's
    # module loader, git), where Windows lets a container see neither C:\ nor C:\Users; a Linux
    # jail's folders above its places are bubblewrap's own, always there.
    ways_down: bool = False


# Where env_exec is bound in a jail without a way out (JailSpec.env_fd).
ENV_EXEC_INSIDE = "/run/haskap-env-exec.py"


# Returns: What bubblewrap starts for ``inner`` in ``layout``: ``inner`` behind the forwarder,
#   or behind env_exec (JailSpec.env_fd), or ``inner`` itself; through the host's loader in
#   a container.
def started(layout: JailSpec, inner: Sequence[str]) -> list[str]:
    run = list(inner)
    if layout.forward is not None:
        run = layout.forward.wrap(run, layout.env_fd)
    elif layout.env_fd is not None:
        run = [layout.env_python, "-I", ENV_EXEC_INSIDE, str(layout.env_fd), "--", *run]
    else:
        return run
    return layout.root.through_host(run) if layout.root is not None else run


# Returns: ``inner`` inside the jail ``layout`` describes, checked by
#   ``confine_check.jailed``; on macOS the same jail as a Seatbelt policy started by
#   sandbox-exec (harness.runtime.macos_jail.argv, checked by macos_jail.checked), never a
#   bubblewrap command line that Mac could not run.
# Errors: ``missing`` (raised as given) when bwrap is not installed (on macOS: when this Mac
#   cannot sandbox at all), so nothing ever runs unconfined; through ``jailed``;
#   macos_jail.Unsupported for what the Mac's sandbox has no form for.
def argv(layout: JailSpec, inner: Sequence[str], *, missing: Exception) -> list[str]:
    if sys.platform == "darwin":
        # The caller that needs the jail's private folders, its rewritten environment or its
        # way-out relay builds it itself (macos_jail.build): harness.entries.broker does.
        from harness.runtime import macos_jail

        return macos_jail.argv(layout, inner, missing=missing)
    if sys.platform == "win32":
        # The same jail as an AppContainer and job of this launch's own, started by Haskap's
        # launcher (harness.runtime.windows_jail); the broker builds it itself (build) for the
        # rewritten environment of its program.
        from harness.runtime import windows_jail

        return windows_jail.argv(layout, inner, missing=missing)
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise missing
    # The host's system places only (harness.runtime.host_view): not all of /etc, nor
    # anything else of the host.
    from harness.runtime import host_view

    home = tmpfs(Path(os.path.expanduser("~")))
    if layout.root is None:
        cmd = [bwrap, *BASE_FLAGS, *host_view.runtime_args(), *home]
    else:
        cmd = [bwrap, *layout.root.before(), *BASE_FLAGS, *layout.root.after(), *home]
    for group in layout.mounts:
        cmd += group
    if layout.forward is not None:
        cmd += layout.forward.mounts()
    elif layout.env_fd is not None:
        from harness.runtime import env_exec

        cmd += ("--ro-bind", layout.env_exec or env_exec.__file__, ENV_EXEC_INSIDE)
    if layout.root is None:
        # No network of its own: no name lookups through the host's resolver either.
        cmd += host_view.resolver_hidden(cmd)
    run = started(layout, inner)
    if layout.root_ro:
        # Last: bwrap makes the mount points of everything above on the root first.
        cmd += ["--remount-ro", "/"]
    # Checked as the sandbox it must be, or refused (confine_check.jailed).
    from harness.runtime.confine_check import jailed

    full = [*cmd, "--chdir", str(layout.chdir), "--", *run]
    if layout.forward is not None and layout.forward.transparent:
        if layout.root is not None:
            raise ValueError("a transparent way out is not given to a container entry")
        full = layout.forward.launcher(full)
    return jailed(emulated(layout, full))


# Returns: ``full`` (a jail's command) started by harness.runtime.binfmt_jail, which first
#   registers ``layout``'s emulators in a binfmt_misc of the jail's own user namespace; ``full``
#   itself for a jail with none.
def emulated(layout: JailSpec, full: list[str]) -> list[str]:
    if not layout.emulate:
        return full
    from harness.runtime import binfmt_jail

    return [layout.emulate_python, "-I", binfmt_jail.__file__,
            *(f"{machine}={program}" for machine, program in layout.emulate), "--", *full]
