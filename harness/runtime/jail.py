# harness/runtime/jail.py
# Purpose: Builds the bubblewrap sandbox an unmodified outside program runs in (a
#   catalog entry, or one of the pinned agent CLIs): an empty home, the host's system
#   places read-only, only the paths a caller names bound in, and optionally no network
#   but a forwarder to one Unix socket. Every command is checked by
#   confine_check.jailed before it is returned.
# Used by: harness.subscription.codex_runtime (jail_argv); harness.entries (catalog
#   entries).
#
# The order of the arguments is the caller's: ``mounts`` are added in the order given,
# after the empty home, so a jail built here is argument for argument the one its caller
# built by hand before (tests/entries/test_jail_goldens.py pins them).

from __future__ import annotations

import os
import shutil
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
@dataclass(frozen=True)
class Forward:

    socket: Path
    forwarder: Path
    port: int
    python: str
    inside: str = "/run/haskap-forward.sock"
    script_inside: str = "/run/haskap-forward.py"
    ca: Path | None = None

    # Returns: The bwrap arguments for the way out (in the order the forwarder needs).
    def mounts(self) -> tuple[str, ...]:
        out = ("--unshare-net", "--bind", str(self.socket), self.inside,
               "--ro-bind", str(self.forwarder), self.script_inside)
        if self.ca is not None:
            out += ro(self.ca)
        return out

    # Returns: ``inner`` started behind the forwarder.
    def wrap(self, inner: Sequence[str]) -> list[str]:
        return [self.python, "-I", self.script_inside, str(self.port), self.inside,
                "--", *inner]


# What a jail binds and where it starts: ``mounts`` are bwrap argument groups added in
# order after the empty home (``ro``, ``rw``, ``tmpfs``, ``setenv``); ``chdir`` is the
# working directory inside; ``forward`` is the network way out, or None to share the
# host's network as the caller decided.
@dataclass(frozen=True)
class JailSpec:

    chdir: Path
    mounts: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    forward: Forward | None = None


# Returns: ``inner`` inside the jail ``layout`` describes, checked by
#   ``confine_check.jailed``.
# Errors: ``missing`` (raised as given) when bwrap is not installed, so nothing ever runs
#   unconfined; through ``jailed``.
def argv(layout: JailSpec, inner: Sequence[str], *, missing: Exception) -> list[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise missing
    # The host's system places only (harness.runtime.host_view): not all of /etc, nor
    # anything else of the host.
    from harness.runtime import host_view

    cmd = [bwrap, *BASE_FLAGS, *host_view.runtime_args(),
           *tmpfs(Path(os.path.expanduser("~")))]
    for group in layout.mounts:
        cmd += group
    run = list(inner)
    if layout.forward is not None:
        cmd += layout.forward.mounts()
        run = layout.forward.wrap(run)
    # Checked as the sandbox it must be, or refused (confine_check.jailed).
    from harness.runtime.confine_check import jailed

    return jailed([*cmd, "--chdir", str(layout.chdir), "--", *run])
