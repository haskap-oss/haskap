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
# policy instead (harness.platform.macos.macos_jail, which refuses what macOS has no form for). The
# Linux command line below is untouched by that, argument for argument. On Windows it is built
# as an AppContainer inside a job object instead (harness.platform.windows.windows_jail), likewise.
#
# The order of the arguments is the caller's: ``mounts`` are added in the order given,
# after the empty home, so a jail built here is argument for argument the one its caller
# built by hand before (tests/entries/test_jail_goldens.py pins them).
#
# A place another running jail can write in the folder above of can be swapped for a link between
# Haskap's check and bubblewrap's bind: ``hold`` opens each such place, with no link followed, and
# ``argv`` then binds the place held, not its name.

from __future__ import annotations

import contextlib
import dataclasses
import functools
import os
import shutil
import subprocess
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
# harness.platform.linux.netjail before bubblewrap starts (which then makes a user namespace of its
# own inside it, so the program holds no capability over it): every connection to ports 80
# and 443 and every DNS query are redirected to the in-jail relay, which takes them to the
# same socket (``forwarder`` is then harness.platform.linux.netjail_forward), and nothing else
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
    # jail's mail relay and the launch's debugger (harness.platform.windows.windows_mail_calls). A
    # Linux jail carries them by its transparent way out (port 25 in ``extra_ports``).
    mail: bool = False
    # On Windows: a way out that carries its programs' own public web connections too, for a
    # program that takes no proxy setting (manifest sandbox.windows_web_calls: SteamCMD), their
    # look-ups and their connections to ports 80 and 443, through the same relay and the
    # launch's debugger (harness.platform.windows.windows_mail_calls). A Linux jail carries them by its
    # transparent way out.
    web: bool = False
    # The native form (haskap-helper, adapters/_shared/injail/helper_bin.py) the forwarder is
    # started with in place of ``python``, bound read-only at its own path; the forwarder is
    # then bound under its own name in RELAY_DIR, which the binary acts for only when it finds
    # it unchanged; a transparent way out's network launcher (netjail.py) is started by it too.
    # None: the system Python runs them.
    helper: str | None = None

    # Returns: Where the forwarder script is inside the jail.
    def relay_script(self) -> str:
        return f"{RELAY_DIR}/{self.forwarder.name}" if self.helper else self.script_inside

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
                   "--bind", str(self.socket), self.inside)
        else:
            out = ("--unshare-net", "--bind", str(self.socket), self.inside)
        out += ("--ro-bind", str(self.forwarder), self.relay_script(),
                *(("--ro-bind", self.helper, self.helper) if self.helper else ()))
        if self.ca is not None:
            out += ro(self.ca)
        if self.transparent and self.intercept is not None:
            out += ("--ro-bind", str(self.intercept), self.intercept_inside)
        return out

    # Returns: ``inner`` started behind the forwarder (given its environment from descriptor
    #   ``env_fd`` when there is one: JailSpec.env_fd).
    def wrap(self, inner: Sequence[str], env_fd: int | None = None) -> list[str]:
        env = ["--env-fd", str(env_fd)] if env_fd is not None else []
        start = [self.helper] if self.helper else [self.python, "-I"]
        if self.transparent:
            more = ["--intercept", self.intercept_inside] if self.intercept is not None else []
            return [*start, self.relay_script(), *env, str(self.port),
                    str(WEB_TCP_PORT), str(WEB_DNS_PORT), self.inside, *more, "--", *inner]
        return [*start, self.relay_script(), *env, str(self.port), self.inside, "--", *inner]

    # Returns: The command that makes the jail's network before ``bwrap_argv`` (netjail),
    #   for a transparent way out; ``bwrap_argv`` itself otherwise.
    def launcher(self, bwrap_argv: list[str]) -> list[str]:
        if not self.transparent:
            return bwrap_argv
        from harness.platform.linux import netjail

        start = [self.helper] if self.helper else [self.python, "-I"]
        return [*start, netjail.__file__, str(WEB_TCP_PORT), str(WEB_DNS_PORT),
                *(("--whois",) if self.whois else ()),
                *(("--ports", ",".join(str(p) for p in self.extra_ports))
                  if self.extra_ports else ()), "--", *bwrap_argv]


# Where a script the native form starts (Forward.helper, JailSpec.env_helper) is bound: under
# its own name in this folder, which the binary goes by.
RELAY_DIR = "/run/haskap-relay"
# The in-jail ports a transparent way out's redirections go to (harness.platform.linux.netjail).
WEB_TCP_PORT = 18443
WEB_DNS_PORT = 18053
# The resolver configuration a transparent jail is given at systemd-resolved's places (which
# the host's /etc/resolv.conf links to), naming the in-jail resolver.
RESOLV_CONF = Path(__file__).parents[1] / "platform" / "linux" / "netjail_resolv.conf"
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
    # env_exec's native form (haskap-helper, adapters/_shared/injail/helper_bin.py), started in
    # place of ``env_python`` and bound read-only at its own path, env_exec then bound at
    # RELAY_DIR/env_exec.py; None for the system Python (and always for a container's root,
    # whose programs start through the host's loader).
    env_helper: str | None = None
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
    # (harness.platform.windows.windows_jail); a Linux jail's own network has the port itself.
    loopback_ports: tuple[int, ...] = ()
    # Windows only: the folders above its places listed and looked at as holding the way down
    # alone (WinJail.lists_above), for a program that looks at every folder above its files (Node's
    # module loader, git), where Windows lets a container see neither C:\ nor C:\Users; a Linux
    # jail's folders above its places are bubblewrap's own, always there.
    ways_down: bool = False
    # Linux only: the places it binds that are held open (``hold``), bound by their descriptors.
    held: tuple[Held, ...] = ()
    # Linux only: whether it is this process that starts it (harness.runtime.jail_tie); False for a jail of
    # another computer, whose own agent sees to that.
    here: bool = True
    # Linux only: where a sandbox needs a control group of its own, its command begins with what gives it one
    # (harness.runtime.jail_scope). False for who puts that before the command itself.
    apart: bool = True


# The options that put something at a place in the jail, named last.
PLACED = ("--bind", "--ro-bind", "--dev-bind", "--tmpfs", "--symlink")


# A place a jail binds, held open (``hold``): its ``source`` as the mounts name it, where it is bound
# (``inside``), the descriptor ``fd`` of it and its device and inode (``ident``); ``seen`` is False
# when a later mount covers it there.
@dataclass(frozen=True)
class Held:

    source: str
    inside: str
    fd: int
    ident: str
    seen: bool


# Returns: ``layout`` with each place it binds that is inside one of ``roots`` (folders a program of
#   a jail may be writing in now), or inside a folder this jail is itself given to write (another run
#   of the same entry may be), held open: ``argv`` binds that very file or folder, and the process
#   that runs it is given ``held_fds`` of it; ``release`` closes them. ``layout`` itself on macOS and
#   Windows, whose sandboxes are given paths, never mounts.
# Errors: OSError for a place named in one of those folders that is a link, or is reached through one, or
#   is gone (none is left open).
def hold(layout: JailSpec, roots: Sequence[Path] = ()) -> JailSpec:
    from harness.runtime import anchored

    if not sys.platform.startswith("linux"):
        return layout
    groups = [*layout.mounts, *_groups(layout.forward)]
    binds = [(i, *g) for i, g in enumerate(groups) if len(g) == 3 and g[0] in ("--bind", "--ro-bind")]
    tops = {os.path.realpath(r) for r in roots}
    tops |= {os.path.realpath(source) for _i, op, source, _in_jail in binds
             if op == "--bind" and os.path.isdir(source)}
    held: list[Held] = []
    try:
        for i, _op, source, inside in binds:
            real = os.path.realpath(source)
            out = [t for t in tops if _in(source, t) and not _in(real, t)]
            if out:
                raise anchored.UnsafePath(f"{source} is a link out of {out[0]}")
            # (By the way it is named, when that is in one of them: a link put there since it was checked could
            # lead to another entry's folder, which is in them too.)
            way = os.path.normpath(source) if any(_in(source, t) for t in tops) else real
            around = [t for t in tops if _in(way, t)]
            if not around:
                continue
            top = min(around, key=len)
            fd = anchored.hold(top, os.path.relpath(way, top) if way != top else "")
            st = os.fstat(fd)
            covered = any(_in(inside, g[-1]) for g in groups[i + 1:] if g[0] in PLACED)
            held.append(Held(source, inside, fd, f"{st.st_dev}:{st.st_ino}", not covered))
    except BaseException:
        for h in held:
            os.close(h.fd)
        raise
    return dataclasses.replace(layout, held=tuple(held))


# Returns: Whether path ``p`` is ``top`` or inside it (both normal).
def _in(p: str, top: str) -> bool:
    return p == top or p.startswith(top.rstrip("/") + "/")


# Returns: ``forward``'s binds as mount groups; none without one.
def _groups(forward: Forward | None) -> list[tuple[str, ...]]:
    flat = forward.mounts() if forward is not None else ()
    return [flat[i:i + 3] for i, a in enumerate(flat) if a in ("--bind", "--ro-bind")]


# Returns: The descriptors the process that runs ``argv(layout)`` must inherit.
def held_fds(layout: JailSpec) -> tuple[int, ...]:
    return tuple(h.fd for h in layout.held)


# Returns: ``layout`` with nothing held any more, its descriptors closed.
def release(layout: JailSpec) -> JailSpec:
    for h in layout.held:
        with contextlib.suppress(OSError):
            os.close(h.fd)
    return dataclasses.replace(layout, held=()) if layout.held else layout


# Returns: Whether the bubblewrap at ``program`` binds a place by a descriptor (--bind-fd: 0.10 and
#   later), as its own help says.
@functools.lru_cache(maxsize=8)
def binds_by_fd(program: str) -> bool:
    try:
        said = subprocess.run([program, "--help"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, errors="replace", check=False, timeout=10,
                              env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired):
        return False
    said = said.stdout + said.stderr
    return "--bind-fd" in said and "--ro-bind-fd" in said


# Where held_check is bound in a jail whose bubblewrap cannot bind by a descriptor (``hold``).
HELD_CHECK_INSIDE = "/run/haskap-held-check.py"


# Returns: ``run``, what bubblewrap starts, behind held_check: started only once each place of
#   ``layout`` held is seen there to be the one held.
def _checked(layout: JailSpec, run: list[str]) -> list[str]:
    places = [x for h in layout.held if h.seen for x in (h.ident, h.inside)]
    if not places:
        return run
    check = [layout.env_python, "-I", HELD_CHECK_INSIDE, *places, "--"]
    return [*(layout.root.through_host(check) if layout.root is not None else check), *run]


# Where env_exec is bound in a jail without a way out (JailSpec.env_fd).
ENV_EXEC_INSIDE = "/run/haskap-env-exec.py"


# Returns: What bubblewrap starts for ``inner`` in ``layout``: ``inner`` behind the forwarder,
#   or behind env_exec (JailSpec.env_fd), or ``inner`` itself; through the host's loader in
#   a container; all behind held_check where bubblewrap cannot bind a place held (``hold``), and
#   that behind what ends a jail whose Haskap is gone (harness.runtime.jail_tie).
def started(layout: JailSpec, inner: Sequence[str]) -> list[str]:
    return _stages(layout, inner)[0]


# Returns: ``started``, and each command that starts next, in turn; the last is ``inner`` or what
#   starts it at once.
def _stages(layout: JailSpec, inner: Sequence[str]) -> list[list[str]]:
    from harness.runtime import jail_tie

    stages = [_behind(layout, inner)]
    if layout.held and not binds_by_fd(shutil.which("bwrap") or "bwrap"):
        stages.insert(0, _checked(layout, stages[0]))
    if layout.here:
        tied = jail_tie.started(())
        stages.insert(0, [*(tied if layout.root is None else layout.root.through_host(tied)), *stages[0]])
    return stages


# Returns: Each command that starts the next before ``inner`` itself in ``layout``, in turn, with the words it has in
#   ``built``, the command made of them (argv): the processes above Haskap, which the first names, may be others by now.
def starters(layout: JailSpec, inner: Sequence[str], built: Sequence[str] = ()) -> list[list[str]]:
    from harness.runtime import jail_tie

    all_of = _stages(layout, inner)
    first = list(built[-len(all_of[0]):])
    if jail_tie.SCRIPT in first:
        all_of[0] = first
    return [c for i, c in enumerate(all_of) if c != list(inner) and c not in all_of[:i]]


def _behind(layout: JailSpec, inner: Sequence[str]) -> list[str]:
    run = list(inner)
    if layout.forward is not None:
        run = layout.forward.wrap(run, layout.env_fd)
    elif layout.env_fd is not None and layout.env_helper:
        run = [layout.env_helper, f"{RELAY_DIR}/env_exec.py", str(layout.env_fd), "--", *run]
    elif layout.env_fd is not None:
        run = [layout.env_python, "-I", ENV_EXEC_INSIDE, str(layout.env_fd), "--", *run]
    else:
        return run
    return layout.root.through_host(run) if layout.root is not None else run


# Returns: ``inner`` inside the jail ``layout`` describes, checked by
#   ``confine_check.jailed``; on macOS the same jail as a Seatbelt policy started by
#   sandbox-exec (harness.platform.macos.macos_jail.argv, checked by macos_jail.checked), never a
#   bubblewrap command line that Mac could not run.
# Errors: ``missing`` (raised as given) when bwrap is not installed (on macOS: when this Mac
#   cannot sandbox at all), so nothing ever runs unconfined; through ``jailed``;
#   macos_jail.Unsupported for what the Mac's sandbox has no form for.
def argv(layout: JailSpec, inner: Sequence[str], *, missing: Exception) -> list[str]:
    if sys.platform == "darwin":
        # The caller that needs the jail's private folders, its rewritten environment or its
        # way-out relay builds it itself (macos_jail.build): harness.entries.broker does.
        from harness.platform.macos import macos_jail

        return macos_jail.argv(layout, inner, missing=missing)
    if sys.platform == "win32":
        # The same jail as an AppContainer and job of this launch's own, started by Haskap's
        # launcher (harness.platform.windows.windows_jail); the broker builds it itself (build) for the
        # rewritten environment of its program.
        from harness.platform.windows import windows_jail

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

        if layout.env_helper:
            cmd += ("--ro-bind", env_exec.__file__, f"{RELAY_DIR}/env_exec.py",
                    "--ro-bind", layout.env_helper, layout.env_helper)
        else:
            cmd += ("--ro-bind", layout.env_exec or env_exec.__file__, ENV_EXEC_INSIDE)
    if layout.root is None:
        # No network of its own: no name lookups through the host's resolver either.
        cmd += host_view.resolver_hidden(cmd)
    pinned = bool(layout.held) and binds_by_fd(bwrap)
    if layout.held and not pinned:
        from harness.runtime import held_check

        cmd += ("--ro-bind", held_check.__file__, HELD_CHECK_INSIDE)
    if layout.here:
        from harness.runtime import jail_tie

        cmd += jail_tie.bind()
    run = started(layout, inner)
    if layout.root_ro:
        # Last: bwrap makes the mount points of everything above on the root first.
        cmd += ["--remount-ro", "/"]
    # Checked as the sandbox it must be, or refused (confine_check.jailed).
    from harness.runtime.confine_check import jailed

    def launched(opts: list[str]) -> list[str]:
        full = [*opts, "--chdir", str(layout.chdir), "--", *run]
        if layout.forward is not None and layout.forward.transparent:
            if layout.root is not None:
                raise ValueError("a transparent way out is not given to a container entry")
            full = layout.forward.launcher(full)
        return emulated(layout, full)

    full = jailed(launched(cmd))
    # (What was checked names each place; what is run binds the places held.)
    full = launched(by_fd(layout, cmd)) if pinned else full
    if not layout.here or not layout.apart:
        return full
    from harness.runtime import jail_scope

    return jail_scope.apart(full)


# Returns: bubblewrap's options ``cmd`` (its command not among them) with each place of ``layout`` held
#   bound by its descriptor; for one whose --bind-fd is there (binds_by_fd). bubblewrap closes each
#   as it binds it, so a place bound twice has two.
# Errors: ValueError for one bound more often than it is held.
def by_fd(layout: JailSpec, cmd: list[str]) -> list[str]:
    held: dict[tuple[str, str], list[int]] = {}
    for h in layout.held:
        held.setdefault((h.source, h.inside), []).append(h.fd)
    out, i = [], 0
    while i < len(cmd):
        fds = held.get((cmd[i + 1], cmd[i + 2])) if cmd[i] in ("--bind", "--ro-bind") \
            and i + 2 < len(cmd) else None
        if fds is None:
            out.append(cmd[i])
            i += 1
        elif fds:
            out += [f"{cmd[i]}-fd", str(fds.pop(0)), cmd[i + 2]]
            i += 3
        else:
            raise ValueError(f"{cmd[i + 1]} is bound more often than it is held")
    return out


# Returns: ``full`` (a jail's command) started by harness.runtime.binfmt_jail, which first
#   registers ``layout``'s emulators in a binfmt_misc of the jail's own user namespace; ``full``
#   itself for a jail with none.
def emulated(layout: JailSpec, full: list[str]) -> list[str]:
    if not layout.emulate:
        return full
    from harness.runtime import binfmt_jail

    return [layout.emulate_python, "-I", binfmt_jail.__file__,
            *(f"{machine}={program}" for machine, program in layout.emulate), "--", *full]
