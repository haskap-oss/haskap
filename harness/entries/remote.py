# harness/entries/remote.py
# Purpose: Runs a whole catalog entry on a machine (harness.machines: in an Incus instance of
#   its own there, harness.machines.placement), with the same controls as on this computer:
#   * install: the entry's installation exactly as pinned here is shipped as trees
#     (installed folder, the interpreter it links to, its adapter, its upstream copy), each
#     kept on the machine under its digest and checked there (the archive's sha256, then
#     the unpacked tree's digest, again before every run) by the same code that computed
#     it here (harness.entries.remote_agent.tree_digest);
#   * the jail: the same JailSpec the broker built, built by the same code
#     (harness.runtime.jail.argv, checked by confine_check.jailed), its sources mapped to
#     the machine's copies and bound at the same paths as here, so every path the entry
#     sees is the one it sees on this computer; the machine's own system places
#     (harness.runtime.host_view, run there) and GPU nodes (harness.runtime.gpu) are put in
#     by the agent there. A machine without a working bwrap is refused, with the reason;
#   * the way out: each socket the jail needs here (the run's proxy relay or allow-list gate,
#     the risk-check service, a browser's relay) is reached through the transport's tunnels
#     (an Incus proxy device in the instance, and on another computer an SSH reverse tunnel to
#     this one), so every model request is admitted and charged here and the command check is
#     the same service. The machine is sent a grant token and nothing else: no provider key,
#     no plan token, no sign-in (a plan reached through its own sign-in is refused remotely);
#   * account keys (an entry's own, its skill pack's, its pack's remote MCP servers' tokens):
#     never sent either. Its jail there holds a placeholder for each key whose service Haskap
#     stands in for (harness.entries.intercept.KeyPlan), and the tunnel of its way out leads to
#     the run's KeyGate here, which puts the key in each request to that service's own hosts
#     (TLS ended here with a certificate of the run's own authority, trusted in that jail alone,
#     then on through the run's way out to the real host) and records each; any other key is
#     not given there. Every key is taken out of what is shipped (the run's places, its
#     environment) before it leaves, replaced by its placeholder or by nothing; a SigV4
#     presigned URL its jail signed with a placeholder and wrote into what it hands the person
#     is signed again with the key as what it wrote is brought back (intercept.resign_outputs);
#   * the grant kept from its commands as here: its environment reaches its program through a
#     descriptor (JailSpec.env_fd; bubblewrap and the forwarder there start with the broker's
#     START_ENV), its login shell (Haskap's own) is named in a passwd the machine
#     writes for its own user, and the machine's Landlock ABI is recorded with the run
#     (its "started" event's protections), 0 where that kernel cannot confine commands;
#   * the kernel-level exec check (harness.runtime.execve_guard) runs on the machine,
#     asking the same risk service through the tunnel; its record is brought back;
#   * another machine's programs (install.emulators: Google's x86-64 Android SDK on an arm64
#     machine): each emulator shipped as a pinned tree and registered there in a binfmt_misc
#     of the jail's own user namespace (harness.runtime.binfmt_jail, in the kit), as here; a
#     machine whose kernel cannot (before Linux 6.7) is refused with the reason;
#   * programs of the person's own (pack.own_programs: Unity's editors, Unreal Engine): the
#     machine's folder at the path the person saved, checked there by its agent with the same
#     checks as here and bound read-only at that path (never shipped);
#   * a virtual display (sandbox.needs "display") is an Xvfb of its own there, in a jail
#     of its own with no network, built here by the same code as on this computer
#     (harness.runtime.display: the pinned Xvfb shipped like any tree, else the machine's
#     own), reachable only through its socket bound into the entry's jail;
#   * a memory and process limit (compute.memory_mb, max_tasks) is the Incus instance's
#     (limits_held_by_instance), else a systemd user scope there, as here
#     (harness.runtime.memory_limit): a machine that can set neither is refused;
#   * afterwards: what the entry wrote (its writable places) is brought back (in an instance:
#     Incus's file pull, checked against the fingerprints the instance gave), checked as an
#     archive (unpacked: nothing in it goes through a link), mirrored into the same places here,
#     but for the links that lead out of them (the person's own stay as they are here, new ones are
#     left out; what was left out is told) (what it keeps between runs is not: only what the run changed
#     of it is put there, harness.entries.brought_home), and its outputs are checked here as always
#     (harness.entries.run); pause, resume and stop go to the machine over the same session,
#     and a lost connection stops the jail there.
# Used by: harness.machines.placement (a launch placed on a machine), harness.entries.broker,
#   tests/entries, tests/machines.
#
# The transport is an interface (run one command; open one session with tunnels to sockets
# here): harness.machines.placement.IncusTransport is the real one; LocalTransport runs the
# same commands on this computer with the tunnels made by relays, for tests and for checking
# the pipeline without a machine.

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from adapters._shared.injail import unix_client
from harness.entries import brought_home, left_over
from harness.entries.remote_agent import SKIP
from harness.platform import native
from harness.runtime import anchored, file_lock, no_core, plain_copy, sock_compat
from harness.runtime.text_words import named

AGENT = Path(__file__).resolve().with_name("remote_agent.py")
# The rules on trees sent and brought back (native/src/entries/places.rs).
_PLACES = native.part("places")
_DIGESTS = _PLACES.Digests()
# What the folder is called that keeps what came back and could not be put in place (in spool_dir).
KEPT = "hx-kept-"
# The system's own folders, of which every machine has its own.
_SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/proc", "/sys", "/dev", "/run")
# The machine's Python the agent runs with (the in-jail forwarder needs /usr/bin/python3).
REMOTE_PYTHON = "python3"
# The oldest Python the exec check runs on there (it is Haskap's own code).
GUARD_PYTHON = (3, 12)
# Haskap modules the agent runs on the machine (the kit): standard library only at import.
_KIT = (("harness/runtime/host_view.py", "harness/runtime/host_view.py"),
        ("harness/runtime/gpu.py", "harness/runtime/gpu.py"),
        ("harness/runtime/execve_guard.py", "harness/runtime/execve_guard.py"),
        ("harness/runtime/risk_checker.py", "harness/runtime/risk_checker.py"),
        ("adapters/_shared/injail/risk_client.py", "adapters/_shared/injail/risk_client.py"),
        ("adapters/_shared/injail/unix_client.py", "adapters/_shared/injail/unix_client.py"),
        # A transparent way out's network (harness.platform.linux.netjail), made there before the jail.
        ("harness/platform/linux/netjail.py", "harness/platform/linux/netjail.py"),
        # Another machine's programs' emulators (install.emulators), registered there in the
        # jail's own binfmt_misc before it starts.
        ("harness/runtime/binfmt_jail.py", "harness/runtime/binfmt_jail.py"),
        # The container daemon's sandbox (harness.runtime.podman_engine's), made there before
        # the jail for an entry that needs one.
        ("harness/runtime/podman_sandbox.py", "harness/runtime/podman_sandbox.py"),
        # The Landlock ABI the machine's kernel offers its commands (the run's record).
        ("adapters/_shared/injail/confine.py", "adapters/_shared/injail/confine.py"),
        # The container engine (harness.runtime.container_engine) and a skill pack's service
        # stack (harness.runtime.service_stack, its holder and its MCP gate), started there
        # before the jail for an entry that needs one, with what they import (the image pull
        # and its checks, the jail's flags and its check, the memory limit's scope).
        *((f, f) for f in ("harness/paths.py", "harness/runtime/anchored.py",
                           "harness/runtime/confine.py",
                           "harness/runtime/confine_check.py", "harness/runtime/container.py",
                           "harness/runtime/container_engine.py",
                           "harness/runtime/container_files.py",
                           "harness/runtime/container_mount.py",
                           # (An image assembled from a lock: MLT's arm64 image.)
                           "harness/runtime/deb_image.py",
                           "harness/runtime/credentials.py", "harness/runtime/file_lock.py",
                           "harness/runtime/jail.py", "harness/runtime/jail_tie.py",
                           "harness/runtime/legacy_names.py", "harness/runtime/memory_limit.py",
                           "harness/runtime/once.py",
                           "harness/runtime/run_env.py", "harness/runtime/served.py",
                           "harness/runtime/service_stack.py", "harness/runtime/stack_holder.py",
                           "harness/platform/linux/netjail_forward.py", "harness/runtime/sock_compat.py",
                           "harness/entries/stack_gate.py",
                           # (The jail's check refuses writable installations with it; with no
                           # toolchains there, it refuses nothing: nothing is installed there.)
                           "harness/entries/shared_files.py")))
_KIT_PACKAGES = ("harness", "harness/runtime", "harness/platform", "harness/platform/linux",
                 "harness/entries", "adapters", "adapters/_shared",
                 "adapters/_shared/injail")
# Where an archive shipped or brought back is spooled while it is made or read: Haskap's cache
# folder on disk (never /tmp, which may be memory: an entry's installation can be gigabytes),
# else the default temporary folder.
def spool_dir() -> str | None:
    try:
        from harness.paths import cache_dir

        d = cache_dir() / "remote-spool"
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        return str(d)
    except OSError:
        return None


# The descriptor a jail there reads its program's environment from (harness.runtime.env_exec,
# JailSpec.env_fd): the agent there makes the pipe and gives its read end this number.
ENV_FD = 63
# Time limits for one command there (shipping a large tree included).
COMMAND_TIMEOUT = 120.0
SHIP_TIMEOUT = 3600.0
STOP_WAIT = 30.0


# Returns: Whether this computer runs Windows, where links and paths are read as it reads them.
def _on_windows() -> bool:
    return sys.platform == "win32"


# Returns: The digest of the tree at ``path``, as harness.entries.remote_agent.tree_digest makes
#   it on the machine; a tree none of whose files changed since is not read again.
# Errors: OSError.
def tree_digest(path) -> str:
    return _DIGESTS.of(path)


class RemoteRefused(ValueError):
    pass


# What a run changed is, or may be, on the machine alone: it could not be fetched, nor kept here.
class NotFetched(RemoteRefused):
    pass


# Returns: The shell command running the agent with ``args`` on the machine. From Windows,
#   whose command lines hold at most 32767 characters (the agent's source is longer: WinError
#   206 for the ssh or sh started with it), the same source compressed (zlib, then base64) and
#   run by a line that unpacks it there, as the same `-c` program with the same arguments.
def agent_command(*args: str) -> str:
    source = AGENT.read_text(encoding="utf-8")
    if sys.platform == "win32":
        import base64
        import zlib

        packed = base64.b64encode(zlib.compress(source.encode("utf-8"), 9)).decode("ascii")
        source = ("import base64, zlib; exec(compile(zlib.decompress(base64.b64decode("
                  f"'{packed}')).decode('utf-8'), '<haskap-agent>', 'exec'))")
    return shlex.join([REMOTE_PYTHON, "-I", "-c", source, *[str(a) for a in args]])


# ---------------------------------------------------------------------------------------
# Transports


# A stand-in that runs the machine's commands on this computer (sh -c) and makes each
# reverse tunnel with a relay from a Unix socket at the machine's path to the one here. On
# Windows, which has no /bin/sh, its sh is Haskap's pinned BusyBox's (local_shell).
class LocalTransport:

    def __init__(self) -> None:
        self._relays: list[_Relay] = []

    def run(self, command: str, *, stdin=None, stdout=None, timeout: float = COMMAND_TIMEOUT
            ) -> subprocess.CompletedProcess:
        from harness.runtime.run_env import subprocess_env

        kw = {"input": stdin} if isinstance(stdin, bytes) or stdin is None else {"stdin": stdin}
        return subprocess.run([*local_shell(), "-c", command], **_outs(stdout),
                              timeout=timeout, check=False,
                              env=_with_local_shell(subprocess_env()), **kw)

    def session(self, command: str, forwards: list[tuple[str, str]]) -> subprocess.Popen:
        from harness.runtime.run_env import subprocess_env

        for there, here in forwards:
            self._relays.append(_Relay(there, here).start())
        proc = subprocess.Popen([*local_shell(), "-c", command], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=_with_local_shell(subprocess_env()),
                                # (Windows has no preexec_fn, nor core dumps to turn off.)
                                preexec_fn=None if sys.platform == "win32" else no_core.off)  # noqa: PLW1509 - see no_core
        threading.Thread(target=self._close_after, args=(proc,), daemon=True).start()
        return proc

    def _close_after(self, proc: subprocess.Popen) -> None:
        proc.wait()
        for r in self._relays:
            r.close()


# Returns: The sh LocalTransport runs a command line with: /bin/sh; on Windows Haskap's pinned
#   BusyBox's sh (harness.runtime.toolchains.busybox, Windows' workspace shell).
# Errors: OSError (ENOENT, as a missing /bin/sh would be) when BusyBox is not installed there.
def local_shell() -> list[str]:
    if sys.platform != "win32":
        return ["/bin/sh"]
    import errno

    from harness.runtime import toolchains

    found = toolchains.busybox()
    if found is None:
        raise OSError(errno.ENOENT, "the pinned BusyBox, the sh a machine stand-in runs its "
                                    "commands with on Windows, is not installed")
    return [str(found), "sh"]


# Returns: ``env`` (subprocess_env's, which LocalTransport's commands run with); on Windows with
#   BusyBox's folder first on its PATH, where its python3 is (toolchains.PYTHON3_SHIM).
def _with_local_shell(env: dict[str, str]) -> dict[str, str]:
    if sys.platform == "win32":
        env["PATH"] = os.pathsep.join([str(Path(local_shell()[0]).parent),
                                       *(env.get("PATH") or "").split(os.pathsep)])
    return env


# A Unix socket at ``there`` relaying each connection to the Unix socket ``here``.
class _Relay:

    def __init__(self, there: str, here: str) -> None:
        self.there, self.here = there, here
        self._srv: socket.socket | None = None

    def start(self) -> _Relay:
        # In the run's 0700 folder there; owner-only besides (no process-wide umask).
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.there)
        os.chmod(self.there, 0o600)
        sock_compat.no_files(srv)
        srv.listen(16)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def _accept(self) -> None:
        from harness.runtime.proxy_socket import _pipe

        while True:
            try:
                conn, _ = self._srv.accept()
                up = unix_client.connect(self.here)
            except OSError:
                return
            threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
            threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()

    def close(self) -> None:
        if self._srv is not None:
            # Shut down first: a closed listener does not wake a thread blocked in accept().
            from harness.runtime import served

            served.close(self._srv)
        with contextlib.suppress(OSError):
            os.unlink(self.there)


# Returns: The output arguments of subprocess.run: ``stdout`` (an open file) or captured.
def _outs(stdout) -> dict:
    if stdout is None:
        return {"capture_output": True}
    return {"stdout": stdout, "stderr": subprocess.PIPE}


# ---------------------------------------------------------------------------------------
# The machine


# What a run on the machine is given, from the broker's checked launch (broker._Launch):
# the jail as built here, the sockets here that the tunnels lead to, the run's writable
# places (what is brought back) and the exec check to run there.
@dataclass
class Launch:
    entry_name: str
    spec: object                       # harness.runtime.jail.JailSpec
    argv: list[str]
    env: dict[str, str]
    writable: list[Path]
    # The machine's id ("" for none known), which a later run there clears up by what this one could not (_cleared).
    machine: str = ""
    # The run's working copy, the person's own files: a key in it is looked for only as it is (_without_keys).
    project: Path | None = None
    # Its outputs folder.
    results: Path | None = None
    # What its entry keeps between runs, which other runs may write in meanwhile: its home (the first) and the folders
    # beside it, and the home of its skill pack; and what its plan says of the databases in it (contract.KeptDatabase).
    shared: list[Path] = field(default_factory=list)
    # Whether those are its project's own, some with what is every project's among them (harness.entries.project_homes):
    # what comes back to one of them is put in place under its own lock, and not the first one's.
    apart: bool = False
    # Those of them with a lock of their own all the same.
    locked: tuple[Path, ...] = ()
    # {one of them: what tells of a file in it whether it stays here, or what is sent of it (harness.entries.pack_kept.staying)}; and whose it is,
    # where that is not the entry's.
    staying: dict[Path, object] = field(default_factory=dict)
    names: dict[Path, str] = field(default_factory=dict)
    databases: list = field(default_factory=list)
    proxy: Path | None = None          # the way out here (relay or gate), or None
    risk: Path | None = None           # the risk service here, or None
    gpu: str = "none"
    guard: dict | None = None          # {"enforce", "agent", "record" (here), "marked", "starts"} or None
    forbidden: list[Path] = field(default_factory=list)
    # Whether it needs a virtual display, and the pinned X server here (harness.runtime
    # .display.pinned(), shipped when the machine has no Xvfb of its own; None for none).
    display: bool = False
    display_pinned: object | None = None
    # Its memory limit (MB, 0 for none) and process limit (0 for none), set there as here.
    memory_mb: int = 0
    tasks_max: int = 0
    # The memory its manifest declares (compute.memory_mb, 0 when not known): what a step with no
    # limit of its own is fitted against on a machine reached by SSH alone, where no instance
    # is made for it (harness.machines.placement.misfit), as the plan's fit check does.
    need_mb: int = 0
    # Sockets of services that stay on this computer (its browser's relay:
    # harness.runtime.browser_relay), each bound into the jail there through a tunnel home.
    tunnels: tuple[Path, ...] = ()
    # Its login shell (Haskap's confined or checked shell, LaunchPlan.login_shell, checked by the
    # broker), named there in a passwd of the machine's own user; "" for none.
    login_shell: str = ""
    # Its container daemon (sandbox.needs "container-daemon"), started there by the agent
    # before the jail and stopped after: {"socket": the stand-in path its jail binds at the
    # Docker socket, "store": its image store's name, "memory_mb", "podman": the pinned
    # Podman release here, shipped like any tree}; None for none.
    daemon: dict | None = None
    # Its container engine (sandbox.needs "container-engine": its own, or its skill pack's for
    # the pack's container tools), started there by the agent before the jail and stopped after
    # (broker._machine_engine: {"socket": the stand-in path its jail binds, "store": its image
    # store's name, "images": {ref: digest}, "memory_mb", "way_out", "binds", "image_binds",
    # "covers"}); None for none.
    engine: dict | None = None
    # Its skill pack's service stack (sandbox.needs "service-stack"), started there by the agent
    # before the jail, its end jobs run after it and torn down then (broker.Broker._stack_remote:
    # its images, steps, MCP gate and the stand-in path its socket is bound where, its egress
    # gate's socket here and the list its events are added to); None for none.
    stack: dict | None = None
    # Its appliance on the machine's OWN container daemon (sandbox.needs "machine-appliance"): the
    # machine's real Docker gives each container its own user, which Haskap's single-UID daemon
    # cannot. The agent pulls every image named here on the machine's daemon, by digest, before
    # the jail, and binds that daemon's socket into the jail so the entry's launcher drives it
    # ({"images": {ref: digest}, "socket": the machine daemon socket bound at the jail's stand-in
    # path}); the launcher brings up nothing not named. None for none.
    appliance: dict | None = None
    # What its jail there is given of its accounts (harness.entries.intercept.KeyPlan: the keys
    # replaced in what is shipped, what the run records of each account, and the KeyGate its
    # way out's tunnel leads to, when it has one); kept here, never sent. None for none.
    keys: object | None = None
    # Programs of the person's own it uses (pack.own_programs: Unity's editors, an Unreal
    # Engine): each folder at the path the person saved, the machine's own there, checked by its
    # agent as here (harness.entries.own_programs) and bound read-only at that path in its jail
    # ({"name", "path", "marks", "bin", "writes", "field"}); never shipped.
    own_programs: list = field(default_factory=list)


# One machine, through ``transport``; ``root`` is its folder for Haskap (default
# ~/.cache/haskap-remote there).
class Machine:
    # Whether the memory and process limit is held by what the machine runs in (an Incus
    # instance's limits) rather than a systemd user scope there.
    limits_held_by_instance = False

    def __init__(self, transport, *, root: str = "") -> None:
        self.t = transport
        self.root = root
        self.facts: dict | None = None

    # Runs agent ``args`` there.
    # Returns: The CompletedProcess.
    # Errors: RemoteRefused when it could not be reached or the command failed (unless
    #   ``ok`` lists its exit code).
    def _agent(self, *args: str, stdin=None, timeout: float = COMMAND_TIMEOUT,
               ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        try:
            p = self.t.run(agent_command(*args), stdin=stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RemoteRefused(f"the machine did not answer in {timeout:g} s") from None
        except OSError as exc:
            raise RemoteRefused(f"the machine could not be reached: {exc}") from None
        if p.returncode not in ok:
            raise RemoteRefused(self._why(p, args[0]))
        return p

    # Returns: Why command ``what`` failed there, in the person's words.
    @staticmethod
    def _why(p: subprocess.CompletedProcess, what: str) -> str:
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        if p.returncode == 255:
            from harness.machines import tunnel

            return "the machine could not be reached: " + tunnel.reason(err)
        if p.returncode == 127 and "python3" in err:
            return "the machine has no python3"
        last = err.splitlines()[-1] if err else f"exit {p.returncode}"
        return f"the machine refused {what}: {last[:300]}"

    # Returns: What the machine has for an entry's jail (remote_agent.probe), read once.
    def probe(self) -> dict:
        if self.facts is None:
            p = self._agent("probe", self.root)
            try:
                self.facts = json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise RemoteRefused("the machine's probe answered nothing readable") \
                    from None
            self.root = self.facts["root"]
        return self.facts

    # Returns: Why the machine cannot keep any entry in a sandbox ("" when it can): no bwrap,
    #   or a bwrap that cannot start one (a computer that is not Linux, Windows say, has
    #   none: its probe says so).
    def sandbox_problem(self) -> str:
        f = self.probe()
        if not f.get("bwrap"):
            return ("the machine has no bubblewrap (bwrap), so the entry cannot be kept "
                    "in a sandbox there (Ubuntu: sudo apt install bubblewrap)")
        if not f.get("bwrap_works"):
            return f"the machine's {f.get('bwrap_problem') or 'bubblewrap does not work'}"
        return ""

    # Returns: Why the machine cannot run this launch ("" when it can): no working bwrap,
    #   another platform than the installation's, no /usr/bin/python3 for the forwarder,
    #   no tar filter, no exec check when the entry needs it.
    def problem(self, launch: Launch) -> str:
        from harness.entries import install

        f = self.probe()
        why = self.sandbox_problem()
        if why:
            return why
        if f.get("platform") != install.platform_key():
            return (f"the machine is {f.get('platform')}, and the entry is installed here "
                    f"for {install.platform_key()}")
        if not f.get("system_python"):
            return "the machine has no /usr/bin/python3 (the sandbox's way out runs on it)"
        if not f.get("tar_filter"):
            return "the machine's python3 is too old to unpack archives safely"
        if getattr(launch.spec, "emulate", ()) and not f.get("binfmt"):
            # Another machine's programs (install.emulators) run through an emulator registered
            # in a binfmt_misc of the jail's own user namespace there, as here.
            return (f"{launch.entry_name} runs another machine's programs, and the machine's "
                    "kernel cannot give a sandbox its own binfmt_misc (Linux 6.7 or later)"
                    + (f": {f.get('binfmt_problem')}" if f.get("binfmt_problem") else ""))
        if launch.guard and launch.guard.get("enforce") and not self.guard_ok():
            return (f"{launch.entry_name} checks every command at exec, which needs Linux "
                    "seccomp user notification and Python 3.12 on the machine")
        if launch.memory_mb and not f.get("scope") and not self.limits_held_by_instance:
            return (f"{launch.entry_name} runs with a memory and process limit, and the saved "
                    "machine's systemd user manager cannot set one there"
                    + (f" ({f.get('scope_problem')})" if f.get("scope_problem") else ""))
        if (launch.engine or launch.stack) and not f.get("scope") \
                and not self.limits_held_by_instance:
            return (f"{launch.entry_name} runs containers on its pinned images, each held to a "
                    "memory limit, and the saved machine's systemd user manager cannot set one "
                    "there" + (f" ({f.get('scope_problem')})" if f.get("scope_problem") else ""))
        if launch.display and launch.display_pinned is None and not f.get("xvfb"):
            return (f"{launch.entry_name} needs a virtual display, and the machine has no "
                    "Xvfb (Ubuntu: sudo apt install xvfb)")
        if launch.appliance is not None and not f.get("docker"):
            return (f"{launch.entry_name} runs its appliance on the machine's own container "
                    "daemon (real Docker), and the machine has none this user may use (install "
                    "Docker Engine there and add the machine's user to the docker group)")
        return ""

    # Returns: Whether the exec check can run there.
    def guard_ok(self) -> bool:
        f = self.probe()
        return bool(f.get("notify")) and tuple(f.get("python") or ()) >= GUARD_PYTHON

    # Returns: The path there of the copy of tree ``real`` (a folder or a file here), shipped
    #   when the machine has no copy with its digest (checked there either way).
    def tree(self, real: Path, digest: str = "") -> str:
        digest = digest or tree_digest(real)
        dest = f"{self.probe()['root']}/trees/{digest}"
        if self._agent("have", digest, dest, ok=(0, 3, 4)).returncode != 0:
            self._ship(real, digest, dest)
        return dest

    # Sends ``real`` as an archive; the agent there checks its sha256 and tree digest.
    def _ship(self, real: Path, digest: str, dest: str) -> None:
        with tempfile.TemporaryFile(dir=spool_dir()) as fh:
            _pack(real, fh)
            fh.seek(0)
            self._send(fh, digest, dest)

    # Sends the archive ``fh``, open at its start, of a tree with digest ``digest``.
    def _send(self, fh, digest: str, dest: str) -> None:
        import hashlib

        whole = hashlib.file_digest(fh, "sha256").hexdigest()
        fh.seek(0)
        self._agent("unpack", whole, digest, dest, stdin=fh, timeout=SHIP_TIMEOUT)

    # Runs ``command`` there with a POSIX shell (mkdir and the like).
    def sh(self, command: str) -> None:
        p = self.t.run(command, timeout=COMMAND_TIMEOUT)
        if p.returncode != 0:
            raise RemoteRefused(self._why(p, command.split()[0]))

    # Brings back each path there (as "0", "1", ...) into ``into`` here.
    # Returns: What was left out of each path's copy, by its index (unpack).
    # Errors: RemoteRefused for an archive that is unsafe or that could not be fetched; what is in one that was refused is
    #   kept (kept_by).
    #   A path's ``covered`` places (relative paths in it that the jail binds read-only, which
    #   it could not change: what comes back there is what was shipped) are left out of its
    #   copy, so a link in them (a configuration folder's link to /proc/self/cwd) is not
    #   brought back or judged.
    def fetch(self, paths: list[str], into: Path, covered: dict[int, list[str]] | None = None
              ) -> dict[int, list[tuple[str, str]]]:
        with _spooled() as fh:
            try:
                p = self.t.run(agent_command("pack", *paths), stdout=fh, timeout=SHIP_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise NotFetched(f"what the entry wrote on the machine could not be brought back: {exc}") from None
            if p.returncode != 0:
                raise NotFetched(f"what the entry wrote on the machine could not be brought back (exit {p.returncode})")
            fh.seek(0)
            try:
                left = unpack(fh, into, covered)
                judge(into, covered, left)
            except BROKEN as exc:
                where = kept_by(fh)
                raise (NotFetched if where.startswith(NOWHERE) else RemoteRefused)(
                    f"what the entry wrote on the machine was refused when brought back: {why_not(exc)}{where}") from None
        return left


# What an archive that is unsafe, broken or too deep, or a full disk, ends with (a RemoteRefused is a ValueError).
BROKEN = (tarfile.TarError, OSError, ValueError, RecursionError)


# Returns: Why ``exc``, one of BROKEN, ended it, for a sentence.
def why_not(exc: BaseException) -> str:
    if isinstance(exc, RecursionError):
        return "its folders are too deep in one another"
    return str(getattr(exc, "strerror", None) or exc)


# Returns: An open file without a name in spool_dir; on Linux one that kept_by can still give a name.
def _spooled():
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            # (tempfile opens its own with O_EXCL, which is that it never gets one.)
            return os.fdopen(os.open(spool_dir() or tempfile.gettempdir(), os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600), "w+b")
    return tempfile.TemporaryFile(dir=spool_dir())


# Keeps archive ``fh`` of what came back, which was refused, as a file here: the machine's copy goes when the run ends.
# Returns: What is said of it: where it is, or that it could not be kept.
def kept_by(fh) -> str:
    def keep(d: Path) -> Path:
        to = d / "came-back.tar"
        fh.flush()
        if sys.platform == "linux":
            # (The file itself, which takes no more of a disk that may be full.)
            at = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.link(f"/proc/self/fd/{fh.fileno()}", to.name, dst_dir_fd=at, follow_symlinks=True)
                return to
            except OSError:
                pass
            finally:
                os.close(at)
        fh.seek(0)
        with open(to, "xb") as out:
            shutil.copyfileobj(fh, out)
        return to
    return _kept(keep, ", as the machine sent it: nothing has checked what is in it. You can delete it "
                       "when you do not need it")


# Has ``keep`` put what came back in a folder made for it. Returns: What is said of it: where it is (what ``keep`` gives),
#   with ``more`` after it, or that it could not be kept (then nothing of it is left).
def _kept(keep, more: str = "") -> str:
    d = None
    try:
        d = Path(tempfile.mkdtemp(prefix=KEPT, dir=spool_dir()))
        return f". All that came back is in {keep(d)}{more}"
    except OSError as exc:
        if d is not None:
            file_lock.rmtree(d, ignore_errors=True)
        return f"{NOWHERE}: {why_not(exc)}"


# How what is said begins when nothing was kept here: then the machine's copy stays.
NOWHERE = ". What came back could not be kept here either"


# Unpacks archive ``fh`` of what came back (each path's copy "<index>/...") into folder ``into``: first its folders and files,
#   so that no link is there yet for one of them to go through, then its links, each where nothing is.
# Returns: What was left out of each path's copy, by its index: (its name there, what it leads to) of a link that leads out of
#   it, or to one of the path's ``covered`` places (Machine.fetch); ("its name", "") of a pipe or a device; ("its name",
#   brought_home.SAME and more) of a file or link whose name this computer takes for that of another one in it (of what is
#   beside a database, the database's): the file is in brought_home.TWINS.
# Errors: RemoteRefused, before anything is unpacked, for an archive that Haskap did not pack so (a name outside, a name that is
#   twice in it, a hard link to no file in it), for a copy that is itself a link, and for a folder on the way to a covered
#   place that came back as a link; tarfile.TarError, OSError.
#   (Judged before, from the archive, too: this computer may not make the links at all. Windows, without the right to make
#   links, unpacks a link as a copy of what it names or drops it, so the unpacked copy no longer shows them.)
def unpack(fh, into: Path, covered: dict[int, list[str]] | None) -> dict[int, list[tuple[str, str]]]:
    left: dict[int, list[tuple[str, str]]] = {}

    def leave(member: tarfile.TarInfo) -> None:
        index, _, rel = _named(member.name)
        if index.isdecimal():
            left.setdefault(int(index), []).append((rel, f"{brought_home.SAME}/{member.linkname}" if member.issym() else ""))

    with tarfile.open(fileobj=fh, mode="r:") as tar:
        members = tar.getmembers()
        problem, out = _archived(members, covered)
        if problem:
            raise RemoteRefused(problem)
        for _, index, rel, to in out:
            left.setdefault(index, []).append((rel, to))
        led = {number for number, *_ in out}
        keep = covered_filter(covered)
        again, skipped = [], set()

        # (What is there under a file's name already is another one, which the system here takes for it. A hard link to such a
        # file is one of its own.)
        def new(member, path):
            if not member.isdir() and (os.path.lexists(os.path.join(path, member.name)) or is_beside_another(member.name)):
                again.append(member)
                skipped.add(member.name)
                return None
            if member.islnk() and member.linkname in skipped:
                member = tar.getmember(member.linkname).replace(name=member.name, deep=False)
            return keep(member, path)

        # (What is a database's own goes where that goes; that of no database that came is not put beside another one.)
        def is_beside_another(name):
            db = brought_home.base_of(name)
            return db in skipped or db != name and db not in names and os.path.isfile(into / db)

        folders, files = [m for m in members if m.isdir()], [m for m in members if m.isreg() or m.islnk()]
        names = {m.name for m in files}
        tar.extractall(into, [*folders, *sorted(files, key=lambda m: brought_home.base_of(m.name) != m.name)], filter=new)
        first = {brought_home.folded(m.name): m.name for m in members if m.name not in skipped} if again else {}
        numbers: dict[str, int] = {}
        for member in again:
            (index, _, rel), db = _named(member.name), brought_home.base_of(member.name)
            there = [first.get(brought_home.folded(name), name) for name in (db, member.name)]
            _, _, other = _named(there[0] if there[0] != db and there[0] in names else there[1])
            number = f"{numbers.setdefault(db, len(numbers))}{brought_home.end_of(member.name)}"
            of = tar.getmember(member.linkname) if member.islnk() else member
            tar.extract(of.replace(name=f"{brought_home.TWINS}/{number}", deep=False), into, filter="data")
            left.setdefault(int(index), []).append((rel, f"{brought_home.SAME}{number}/{other}"))
        for number, member in enumerate(members):
            if member.issym() and number not in led and not _covers(member.name, covered):
                if not _make_link(tar, member, into, keep):
                    leave(member)
            elif not (member.issym() or member.isreg() or member.isdir() or member.islnk()):
                leave(member)
    return left


# Returns: Archived name ``name`` in parts: (the index of its path, "/", its name in that; Machine.fetch).
def _named(name: str) -> tuple[str, str, str]:
    return os.path.normpath(name).replace(os.sep, "/").partition("/")


# Makes link ``member`` of ``tar`` in ``into``. Returns: Whether that could be: its folder is one, and nothing is there.
def _make_link(tar: tarfile.TarFile, member: tarfile.TarInfo, into: Path, keep) -> bool:
    try:
        with anchored.parent_of(into, os.path.normpath(member.name)) as (d, name):
            with contextlib.suppress(FileNotFoundError):
                anchored.lstat_at(d, name)
                return False
            if not _on_windows():
                # (As it was: tarfile would shorten what it leads to.)
                anchored.symlink_at(d, name, member.linkname)
                return True
    except (FileNotFoundError, anchored.UnsafePath):
        return False
    tar.extract(member, into, set_attrs=False, filter=keep)
    return True


# Takes each path's ``covered`` places (Machine.fetch) out of its copy ``into/<index>`` (drop_covered), and the links that
#   lead out of it as the copy is now: the system here may take two names for one that the machine does not ("A" and "a").
#   They are added to ``left`` (unpack's).
# Errors: RemoteRefused for a copy that is itself a link, and drop_covered's.
def judge(into: Path, covered: dict[int, list[str]] | None, left: dict[int, list[tuple[str, str]]]) -> None:
    drop_covered(into, covered)
    for copy in into.iterdir():
        if copy.name.isdecimal():
            i = int(copy.name)
            problem, out = _PLACES.led_out(copy, list((covered or {}).get(i, ())), _on_windows())
            if problem:
                raise RemoteRefused(problem)
            for rel, to in out:
                _PLACES.remove(copy / rel)
                left.setdefault(i, []).append((rel, to))


# Removes each path's ``covered`` places (Machine.fetch) from its copy ``into/<index>``.
# Errors: RemoteRefused, before anything is removed, when a copy is itself a link, or a folder
#   on the way to one of its covered places (each parent, from the copy down) came back as a
#   link, as something other than a folder, or not at all: the jail moved the folder holding
#   the place it could not change (``mv a a2 && ln -s a2 a`` around a covered ``a/b``), so
#   removing it would follow the link, and putting the copy back would remove the place here.
def drop_covered(into: Path, covered: dict[int, list[str]] | None) -> None:
    for i, rels in (covered or {}).items():
        root = into / str(i)
        if not os.path.lexists(root):
            continue
        problem = _PLACES.way_problem(root, list(rels), _on_windows())
        if problem:
            raise RemoteRefused(problem)
    for i, rels in (covered or {}).items():
        for rel in rels:
            _PLACES.remove(into / str(i) / rel)


# Returns: (why an archive with these ``members`` may not be unpacked at all, "" when it may; its links that are left out:
#   (the member's number, its path's index, its name there, what it leads to)), as unpack tells.
def _archived(members: list[tarfile.TarInfo], covered: dict[int, list[str]] | None
              ) -> tuple[str, list[tuple[int, int, str, str]]]:
    return _PLACES.archived(members, {i: list(rels) for i, rels in (covered or {}).items()}, _on_windows())


# Returns: Whether ``name`` ("<index>/<relative path>") is one of the ``covered`` places (Machine.fetch), or in one.
def _covers(name: str, covered: dict[int, list[str]] | None) -> bool:
    name = os.path.normpath(name)
    return any(name == n or name.startswith(n + os.sep) for n in (
        os.path.normpath(f"{i}/{rel}") for i, rels in (covered or {}).items() for rel in rels))


# Returns: tarfile's "data" filter, except that a link inside a ``covered`` place (Machine.fetch) is left out, not refused:
#   it is as it was shipped, and the place is removed from the copy after.
def covered_filter(covered: dict[int, list[str]] | None):
    def keep(member: tarfile.TarInfo, dest: str):
        if member.issym() and _covers(member.name, covered):
            return None
        return tarfile.data_filter(member, dest)
    return keep


# Writes ``real`` to the open file ``fh`` as an archive, its files ``empty`` (their names in it) without what is in them, and
#   nothing of ``left``.
def _pack(real: Path, fh, empty: frozenset[str] = frozenset(), left: frozenset[str] = frozenset()) -> None:
    def each(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if info.name.partition("/")[2] in left:
            return None
        if info.isreg() and info.name.partition("/")[2] in empty:
            info.size = 0
        return _shippable(info)

    with tarfile.open(fileobj=fh, mode="w") as tar:
        tar.add(str(real), arcname="t", filter=each)


# tarfile filter for what is shipped: the same members tree_digest counts (no __pycache__,
# folders, files and links only).
def _shippable(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if os.fsencode(Path(info.name).name) in SKIP:
        return None
    if not (info.isdir() or info.isreg() or info.issym() or info.islnk()):
        return None
    return info


# Returns: The kit folder (made under ``into``): the Haskap modules the agent uses there,
#   in their packages, each package's __init__ empty (nothing else of Haskap is imported).
def build_kit(into: Path) -> Path:
    from harness.paths import harness_root

    kit = Path(into) / "kit"
    for pkg in _KIT_PACKAGES:
        (kit / pkg).mkdir(parents=True, exist_ok=True)
        (kit / pkg / "__init__.py").write_text("", encoding="utf-8")
    for src, dest in _KIT:
        shutil.copyfile(harness_root() / src, kit / dest)
    return kit


# ---------------------------------------------------------------------------------------
# Mirroring what the entry wrote back into the run's places here


# What mirror is told of a place of which nobody looked what changed in it meanwhile.
NOTHING: tuple = ((), None, (), ())


# Makes ``dst`` (here) what ``src`` (an unpacked copy) is: files written, links made,
# what is no longer there removed (byte-code caches and what was never shipped kept).
# Nothing is ever written, read or removed through a link in ``dst``.
#   ``kept`` (relative paths of places the jail could not change, Machine.fetch's ``covered``)
#   are left as they are in ``dst``. So is every link there that leads out of it (the person's own, to data on another
#   disk), whatever came back in its place or instead of a folder on the way to it: what is no link is kept beside.
#   ``left``: what was left out of ``src`` (Machine.fetch): what is there in ``dst`` stays. A link in ``src`` that leads out
#   of it, or to a place that stays, is left out too, and one by which a link that is here already would lead out.
#   ``sent``: the places that the run had on the machine too, when ``dst`` is the project it worked in. ``mine``: the names in
#   ``dst`` of what changed here meanwhile, what ``dst`` was when they were looked for, and the rest of it (meanwhile): that stays,
#   and so does what changes while this runs; what came back in its place is kept beside.
# Returns: What the person should know of it, a sentence each.
# Errors: RemoteRefused, before anything here is changed, when ``src`` is itself a link, or no folder where ``dst`` is
#   one, or a folder on the way to a kept place did not come back as one; OSError.
def mirror(src: Path, dst: Path, kept: tuple[str, ...] = (), left: Iterable[tuple[str, str]] = (),
           sent: Iterable[Path] | None = None, mine: tuple = NOTHING) -> list[str]:
    windows = _on_windows()
    problem = (_PLACES.led_out if os.path.islink(src) else _PLACES.way_problem)(src, list(kept), windows)
    problem = problem if isinstance(problem, str) else problem[0]
    if not problem and dst.is_dir() and not dst.is_symlink() and os.path.lexists(src) and not src.is_dir():
        problem = f"{named(dst.name)} is a folder here and came back as something else"
    if problem:
        raise RemoteRefused(f"what the entry wrote was not put back: {problem}")
    apart = Path(spool_dir() or tempfile.gettempdir()) / f"{KEPT}{os.urandom(6).hex()}"
    links = [(rel, to) for rel, is_ in left if (to := brought_home.leads_to(is_))]
    said, own = _PLACES.put_back(src, dst, list(kept), links, apart, windows, list(mine[0]), mine[1], list(mine[2]))
    said += [(kind, rel, "") for kind, rel in mine[3]]
    taken = {rel for rel, to in left if brought_home.kind_of(to) == "twin"}
    said = [("twin" if kind == "link" and rel in taken else kind, rel, to) for kind, rel, to in said]
    if any(brought_home.kind_of(to) == "same" for _, to in left):
        apart.mkdir(mode=0o700, exist_ok=True)
        said += brought_home.keep_twins(src, left, apart.parent, apart.name)
    at = named(dst.name) if sent is None else "the project"
    more = ((kind, rel, "") for rel, to in left if (kind := brought_home.kind_of(to)) not in ("link", "twin"))
    return [*brought_home.told(at, [*said, *more], apart),
            *([] if sent is None else _led_nowhere(dst, own, sent))]


# A folder of a run as it was when it was sent, which is not held in memory meanwhile: a large project is long.
@dataclass
class Noted:

    # The digest of what was sent, and the files that hold what the folder had then, and what was sent (the same but for the
    # account keys taken out), each with its digest (places.rs, Digests.note).
    digest: str
    own: tuple[Path, str]
    was: Path
    # What the folder was then, as _PLACES.mark tells it.
    mark: str
    # The file that says what Git's folders in it said (places.rs, note_git).
    git: Path


# Notes folder ``here`` in folder ``to``, before anything of it is copied or sent: what changes here from then on is known to have
#   (meanwhile). ``had``: what is noted of it there already.
# Returns: That, as if it is sent as it is (sent_as). Errors: OSError.
def note(here: Path, to: Path, had: Noted | None = None) -> Noted:
    to.mkdir(mode=0o700, exist_ok=True)
    own, git = to / "own", to / "git"
    digest, mark = _DIGESTS.note(here, own, had.own[1] if had is not None else "")
    _PLACES.note_git(here, own, git)
    return Noted(digest, (own, digest), own, mark, git)


# Returns: ``noted`` of folder ``here``, which is sent as ``sent``: itself, or a copy without the keys (_without_keys).
# Errors: OSError.
def sent_as(noted: Noted, here: Path, sent: Path) -> Noted:
    if sent == here:
        return noted
    was = noted.own[0].with_name("was")
    return replace(noted, digest=_DIGESTS.note(sent, was, "")[0], was=was)


# Looks for what changed in folder ``here`` since it was ``noted``, by whatever did it: a tool of the run's agent, another step, the
#   person. What the run did not change of it is taken out of ``got``, what came back, before the keys are back in it.
#   ``kept``: as mirror.
# Returns: (the names of that, what the folder was then, those of Git's files that come back all the same, what the person should
#   know of it: places.rs, meanwhile), for mirror's ``mine``. Errors: OSError.
def meanwhile(noted: Noted | None, here: Path, got: Path, kept: tuple[str, ...] = ()) -> tuple:
    if noted is None or any(p.is_symlink() or not p.is_dir() for p in (here, got)):
        return NOTHING
    then = _PLACES.look(here)
    if then.mark == noted.mark:
        return (), then, (), ()
    mine, theirs, said = _PLACES.meanwhile(noted.own[0], noted.was, noted.git, here, got, list(kept), _on_windows())
    return mine, then, theirs, said


# Makes in ``got``, a copy of what came back to ``here``, those of the links that were left out of it (``left``: Machine.fetch) that
#   lead into the place itself by a whole path, one of ``there`` (where the run had it): as links to the same files from
#   where they are. One that is here so already, or that was sent so (``sent``), is the person's own, and stays as it is.
#   ``kept``: what the jail could not change in it. Of two files that the system here takes for one, the one that is here has
#   its place in ``got`` after this (brought_home.mine_first).
# Returns: What is left out of it still. Errors: OSError.
def inward(got: Path, here: Path, left: list[tuple[str, str]], there: Iterable[str], kept: tuple[str, ...] = (),
           sent: brought_home.Sent | None = None) -> list[tuple[str, str]]:
    def is_own(rel: str, to: str) -> bool:
        with contextlib.suppress(OSError, ValueError):
            if os.readlink(here / rel) == to:
                return True
        return sent is not None and sent.was.get("/".join(p for p in (sent.at, rel) if p)) == ("link", 0, to)

    left = brought_home.mine_first(got, here, left, sent)
    links, there = [(rel, to) for rel, to in left if brought_home.kind_of(to) == "link"], list(there)
    if not got.is_dir() or not any(to.startswith("/") for _, to in links):
        return left
    own, windows = [rel for rel, to in links if is_own(rel, to)], _on_windows()
    made = {rel for rel, to in _PLACES.inward(got, links, there, own, list(kept), windows) if _put_link(got, rel, to)}
    if not made:
        return left
    # (As the system here reads them, as judge does.)
    _, out = _PLACES.led_out(got, list(kept), windows)
    for rel, _to in out:
        _PLACES.remove(got / rel)
    again = {rel for rel, _ in out}
    return [(rel, to) for rel, to in left if rel not in made or rel in again]


# Makes link ``rel`` to ``to`` in ``got``. Returns: Whether that could be: its folder is one, and nothing is there.
def _put_link(got: Path, rel: str, to: str) -> bool:
    with contextlib.suppress(OSError):
        if _on_windows():
            at = got / rel
            os.symlink(to, at, target_is_directory=(at.parent / to).is_dir())
        else:
            with anchored.parent_of(got, rel) as (d, name):
                anchored.symlink_at(d, name, to)
        return True
    return False


# Returns: What the person should know before a run on a machine starts in ``project``: its links to what is outside it and
#   the places that are ``sent`` lead nowhere there; "" for none. (Only the names in its folders are read.)
def not_sent(project: Path, sent: Iterable[Path]) -> str:
    try:
        own = _PLACES.links_out(project, _on_windows())
    except OSError:
        return ""
    missed = _missed(project, own, sent)
    return (f"These links in your project lead out of it, and what they lead to is not sent to the machine, so this run works "
            f"without it: {brought_home.some(missed)}.") if missed else ""


# Returns: What the person should know when links of project ``dst`` that lead out of it (``own``: their names, and what they
#   lead to) lead to something here that the run on the machine did not have: nothing outside the project and the ``sent``
#   places goes there, and of the system's own folders the machine has its own.
def _led_nowhere(dst: Path, own: list[tuple[str, str]], sent: Iterable[Path]) -> list[str]:
    missed = _missed(dst, own, sent)
    return [(f"What these links of the project lead to was not sent to the machine, so the run there worked without it: "
             f"{brought_home.some(missed)}.")] if missed else []


# Returns: The names of those of the links ``own``, as _led_nowhere tells.
def _missed(dst: Path, own: list[tuple[str, str]], sent: Iterable[Path]) -> list[str]:
    there = [os.path.realpath(p) for p in (dst, *sent)] + list(_SYSTEM)
    missed = []
    for rel, _ in own:
        to = os.path.realpath(dst / rel)
        if os.path.lexists(to) and not any(to == p or to.startswith(p.rstrip(os.sep) + os.sep) for p in there):
            missed.append(rel)
    return missed


# ---------------------------------------------------------------------------------------
# A run there


# What the jail there binds in place of a source here.
@dataclass
class _Plan:
    mounts: list[tuple[str, ...]]
    back: list[tuple[str, Path]]       # (copy there, place here) brought back after the run
    forwards: list[tuple[str, str]]    # (socket there, socket here)
    # Per ``back`` index: the places in it the jail binds read-only over it (it could not
    # change them: not brought back).
    covered: dict[int, list[str]] = field(default_factory=dict)
    # Per ``back`` index: what was sent of a place the entry keeps (brought_home.Sent), and where what is needed of it
    # afterwards is kept meanwhile.
    sent: dict[int, brought_home.Sent] = field(default_factory=dict)
    old: tempfile.TemporaryDirectory | None = None
    # Per ``back`` index: a folder that was sent whole, as it was then.
    noted: dict[int, Noted] = field(default_factory=dict)
    # What the person should know of what came back.
    told: list[str] = field(default_factory=list)


# Returns: The jail's mounts with every source here replaced by its copy there: the
#   tunnels' sockets, the run's places (shipped for this run; brought back when
#   writable) and pinned trees (kept under their digest).
# Errors: RemoteRefused for a mount that cannot be given there.
def _map_mounts(m: Machine, launch: Launch, run_dir: str) -> _Plan:
    plan = _Plan(mounts=[], back=[], forwards=[])
    for i, group in enumerate(launch.spec.mounts):
        op = group[0]
        if op in ("--unshare-net", "--tmpfs", "--setenv", "--dir", "--remount-ro",
                  "--symlink"):
            plan.mounts.append(group)
            continue
        if op not in ("--ro-bind", "--bind"):
            raise RemoteRefused(f"{launch.entry_name}'s sandbox needs {op}, which Haskap "
                                "gives only on this computer so far")
        src = Path(group[1])
        if launch.daemon is not None and str(src) == launch.daemon["socket"]:
            # Its container daemon's socket there, made by the agent before the jail.
            plan.mounts.append((op, f"{run_dir}/dsock/podman.sock", *group[2:]))
            continue
        if launch.daemon is not None and str(src) == launch.daemon.get("ports"):
            # Its containers' published ports (kind's API server, for the jail's kubectl),
            # served by the daemon's sandbox there beside its socket before the jail starts
            # (harness.runtime.podman_engine.sandbox_spec "ports").
            from harness.runtime.podman_engine import PORTS_SOCKET

            plan.mounts.append((op, f"{run_dir}/dsock/{PORTS_SOCKET}", *group[2:]))
            continue
        if launch.daemon is not None and str(src) == launch.daemon.get("tmp"):
            # The /tmp the jail there shares with its container daemon, made with the daemon's
            # folders before the jail.
            plan.mounts.append((op, f"{run_dir}/daemon/tmp", *group[2:]))
            continue
        if launch.engine is not None and str(src) == launch.engine["socket"]:
            # Its container engine's socket there, made by the agent before the jail.
            plan.mounts.append((op, f"{run_dir}/esock/e.sock", *group[2:]))
            continue
        if getattr(launch, "appliance", None) is not None and str(src) == launch.appliance["socket"]:
            # The machine's OWN container daemon socket (its real Docker, which gives each
            # container its own user): bound straight into the jail so the entry's launcher drives
            # it. Its path on the machine is what the machine's probe reports (remote_agent.probe
            # "docker"); the launch was refused already if the machine has none (Machine.problem).
            plan.mounts.append((op, m.probe()["docker"], *group[2:]))
            continue
        if launch.stack is not None and launch.stack.get("gate") \
                and str(src) == launch.stack["gate"]:
            # Its stack's MCP gate's socket there, made by the agent before the jail.
            plan.mounts.append((op, f"{run_dir}/gsock/g.sock", *group[2:]))
            continue
        if launch.risk is not None and src == launch.risk:
            there = f"{run_dir}/risk.sock"
            plan.forwards.append((there, str(src)))
        elif src in launch.tunnels:
            there = f"{run_dir}/tunnel-{i}.sock"
            plan.forwards.append((there, str(src)))
        elif (home := brought_home.home_of(src, launch.shared)) or brought_home.home_of(src, launch.writable):
            there = f"{run_dir}/places/{i}"
            m.sh(f"mkdir -p -m 700 -- {shlex.quote(run_dir + '/places')}")
            if home and home != src and src.is_dir() and home in launch.staying \
                    and launch.staying[home](src.relative_to(home).as_posix(), src) is True:
                # (All of it stays here: the run there has an empty one for itself.)
                m.sh(f"mkdir -m 700 -- {shlex.quote(there)}")
                plan.mounts.append((op, there, *group[2:]))
                continue
            if plan.old is None:
                plan.old = file_lock.temporary_folder(prefix="hx-sent-", dir=spool_dir())
            old = Path(plan.old.name) / str(i)
            if home:
                old.mkdir()
                plan.sent[len(plan.back)] = _send_kept(m, launch, home, src, there, old)
            else:
                noted = note(src, old) if op == "--bind" and src.is_dir() else None
                with _without_keys(src, launch.keys, _is_project(launch, src)) as sent:
                    if noted is not None:
                        noted = plan.noted[len(plan.back)] = sent_as(noted, src, sent)
                    m._ship(sent, noted.digest if noted else tree_digest(sent), there)
            if op == "--bind":
                under = sorted(os.path.relpath(g[1], src) for g in launch.spec.mounts
                               if g[0] == "--ro-bind" and len(g) == 3
                               and src in Path(g[1]).parents)
                # (A place inside another one covered, as a copy Haskap gives in a file's place
                # is in its sealed folder, is covered by it.)
                under = [u for u in under
                         if not any(Path(o) in Path(u).parents for o in under)]
                if under:
                    plan.covered[len(plan.back)] = under
                plan.back.append((there, src))
        else:
            # A pinned tree (an installation, an adapter, an upstream copy): never one that
            # holds an account key (checked once per tree and set of keys).
            digest = tree_digest(src)
            _assert_no_keys(src, digest, launch)
            there = m.tree(src, digest)
        plan.mounts.append((op, there, *group[2:]))
    return plan


# Sends ``src``, a place in ``home``, which the entry keeps between runs, to ``there``. Returns: What was sent.
# Errors: RemoteRefused when it cannot be read or sent.
def _send_kept(m: Machine, launch: Launch, home: Path, src: Path, there: str, old: Path) -> brought_home.Sent:
    name = launch.names.get(home, launch.entry_name)
    try:
        return brought_home.send(home, src, launch.databases, _pack, lambda fh, digest: m._send(fh, digest, there),
                                 lambda p: _without_keys(p, launch.keys),
                                 home if launch.apart or home in launch.locked else launch.shared[0], old, spool_dir(),
                                 launch.staying.get(home, lambda _rel, _at: False), name)
    except (OSError, tarfile.TarError) as exc:
        raise RemoteRefused(f"what {name} keeps could not be sent to the machine: {exc}") from None


# Returns: ``env`` with every account key of ``keys`` (harness.entries.intercept.KeyPlan, or
#   None) replaced by its placeholder; a variable that held only a key not given is left out.
def _env_without_keys(env: dict[str, str], keys) -> dict[str, str]:
    if keys is None:
        return dict(env)
    out = {}
    for k, v in env.items():
        kept = keys.scrub(v)
        if kept or not v:
            out[k] = kept
            _looked_at(kept, keys, f"its variable {k}")
    return out


# Returns: ``value`` (a request to the machine's agent, or part of one) with every account key of ``keys`` (or None)
#   replaced in its texts. Errors: RemoteRefused when one cannot be.
def _said_without_keys(value, keys):
    if isinstance(value, dict):
        return {k: _said_without_keys(v, keys) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_said_without_keys(v, keys) for v in value)
    if not isinstance(value, str) or keys is None or not value:
        return value
    for v, r in keys.replacing().items():
        # (A short one could be part of any word: it is known where it stands by itself.)
        if v and len(v) < _MIN_WITHHELD and v in re.split(r"[\s=]", value):
            raise RemoteRefused(
                f"its command or its prompt has a word that is also your {getattr(keys, 'whose', {}).get(v, 'account')} key. That "
                f"has fewer than {_MIN_WITHHELD} characters, too few for Haskap to tell the two apart, so nothing was sent to the "
                "machine. A longer key or password, connected again on its page, helps")
        if len(v) >= _MIN_WITHHELD:
            value = value.replace(v, r)
    value = keys.forms().without(value.encode("utf-8", "surrogateescape")).decode("utf-8", "surrogateescape")
    _looked_at(value, keys, "its command")
    return value


# Errors: RemoteRefused, naming the account, when ``text``, what is sent of ``what``, still holds a key of ``keys`` in some form.
def _looked_at(text: str, keys, what: str) -> None:
    if whose := keys.left(text.encode("utf-8", "surrogateescape")):
        raise RemoteRefused(f"{what} holds your {whose}, so nothing was sent to the machine")


# A withheld key shorter than this (bytes) is not taken out of text by substring: it would
# also match unrelated words, so a place holding one is refused instead.
_MIN_WITHHELD = 8


# Returns: The keys of ``keys`` (harness.entries.intercept.KeyPlan, or None), each with what
#   stands for it in what is sent.
def _swaps(keys) -> list[tuple[bytes, bytes]]:
    return [(v.encode(), r.encode()) for v, r in (keys.replacing().items() if keys else ())
            if v]


# Puts the person's own files back as they were where the machine did not change them.
# Inputs: ``got`` (a place as brought back), ``here`` (the person's place), ``keys`` as for
#   _without_keys. A file whose content is still what shipping made of ``here``'s file is
#   given ``here``'s content. A file the machine changed has placeholders turned back only
#   into the keys ``here``'s file at that path held (what _without_keys took out of it), so
#   a key goes back only where it already was; a file the machine made, or one under a
#   place that is no longer a folder here, keeps its placeholders (the machine's jail only
#   ever saw those, and writing one out must not put the real key in the person's place).
#   ``project``: it is the working copy (_without_keys).
def _unscrub(got: Path, here: Path, keys, project: bool = False) -> None:
    swaps = _swaps(keys)
    if swaps and not project:
        for file in _holding(here, keys):
            to = got / file.relative_to(here) if file != here else got
            if to.is_symlink() or not to.is_file() or not to.resolve().is_relative_to(got.resolve()):
                continue
            pairs, was, now = [], file.read_bytes(), to.read_bytes()
            sent = keys.forms().without(_raw(was, swaps), pairs)
            back = was if now == sent else now
            for old, new in pairs if back is now else ():
                back = back.replace(new, old) if new else back
            if back != now:
                _written(to, back)
    if swaps:
        _PLACES.put_keys_back(got, here, swaps)


# Returns: Whether ``path`` is the run's working copy, by whatever name.
def _is_project(launch: Launch, path: Path) -> bool:
    project = getattr(launch, "project", None)
    return project is not None and os.path.realpath(path) == os.path.realpath(project)


# Yields: ``src`` (a run's place here) as it is shipped: itself when no file in it holds an
#   account key of ``keys`` (harness.entries.intercept.KeyPlan, or None), else a copy (in the
#   spool folder, removed after) in which each key is replaced by its placeholder, or by
#   nothing when it is not given (a tool's .env its adapter wrote, a config file). Links are
#   copied as links, never followed. Anywhere but in the working copy (``project``: the person's own files)
#   a key is looked for in its other forms too (harness.entries.key_forms), and once more when they are taken out.
# Errors: RemoteRefused, naming the file and the account, for a key that cannot be taken out of one.
@contextlib.contextmanager
def _without_keys(src: Path, keys, project: bool = False):
    swaps = _swaps(keys)
    others = bool(swaps) and not project and _PLACES.holds_key(src, keys.forms().signs)
    if not swaps or not (others or _holds_key(src, swaps)):
        yield src
        return
    short = [v for v, r in swaps if not r and len(v) < _MIN_WITHHELD]
    if short and _holds_key(src, [(v, b"") for v in short]):
        raise RemoteRefused(f"{src} holds a withheld key short enough to be ordinary text; "
                            "taking it out would damage the file, so the place is not sent")
    d = Path(tempfile.mkdtemp(prefix="hx-keys-", dir=spool_dir()))
    try:
        copy = d / "t"
        if src.is_dir() and not src.is_symlink():
            # (A pipe an agent left there is no more sent than without keys: _shippable.)
            plain_copy.copy_tree(src, copy, leave_out=[os.fsdecode(n) for n in SKIP])
        else:
            shutil.copy2(src, copy, follow_symlinks=False)
        _PLACES.take_keys_out(copy, swaps)
        for file in _holding(copy, keys) if others else ():
            made = keys.forms().without(file.read_bytes())
            if whose := keys.left(made):
                at = src / file.relative_to(copy) if file != copy else src
                raise RemoteRefused(f"{at} holds your {whose}, so nothing was sent to the machine")
            _written(file, made)
        yield copy
    finally:
        file_lock.rmtree(d, ignore_errors=True)


# Returns: The files of ``top`` (a folder or a file; no link is followed) that may hold a key of ``keys`` in another form.
def _holding(top: Path, keys) -> list[Path]:
    signs = keys.forms().signs
    if not signs or top.is_symlink() or not _PLACES.holds_key(top, signs):
        return []
    files = [top] if top.is_file() else [Path(d) / n for d, _dirs, names in os.walk(top) for n in names]
    return [f for f in files if f.is_file() and not f.is_symlink() and _PLACES.holds_key(f, signs)]


# Returns: ``data`` with each key of ``swaps`` in it replaced, as it is.
def _raw(data: bytes, swaps) -> bytes:
    for key, by in swaps:
        data = data.replace(key, by)
    return data


# Writes ``data`` over ``file``, a copy of Haskap's own, whatever its permissions, which it keeps.
def _written(file: Path, data: bytes) -> None:
    mode = file.stat().st_mode & 0o7777
    file.chmod(mode | 0o200)
    file.write_bytes(data)
    file.chmod(mode)


# The pinned trees found to hold no key of a set of keys: {(tree digest, keys' digest)}.
_CLEAN: set[tuple[str, str]] = set()


# Errors: RemoteRefused when pinned tree ``src`` (its digest ``digest``) holds an account key of
#   ``launch``'s (none should: they are installations and Haskap's own files).
def _assert_no_keys(src: Path, digest: str, launch: Launch) -> None:
    import hashlib

    keys = launch.keys
    swaps = _swaps(keys)
    if not swaps:
        return
    fp = hashlib.sha256(b"\0".join(sorted(v for v, _ in swaps))).hexdigest()
    if (digest, fp) in _CLEAN:
        return
    if _holds_key(src, swaps):
        raise RemoteRefused(f"{launch.entry_name}: {src} would carry one of its account keys to "
                            "the machine, so it is not sent")
    _CLEAN.add((digest, fp))


# Returns: Whether a file in ``src`` (or ``src`` itself) holds one of ``swaps``' keys.
def _holds_key(src: Path, swaps) -> bool:
    return _PLACES.holds_key(src, [v for v, _ in swaps])


# Returns: ``cmd`` (the jail command built here) with this computer's system places taken
#   out, and the index where the machine puts its own.
# Errors: RemoteRefused when they are not where jail.argv puts them.
def _without_view(cmd: list[str]) -> tuple[list[str], int]:
    from harness.runtime import host_view, jail

    view = host_view.runtime_args()
    at = 1 + len(jail.BASE_FLAGS)
    if cmd[at:at + len(view)] != view:
        raise RemoteRefused("the sandbox's system places are not where they were expected")
    return [*cmd[:at], *cmd[at + len(view):]], at


# Runs ``launch`` on machine ``m``: ships what it needs, opens the tunnels, starts the jail
# there and relays ``ops`` (an iterator of "pause" | "resume" | "stop", ending when the
# run goes away) until it exits; then brings back what it wrote.
# Inputs: ``send`` gets the broker's events ({"event": "started"}, then "exited"); ``on_start``
#   is given the session (for stopping it when the broker stops).
# Returns: Nothing; every outcome is sent.
# Errors: RemoteRefused before anything started there (nothing ran then).
def run(m: Machine, launch: Launch, send, ops, on_start=None) -> None:
    from harness.entries.broker import FORWARDER
    from harness.runtime import jail

    why = m.problem(launch)
    if why:
        raise RemoteRefused(f"{launch.entry_name}: {why}")
    root = m.probe()["root"]
    run_dir = f"{root}/runs/{uuid.uuid4().hex[:12]}"
    # Haskap's folder there and each run's are the user's alone.
    m.sh(f"mkdir -p -m 700 -- {shlex.quote(root)} && chmod 700 -- {shlex.quote(root)} && "
         f"mkdir -p -m 700 -- {shlex.quote(root + '/runs')}")
    machine = getattr(launch, "machine", "")
    _cleared(m, machine, root)
    here = _noted(launch, root, run_dir)
    try:
        m.sh(f"mkdir -p -m 700 -- {shlex.quote(run_dir)}")
    except BaseException:
        if here is not None:
            here.kept()
        raise
    # Its pinned images' one way out there (a container engine's or a service stack's).
    pins = {**((launch.engine or {}).get("images") or {}),
            **((launch.stack or {}).get("images") or {})}
    # An image assembled from a lock there (harness.runtime.deb_image): its base image's pin.
    pins.update(_assembled_bases(launch))
    pull = PullGate(pins) if pins else None
    began, fetched = [], False

    def starts(session) -> None:
        began.append(session)
        if on_start is not None:
            on_start(session)

    try:
        exited = _run(m, launch, run_dir, send, ops, starts, jail, FORWARDER, pull)
        fetched = not exited.pop("not_back", False)
    except RemoteRefused as exc:
        fetched = not isinstance(exc, NotFetched)
        raise
    except BaseException:
        fetched = not began
        raise
    finally:
        if pull is not None:
            pull.close()
        # (What is there alone is never taken away. Of the accounts it holds placeholders, no key.)
        if fetched:
            _clean(m, run_dir, here)
        elif here is not None:
            here.kept()
    told, gone = [], set()
    if not fetched and here is not None:
        # (What holds no work of the person's goes now, if the machine answers again; else at the next run there.)
        gone = _cleared(m, machine, root)
    left = [(one, _brought(m, one.what)) for one in (_left_there(machine, root) if machine else ())]
    if not fetched and run_dir not in gone and not any(one.what.get("run") == run_dir for one, _said in left):
        told.append(_stays(run_dir))
    told += [_work_left(one.what) if said is None else said for one, said in left
             if said or said is None and not one.what.get("told")]
    if told:
        exited = {**exited, "problems": [*(exited.get("problems") or ()), *told]}
    # Sent once the run's folder there is gone and what it wrote is back here.
    try:
        send(exited)
    except BaseException:
        for one, _said in left:
            one.kept()
        raise
    for one, said in left:
        if said is None:
            _changed(one, {**one.what, "told": True})
        else:
            # (Once it was told where its work is here.)
            _clean(m, str(one.what["run"]), one)


# Removes run folder ``run_dir`` on ``m``, of which all is here. ``here`` (its note, or None) stays for a later run when it
#   cannot be: as it is while its run goes on there all the same, which may write more, else without any work.
def _clean(m: Machine, run_dir: str, here) -> None:
    try:
        if m._agent("clean", run_dir, ok=(0, 3)).returncode == 3:
            if here is not None:
                here.kept()
        elif here is not None:
            here.done()
    except (RemoteRefused, OSError, subprocess.TimeoutExpired):
        if here is not None:
            _changed(here, {**here.what, "work": {}})


# Has ``what`` noted in place of ``one``, for a later run. Where that cannot be written, ``one`` stays as it is.
def _changed(one: left_over.Note, what: dict) -> None:
    try:
        left_over.note(one.path.parent.name, what).kept()
    except OSError:
        one.kept()
    else:
        one.done()


# Returns: The sentence on a run whose folder on the machine, ``run_dir``, stays there, as what it changed is nowhere else.
def _stays(run_dir: str) -> str:
    return (f"What this run may have changed is still on the machine, in {run_dir} there. The next run on that "
            "machine brings it here, into a folder of its own. Delete it there when you do not need it.")


# The notes of the runs' folders on machines (left_over), of the work of theirs that stays there, and the machines whose older
#   folders were looked through already.
LEFT, WORK = "machine-runs", "machine-work"
_LOOKED: set[tuple[str, str]] = set()


# Returns: The note of ``launch``'s run in ``run_dir`` on its machine, for a later run to clear up by; None where there is none.
def _noted(launch: Launch, root: str, run_dir: str):
    if not getattr(launch, "machine", ""):
        return None
    try:
        return left_over.note(LEFT, {"machine": launch.machine, "root": root, "run": run_dir, "of": launch.entry_name,
                                     "at": time.time(), "work": _work(launch), "keys": bool(_swaps(getattr(launch, "keys", None)))})
    except OSError:
        return None


# Returns: {the number of a place of the run's: where it is here} of those that hold the person's work: the working copy
#   and the outputs, as far as the run may write there.
def _work(launch: Launch) -> dict[str, str]:
    of = [os.path.realpath(p) for p in (getattr(launch, "project", None), getattr(launch, "results", None)) if p is not None]
    return {str(i): g[1] for i, g in enumerate(launch.spec.mounts) if g[0] == "--bind" and len(g) == 3
            and any(os.path.realpath(g[1]) == p or os.path.realpath(g[1]).startswith(p + os.sep) for p in of)}


# Clears away, on machine ``machine`` whose folder for Haskap is ``root``, the folders of runs from here that ended
#   without (Haskap was killed, or the machine could not be reached), but for the work in them that nobody has fetched,
#   which is noted (WORK), and once the logins that versions before kept in older ones (remote_agent.old_logins). One whose
#   run goes on there is left alone. What cannot be cleared now stays for the next run.
# Returns: The folders that are gone, as their runs had changed nothing of the person's.
def _cleared(m: Machine, machine: str, root: str) -> set[str]:
    gone = set()
    for one in left_over.gone(LEFT) if machine else ():
        run_dir = str(one.what.get("run") or "")
        if one.what.get("machine") != machine or one.what.get("root") != root \
                or not re.fullmatch(re.escape(root) + r"/runs/[0-9a-f]{12}", run_dir):
            continue
        work = one.what.get("work")
        work = {n: p for n, p in work.items() if n.isdigit() and isinstance(p, str)} if isinstance(work, dict) else {}
        with contextlib.suppress(RemoteRefused, OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
            got = json.loads(m._agent("strip", run_dir, *work).stdout)
            if got.get("goes_on"):
                continue
            stay = {n: work[n] for n in got["stay"] if n in work}
            if stay:
                left_over.note(WORK, {**one.what, "work": stay, "told": False}).kept()
            else:
                gone.add(run_dir)
            one.done()
    if (machine, root) not in _LOOKED:
        with contextlib.suppress(RemoteRefused, OSError, subprocess.TimeoutExpired):
            m._agent("old-logins", root)
            _LOOKED.add((machine, root))
    return gone


# Returns: The notes of the work that stays on machine ``machine``, in ``root``, each locked until it is ``kept``, ``done``, or
#   ``_changed`` to one that the person was told of.
def _left_there(machine: str, root: str) -> list[left_over.Note]:
    out = []
    for one in left_over.gone(WORK):
        if one.what.get("machine") == machine and one.what.get("root") == root \
                and isinstance(one.what.get("work"), dict):
            out.append(one.held())
    return out


# Brings here the work of a cut-off run that stays on ``m``, as its note ``what`` has it: into a folder of its own, as the
#   person may have gone on in the project since. The machine's copy is not touched.
# Returns: What the person is told of it, "" when it is there no more; None when it could not be brought.
def _brought(m: Machine, what: dict) -> str | None:
    work, folder = what["work"], None
    try:
        there = json.loads(m._agent("strip", str(what["run"]), *work).stdout).get("stay")
        if not there:
            return None if there is None else ""
        folder = Path(tempfile.mkdtemp(prefix=KEPT, dir=spool_dir()))
        out = m.fetch([f"{what['run']}/places/{n}" for n in there], folder)
        named = {}
        for i, n in enumerate(there):
            to = folder / f"{Path(work[n]).name}{'' if i == 0 else f'-{i}'}"
            os.rename(folder / str(i), to)
            named[to] = work[n]
    except NotFetched:
        pass
    except RemoteRefused as exc:
        # (Refused, it is here as the machine sent it.)
        if folder is not None:
            file_lock.rmtree(folder, ignore_errors=True)
            return f"{_cut_off(what)}, and {exc}"
        return None
    except (*BROKEN, AttributeError, KeyError, subprocess.TimeoutExpired):
        pass
    else:
        more = " Links in it that lead out of it were left out." if any(out.values()) else ""
        return (f"{_cut_off(what)}, and what it changed on this machine was brought back now: "
                + ", ".join(f"{to} (of {here})" for to, here in named.items())
                + f".{more}{_without(what)} Your project here is as it was. Delete that folder when you do not need it. {NOT_KEPT_THERE}")
    if folder is not None:
        file_lock.rmtree(folder, ignore_errors=True)
    return None


# Returns: How what is said of a cut-off run begins, as its note ``what`` has it.
def _cut_off(what: dict) -> str:
    try:
        at = time.strftime(" of %Y-%m-%d %H:%M", time.localtime(float(what["at"])))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        at = ""
    return f"A run of {what.get('of') or 'an entry'}{at} was cut off"


# Returns: What is said of the keys that are not in that work, as they never went there: "" where the run had none.
def _without(what: dict) -> str:
    return " Where a file of it held the key of an account of yours, a placeholder or nothing is in its place." \
        if what.get("keys") else ""


NOT_KEPT_THERE = "What the run kept for itself there, such as its chat and its memory, is not kept."


# Returns: The sentence on the work that stays on a machine, as its note ``what`` has it.
def _work_left(what: dict) -> str:
    of = ", ".join(f"{what.get('run')}/places/{n} (of {here})" for n, here in what["work"].items())
    return (f"{_cut_off(what)}, and what it changed on this machine was not brought back "
            f"here. Haskap keeps it on the machine: {of}.{_without(what)} It tries again with each run there. Delete it there when you "
            f"do not need it. {NOT_KEPT_THERE}")


# Returns: The own programs part of a run's request: {"programs": launch.own_programs,
#   "secret_rel": the secret places under a home (own_programs.secret_rel), "root": Haskap's
#   folder there}, or None.
def _own_programs_request(m: Machine, launch: Launch):
    if not launch.own_programs:
        return None
    from harness.entries import own_programs

    return {"programs": [dict(p) for p in launch.own_programs],
            "secret_rel": own_programs.secret_rel(), "root": m.probe()["root"]}


# Returns: The "exited" event to send (after the run's folder there is removed).
def _run(m: Machine, launch: Launch, run_dir: str, send, ops, on_start, jail,
         forwarder: Path, pull=None) -> dict:
    plan = _map_mounts(m, launch, run_dir)
    forward = None
    if launch.spec.forward is not None:
        there = f"{run_dir}/proxy.sock"
        # Through the run's KeyGate when its jail holds placeholders for account keys.
        gate = getattr(launch.keys, "gate", None)
        plan.forwards.append((there, str(gate.path if gate is not None
                                         else launch.spec.forward.socket)))
        from dataclasses import replace

        # Its in-jail relay: the transparent way out's own (netjail_forward), else the
        # forwarder every jail has.
        relay = (launch.spec.forward.forwarder if launch.spec.forward.transparent
                 else Path(forwarder))
        # (Started by the machine's Python: this computer's native relay is not there.)
        forward = replace(launch.spec.forward, socket=Path(there),
                          forwarder=Path(m.tree(Path(relay))), helper=None)
    display = None
    if launch.display:
        # Its own X server there (the machine's own Xvfb, else the pinned one shipped): the
        # socket folder bound into its jail at /tmp/.X11-unix.
        from harness.runtime import display as display_mod

        server = (display_mod.Server(binary=display_mod.SYSTEM_XVFB) if m.probe().get("xvfb")
                  else launch.display_pinned)
        display = _display_request(m, server, run_dir, jail)
        plan.mounts.append(("--bind", display["dir"], "/tmp/.X11-unix"))
    daemon = _daemon_request(m, launch, plan, run_dir) if launch.daemon is not None else None
    if pull is not None:
        plan.forwards.append((f"{run_dir}/pull.sock", str(pull.path)))
    engine = _engine_request(m, launch, plan, run_dir) if launch.engine is not None else None
    stack = _stack_request(m, launch, plan, run_dir) if launch.stack is not None else None
    appliance = _appliance_request(m, launch, run_dir) if launch.appliance is not None else None
    appliance_env: dict[str, str] = {}
    if appliance is not None:
        # A machine-side home for the appliance, bound into the jail at the SAME path, so the
        # launcher uses one path both to read and write ARTEX's data and as the source of the
        # Docker -v mounts its containers need (the daemon resolves -v against the machine's own
        # files, not the jail's). The machine's own Docker socket path is given the same way, for
        # the one container ARTEX gives the daemon so it can start its per-task containers.
        ahome = f"{run_dir}/appliance-home"
        m.sh(f"mkdir -p -m 700 -- {shlex.quote(ahome)}")
        plan.mounts.append(("--bind", ahome, ahome))
        appliance_env = {"HASKAP_APPLIANCE_HOME": ahome,
                         "HASKAP_APPLIANCE_DOCKER": appliance["docker_host"]}
        if appliance["egress"] and appliance["proxy_port"]:
            # The appliance's own way out: a reverse tunnel home to the run's way-out socket, kept
            # separate from the launcher's jail (the launcher keeps the machine network it needs to
            # drive the appliance). Its containers reach it through the machine's host gateway,
            # where the agent's relay carries them to this tunnel (remote_agent
            # ._appliance_egress_relay). The launcher points ARTEX there (HASKAP_APPLIANCE_PROXY).
            there = f"{run_dir}/appliance-proxy.sock"
            plan.forwards.append((there, launch.appliance["way_out_here"]))
            appliance["way_out"] = there
            appliance_env["HASKAP_APPLIANCE_PROXY"] = f"host.docker.internal:{appliance['proxy_port']}"
    # Its environment reaches its program through a descriptor there too (ENV_FD), behind the
    # forwarder or env_exec (shipped like any tree), never in the start environment of
    # bubblewrap or the forwarder there (harness.runtime.env_exec).
    from harness.runtime import env_exec

    spec = jail.JailSpec(chdir=launch.spec.chdir, mounts=tuple(plan.mounts), forward=forward,
                         root_ro=launch.spec.root_ro, env_fd=ENV_FD, here=False,
                         env_exec="" if forward is not None
                         else m.tree(Path(env_exec.__file__)))
    from harness.entries.broker import Refused

    try:
        cmd = jail.argv(spec, launch.argv, missing=Refused(
            "bubblewrap (bwrap) is not installed here, so the sandbox for the machine "
            "cannot be built"))
    except Exception as exc:  # noqa: BLE001 - confine_check refusals included
        raise RemoteRefused(str(exc)) from None
    if forward is not None and forward.transparent:
        cmd = _transparent_for_machine(m, cmd, jail)
    netjail = None
    if forward is not None and forward.transparent:
        # The jail's network is made there by netjail (shipped in the kit), started by the
        # agent before bubblewrap: what is sent is the jail command alone.
        # (With its WHOIS look-ups' port too: netjail.py's --whois.)
        # (And the person's service hosts' ports: netjail.py's --ports.)
        at, whois, ports = 5, False, ""
        while cmd[at] in ("--whois", "--ports"):
            if cmd[at] == "--whois":
                whois, at = True, at + 1
            else:
                ports, at = cmd[at + 1], at + 2
        netjail = {"tcp": int(cmd[3]), "dns": int(cmd[4]), **({"whois": True} if whois else {}),
                   **({"ports": [int(p) for p in ports.split(",") if p]} if ports else {})}
        cmd = cmd[at + 1:]
    sent, view_at = _without_view(cmd)
    with file_lock.temporary_folder(prefix="hx-kit-") as d:
        kit = m.tree(build_kit(Path(d)))
    guard = None
    if launch.guard and m.guard_ok():
        # Its command, what that starts in turn (broker._starts), and what the jail starts it
        # behind (the forwarder, or env_exec).
        started = jail.started(spec, launch.argv)
        trust = [launch.argv, *(launch.guard.get("starts") or [])] + (
            [started] if started != list(launch.argv) else [])
        guard = {"enforce": bool(launch.guard.get("enforce")), "agent": launch.guard["agent"],
                 # Its marked processes checked at exec (execve_guard's marked), as here.
                 "marked": bool(launch.guard.get("marked")),
                 "record": f"{run_dir}/execve-audit.jsonl" if launch.guard.get("record")
                 else "", "risk": f"{run_dir}/risk.sock" if launch.risk else "",
                 "trust": trust}
    from adapters._shared.host_agents import CONFINED_SHELL_MARK
    from harness.entries.broker import START_ENV

    # Bubblewrap there starts with START_ENV; the program's environment is written to ENV_FD.
    request = {"kit": kit, "argv": sent, "view_at": view_at, "env": dict(START_ENV),
               "program_env": {**_env_without_keys(launch.env, launch.keys), **appliance_env},
               "env_fd": ENV_FD, "run_dir": run_dir, "work": list(_work(launch)),
               # Its login shell, named in a passwd the machine writes for its own user.
               "login": ({"shell": launch.login_shell, "prefix": f"{run_dir}/login",
                          "kind": "confined" if CONFINED_SHELL_MARK in Path(
                              launch.login_shell).read_text(encoding="utf-8") else "checked"}
                         if launch.login_shell else None),
               "gpu": launch.gpu, "sockets": [there for there, _ in plan.forwards],
               "netjail": netjail,
               "guard": guard, "display": display, "daemon": daemon, "engine": engine,
               "stack": stack, "appliance": appliance,
               # Another machine's programs it runs (install.emulators): each emulator, shipped
               # as a pinned tree of its own, registered there by the kit's binfmt_jail in a
               # binfmt_misc of the jail's own user namespace before its network and bubblewrap
               # start, as harness.runtime.jail.emulated does here.
               # Its own programs' folders there (never shipped), and the secret places under a
               # home its agent guards them from (harness.entries.own_programs).
               "own_programs": _own_programs_request(m, launch),
               "emulate": [[str(machine), m.tree(Path(program))]
                           for machine, program in getattr(launch.spec, "emulate", ())],
               "limit": ({"memory_mb": int(launch.memory_mb),
                          "tasks_max": int(launch.tasks_max or 0)}
                         if launch.memory_mb and not m.limits_held_by_instance else None)}
    request = _said_without_keys(request, launch.keys)
    session = m.t.session(agent_command("run"), plan.forwards)
    if on_start is not None:
        on_start(session)
    try:
        session.stdin.write(json.dumps(request).encode() + b"\n")
        session.stdin.flush()
    except OSError:
        pass
    first = _event(session)
    if first.get("event") != "started":
        _finish(session)
        if first.get("event") != "refused":
            # (It may have started all the same.)
            raise NotFetched(f"{launch.entry_name} did not start on the machine, as far as Haskap can tell: {_lost(session)}. "
                             f"{_stays(run_dir)}")
        raise RemoteRefused(f"{launch.entry_name} did not start on the machine: {first.get('reason')}")
    # Its stack's events (each step up; its egress's connections, here) so far.
    records = (launch.stack or {}).get("records")
    told = len(records) if records is not None else 0
    stack_events = [*(first.get("stack_events") or []), *(records or [])[:told]]
    send({"event": "started", "pid": first.get("pid"), "machine": True,
          # Which protections keep the grant from its commands there (the machine's own
          # Landlock ABI: remote_agent).
          **({"protections": first["protections"]} if first.get("protections") else {}),
          **({"memory": first["memory"]} if first.get("memory") else {}),
          **({"stack_events": stack_events} if launch.stack is not None else {}),
          # What its jail there was given of each account (a placeholder, or nothing).
          **({"key_events": list(launch.keys.said)} if getattr(launch.keys, "said", None)
             else {})})
    stopped = threading.Event()

    def relay() -> None:
        for op in ops:
            if op == "stop":
                stopped.set()
            with contextlib.suppress(OSError, ValueError):
                session.stdin.write(op.encode() + b"\n")
                session.stdin.flush()
        # The run went away: the jail there is stopped (end of its input).
        stopped.set()
        with contextlib.suppress(OSError, ValueError):
            session.stdin.write(b"stop\n")
            session.stdin.close()

    threading.Thread(target=relay, daemon=True).start()
    exited = _event(session)
    _finish(session)
    if exited.get("event") != "exited":
        exited = {"event": "exited", "returncode": -1, "stopped": stopped.is_set(),
                  "output": "the connection to the machine was lost: " + _lost(session)}
    if records is not None and (records[told:] or exited.get("stack_events")):
        # Its stack's end jobs, gate refusals and peak memory there, and its egress's
        # connections here since it started.
        exited = {**exited, "stack_events": [*(exited.get("stack_events") or []),
                                             *records[told:]]}
    lost: list[str] = []
    try:
        problem = _bring_back(m, plan, launch, run_dir, guard, lost)
    finally:
        if plan.old is not None:
            plan.old.cleanup()
    gate = getattr(launch.keys, "gate", None)
    signed = list(getattr(launch.keys, "resigned", None) or ())
    if (gate is not None and gate.records) or signed:
        # Each request the gate put an account's key in, here, and each presigned URL signed
        # again in what the run wrote (intercept.resign_outputs).
        exited = {**exited, "key_events": [*(gate.records if gate is not None else ()),
                                           *signed]}
    if left := [str(r["problem"]) for r in [*(gate.records if gate is not None else ()),
                                            *signed] if r.get("problem")]:
        # A presigned URL that could not be signed again here, or a password the gate did not
        # give a server (key_wire), said in the run's outcome.
        exited = {**exited, "problems": [*(exited.get("problems") or ()), *left]}
    if plan.told:
        exited = {**exited, "problems": [*(exited.get("problems") or ()), *plan.told]}
    if lost:
        exited["not_back"] = True
    if problem:
        exited = {**exited, "returncode": -1,
                  "output": (str(exited.get("output") or "") + "\n" + problem).strip()}
    return {**exited, "stopped": bool(exited.get("stopped")) or stopped.is_set()}


# Brings back the run's writable places and the exec record. ``nothing`` is given why, for what is on the machine alone then.
# Returns: "" or what could not be brought back.
def _bring_back(m: Machine, plan: _Plan, launch: Launch, run_dir: str, guard, nothing: list[str] | None = None) -> str:
    paths = [there for there, _ in plan.back]
    record = guard.get("record") if guard else ""
    if record:
        paths.append(record)
    if not paths:
        return ""
    with file_lock.temporary_folder(prefix="hx-back-", dir=spool_dir()) as d:
        try:
            covered, noted = getattr(plan, "covered", None) or {}, getattr(plan, "noted", None) or {}
            left = (m.fetch(paths, Path(d), covered) if covered else m.fetch(paths, Path(d))) or {}
        except RemoteRefused as exc:
            if isinstance(exc, NotFetched) and nothing is not None:
                nothing.append(str(exc))
            return str(exc)
        lost = []
        for i, (_there, here) in enumerate(plan.back):
            got = Path(d) / str(i)
            if os.path.lexists(got):
                sent = plan.sent.get(i)
                what = "what the entry wrote" if sent is None else f"what {sent.name or launch.entry_name} keeps"
                try:
                    plan.told += _put_back(got, here, sent, tuple(covered.get(i, ())), left.get(i, []), launch,
                                           noted.get(i))
                except BROKEN as exc:
                    # (A full disk, for one: what came back is not taken away with this folder.)
                    lost.append(f"{what} could not all be put back here: {why_not(exc)}{(where := kept_copy(got))}")
                    if where.startswith(NOWHERE) and nothing is not None:
                        nothing.append(lost[-1])
        if record and launch.guard and launch.guard.get("record"):
            got = Path(d) / str(len(plan.back))
            try:
                if got.is_file():
                    with open(launch.guard["record"], "ab") as out:
                        out.write(got.read_bytes())
            except OSError as exc:
                lost.append(f"the record of the programs it started could not be kept here: {exc}")
    return "\n".join(lost)


# Puts ``got``, the copy of a place that came back, on the place, ``here``: for one the entry keeps (``sent``, else None) only what
#   the run changed, and for any other, ``noted``, all but what changed here meanwhile. ``kept``: what the jail could not change
#   in it; ``left``: what was left out of it (Machine.fetch).
# Returns: What the person should know of it, a sentence each. Errors: RemoteRefused, OSError.
def _put_back(got: Path, here: Path, sent: brought_home.Sent | None, kept: tuple[str, ...], left: list[tuple[str, str]],
              launch: Launch, noted: Noted | None = None) -> list[str]:
    left = inward(got, here, left, _seen_as(launch, here), kept, sent)
    # (Before the keys are back in it: compared with what was sent.)
    made, gone = brought_home.changed(got, sent, kept, left) if sent is not None else ([], [])
    mine = meanwhile(noted, here, got, kept)
    if getattr(launch.keys, "swaps", None):
        # Presigned URLs its jail made with an account's placeholder, signed again with the key
        # here (harness.entries.intercept.resign_outputs).
        from harness.entries import intercept

        launch.keys.resigned.extend(intercept.resign_outputs(got, launch.keys))
    _unscrub(got, here, launch.keys, _is_project(launch, here))
    if sent is None:
        return mirror(got, here, kept, left, _had_there(launch, here), mine)
    return brought_home.put_back(got, sent, made, gone, launch.entry_name, left)


# Keeps ``got``, a copy of what came back that could not all be put in place, here.
# Returns: What is said of it: where it is, or that it could not be kept.
def kept_copy(got: Path) -> str:
    def keep(d: Path) -> Path:
        os.rename(got, d / got.name)
        with contextlib.suppress(FileNotFoundError):
            shutil.copytree(got.parent / brought_home.TWINS, d / brought_home.TWINS)
        return d / got.name
    return _kept(keep, ". You can delete it when you do not need it")


# Returns: The paths that the run's jail there has place ``here`` at.
def _seen_as(launch: Launch, here: Path) -> list[str]:
    binds = [g for g in launch.spec.mounts if len(g) == 3 and g[0] in ("--ro-bind", "--bind")]
    return [str(Path(at) / here.relative_to(src)) for _, src, at in binds if here == Path(src) or Path(src) in here.parents]


# Returns: When ``here`` is the project the run works in, the places it had on the machine too, at their paths here; else None.
def _had_there(launch: Launch, here: Path) -> list[Path] | None:
    at = Path(getattr(launch.spec, "chdir", "") or "/")
    if here != at and here not in at.parents:
        return None
    return [Path(g[2]) for g in launch.spec.mounts if len(g) == 3 and g[0] in ("--ro-bind", "--bind")]


# Returns: ``cmd`` (a transparent way out's jail command built here) as the machine runs it:
#   the resolver configuration it binds (jail.RESOLV_CONF, a file of Haskap's here) the machine's
#   copy of it, and the user its namespace maps back to the machine's own user (its uid and gid
#   there, not this computer's).
def _transparent_for_machine(m: Machine, cmd: list[str], jail) -> list[str]:
    facts = m.probe()
    out = list(cmd)
    resolv = str(jail.RESOLV_CONF)
    copy = m.tree(Path(resolv)) if resolv in out else ""
    for i, a in enumerate(out):
        if a == resolv:
            out[i] = copy
        elif a in ("--uid", "--gid") and i > 0 and i + 1 < len(out) and \
                "--unshare-user" in out[max(0, i - 3):i]:
            out[i + 1] = str(facts.get("uid" if a == "--uid" else "gid", out[i + 1]))
    return out

# Returns: What the agent is told to make ready for an appliance (sandbox.needs
#   "machine-appliance"): the images to pull on the machine's own container daemon, by digest, and
#   that daemon's socket (the machine's, from its probe). The socket itself is bound into the jail
#   by _map_mounts; here it names the daemon the agent pulls on. When the appliance has egress and
#   the run has a way out, it also names the way-out socket on the machine (the reverse tunnel home)
#   and the port the agent's egress relay listens on for its containers. No sandbox is built here:
#   the machine's daemon is the sandbox, and the entry's launcher brings the containers up on it.
def _appliance_request(m: Machine, launch: Launch, run_dir: str) -> dict:
    # The way out (``way_out``) and whether it is wired (``egress``) are filled by _run, which has
    # the run's way-out socket and sets up the appliance's own reverse tunnel to it.
    return {"images": dict(launch.appliance.get("images") or {}),
            "docker_host": m.probe()["docker"],
            "egress": bool(launch.appliance.get("egress"))
            and bool(launch.appliance.get("way_out_here")),
            "way_out": "", "proxy_port": int(launch.appliance.get("proxy_port") or 0)}


# Returns: The container daemon part of a run's request (harness.runtime.podman_engine's
#   settings and sandbox, built here by the same code as on this computer, for the machine's
#   paths): the pinned Podman release shipped like any tree; its image store the machine's own
#   for this entry (kept between its runs there); its work folder and socket in the run's
#   folder; its way out the run's (the same tunnel home its jail has); and, at the paths the
#   run's programs name them by, the machine's copies of the run's read-only and writable
#   places and the run's service sockets (tunnels home), as its jail has them.
def _daemon_request(m: Machine, launch: Launch, plan: _Plan, run_dir: str) -> dict:
    from harness.entries import ask_person, meter_service, rendered_skills, signin_hold
    from harness.entries.broker import (
        DOCKER_INSIDE,
        PROXY_PORT,
        RISK_INSIDE,
        daemon_covers,
    )
    from harness.runtime import podman_engine

    release = m.tree(Path(launch.daemon["podman"]))
    local_home = podman_engine.podman_home()
    home = f"{release}/{local_home.relative_to(Path(launch.daemon['podman'])).as_posix()}"
    work = f"{run_dir}/daemon"
    store = f"{m.probe()['root']}/container-storage/{launch.daemon['store']}"
    sock = f"{run_dir}/dsock/podman.sock"
    services = {RISK_INSIDE, meter_service.SOCKET_INSIDE, ask_person.SOCKET_INSIDE,
                rendered_skills.SOCKET_INSIDE, signin_hold.SOCKET_INSIDE}
    from harness.entries import intercept

    readable, writable, sockets = [], [], []
    trust: dict[str, str] = {}
    for want, there in _pairs(launch, plan):
        if len(want) != 3 or want[0] not in ("--ro-bind", "--bind"):
            continue
        if want[2] == intercept.KEYS_CA_INSIDE and getattr(launch.keys, "gate", None) is not None:
            # The run's authority (its jail holds account keys' placeholders, its way out the
            # run's KeyGate, as its containers' is): in the daemon's sandbox, and given to every
            # container it runs with the variables that point TLS clients at it.
            readable.append((there[1], want[2]))
            trust = intercept.ca_env(Path(intercept.KEYS_CA_INSIDE))
        elif want[2] in services:
            sockets.append((there[1], want[2]))
        elif want[1] == want[2] and want[2] != DOCKER_INSIDE:
            (readable if want[0] == "--ro-bind" else writable).append((there[1], want[2]))
    way_out = f"{run_dir}/proxy.sock" if launch.spec.forward is not None else None
    # The machine's system Python (Machine.problem requires it), which its sandbox sees.
    return {"files": podman_engine.configs(
                Path(home), Path(work), Path(store), python="/usr/bin/python3", env=trust,
                volumes=(intercept.KEYS_CA_INSIDE,) if trust else ()),
            # (What covers the run's writable places in its jail there covers their copies too.)
            "spec": {"covers": podman_engine.cover_rows(
                daemon_covers([there for _want, there in _pairs(launch, plan)], [(b, a) for a, b in writable]),
                [a for a, _b in writable]), **podman_engine.sandbox_spec(
                home, work, store, sock, way_out=way_out, readable_at=readable,
                writable_at=writable, sockets_at=sockets, also_ports=(PROXY_PORT,),
                system=None, uid=int(m.probe().get("uid") or 0), gid=0,
                # Containers in cgroups of their own where the daemon's scope is delegated
                # (remote_agent: Delegate=yes); otherwise in the daemon's, as before.
                cgroups=True)},
            "work": work, "storage": store, "socket": sock,
            "memory_mb": int(launch.daemon["memory_mb"])}


# Returns: Each mount of the jail as built here with the one there that replaces it
#   (_map_mounts; what _run adds after them, a display's folder, is not among them).
def _pairs(launch: Launch, plan: _Plan) -> list[tuple[tuple, tuple]]:
    return list(zip(launch.spec.mounts, plan.mounts[:len(launch.spec.mounts)], strict=True))


# Returns: The path there of ``here``, a place of the run's jail (one of its binds) or a path
#   in one: its copy there, as the jail there has it (the deepest bind that holds it).
# Errors: RemoteRefused when the jail has no bind holding it.
def _machine_path(launch: Launch, plan: _Plan, here: str) -> str:
    want_p, best = Path(here), None
    for want, there in _pairs(launch, plan):
        if len(want) != 3 or want[0] not in ("--ro-bind", "--bind"):
            continue
        src = Path(want[1])
        if (want_p == src or src in want_p.parents) and (
                best is None or len(src.parts) > len(best[0].parts)):
            best = (src, there[1])
    if best is None:
        raise RemoteRefused(f"{launch.entry_name}'s containers are given {here}, which its "
                            "sandbox on the machine does not have")
    rel = want_p.relative_to(best[0]).as_posix()
    return best[1] if rel == "." else f"{best[1]}/{rel}"


# Returns: Whether the machine's own systemd user scope holds each container (or the stack) to
#   its memory limit there: where it can (as here); else the limit is the Incus instance's
#   (Machine.problem refuses a machine with neither).
def _scoped(m: Machine) -> bool:
    return bool(m.probe().get("scope"))


# Returns: The container engine part of a run's request (harness.runtime.container_engine's,
#   started there by the agent with the same settings as broker._engine_for and
#   _pack_engine_for here): its pinned images, pulled there by digest through the run's pull
#   gate home (PullGate) into its image store, the entry's own there (kept between its runs);
#   its work folder and socket in the run's folder; its containers' way out the run's (the same
#   tunnel home its jail has) and every exec checked by the run's risk service (through its
#   tunnel home); its memory limit; and for a pack's container tools the machine's copies of the
#   run's places and of the pack's folders, and the jail's own covers as they are there.
# Errors: RemoteRefused for a place its jail there does not have.
def _engine_request(m: Machine, launch: Launch, plan: _Plan, run_dir: str) -> dict:
    from harness.entries.broker import FORWARDER, PROXY_PORT

    e = launch.engine
    pairs = _pairs(launch, plan)
    covers = []
    for g in e.get("covers") or e.get("given_covers") or ():
        at = next((there for want, there in pairs if tuple(want) == tuple(g)), None)
        if at is None:
            raise RemoteRefused(f"{launch.entry_name}'s containers' covers are not its "
                                "sandbox's")
        covers.append(list(at))
    # What its containers may ask to be given, by the names the jail there has for it.
    there = {tuple(want): at for want, at in pairs}
    given = [[at[2], at[1], bool(ro)] for named, real, ro in e.get("given") or ()
             if (at := there.get(("--ro-bind" if ro else "--bind", real, named))) is not None]
    way_out = bool(e.get("way_out")) and launch.spec.forward is not None
    return {"images": dict(e["images"]), "assembled": _assembled(m, e),
            "store": f"{m.probe()['root']}/container-images/{e['store']}",
            "work": f"{run_dir}/engine", "socket": f"{run_dir}/esock/e.sock",
            "way_out": f"{run_dir}/proxy.sock" if way_out else "", "port": PROXY_PORT,
            "forwarder": m.tree(Path(FORWARDER)) if way_out else "",
            "risk": f"{run_dir}/risk.sock" if launch.risk is not None else "",
            "memory_mb": int(e.get("memory_mb") or 0) if _scoped(m) else 0,
            "binds": [[_machine_path(launch, plan, s), t, bool(ro)]
                      for s, t, ro in e.get("binds") or ()],
            "image_binds": {ref: [[m.tree(Path(s)), t, bool(ro)] for s, t, ro in rows]
                            for ref, rows in (e.get("image_binds") or {}).items()},
            **({"covers": covers} if e.get("covers") else {"given_covers": covers}),
            "given": given, "pull": f"{run_dir}/pull.sock",
            # Its containers trust the run's authority too, when its jail holds placeholders
            # for account keys (their way out is the same KeyGate's).
            **_engine_keys(launch, plan, way_out)}


# Returns: {"binds", "env"} additions of a container engine's request that give its containers the
#   run's authority (its folder's copy there read-only at intercept.KEYS_CA_INSIDE, the variables
#   that point TLS clients at it), when the run's jail holds placeholders behind a KeyGate and its
#   containers have its way out; {} otherwise.
def _engine_keys(launch: Launch, plan: _Plan, way_out: bool) -> dict:
    keys = launch.keys
    where = getattr(keys, "ca_dir", None)
    if not way_out or getattr(keys, "gate", None) is None or where is None:
        return {}
    from harness.entries import intercept

    e = launch.engine
    binds = [[_machine_path(launch, plan, s), t, bool(ro)] for s, t, ro in e.get("binds") or ()]
    binds.append([_machine_path(launch, plan, str(where)), intercept.KEYS_CA_INSIDE, True])
    return {"binds": binds, "env": intercept.ca_env(Path(intercept.KEYS_CA_INSIDE))}

# Returns: The service stack part of a run's request (harness.runtime.service_stack's, started
#   there by the agent with the same steps as broker._stack_for here): its pinned images,
#   pulled there as a container engine's are (into the pack's own image store there); each
#   step's adapter folders shipped like any tree (read-only), its volumes and state folder new
#   in the run's folder there, an end job's outputs folder the machine's copy of the run's (which
#   comes home with the rest); its MCP gate there (its socket where the jail binds it, every code
#   call checked by the run's risk service through its tunnel home); its egress the gate here,
#   through a tunnel home of its own.
# Errors: RemoteRefused for a place its jail there does not have.
def _stack_request(m: Machine, launch: Launch, plan: _Plan, run_dir: str) -> dict:
    st = launch.stack

    def binds(rows) -> list:
        out = []
        for b in rows:
            if b["kind"] == "adapter":
                out.append({"kind": "path", "src": m.tree(Path(b["src"])),
                            "inside": b["inside"], "ro": True})
            elif b["kind"] == "outputs":
                out.append({"kind": "path", "src": _machine_path(launch, plan, b["src"]),
                            "inside": b["inside"], "ro": False})
            else:
                out.append(dict(b))
        return out

    if st.get("egress"):
        plan.forwards.append((f"{run_dir}/egress.sock", st["egress"]))
    return {"name": st["name"], "images": dict(st["images"]), "assembled": _assembled(m, st),
            "store": f"{m.probe()['root']}/container-images/{st['store']}",
            "work": f"{run_dir}/stack", "sockets": f"{run_dir}/ssock",
            "memory_mb": int(st.get("memory_mb") or 0) if _scoped(m) else 0,
            "steps": [{**s, "binds": binds(s["binds"])} for s in st["steps"]],
            "end": [{**s, "binds": binds(s["binds"])} for s in st["end"]],
            "mcp": st.get("mcp"), "gate": f"{run_dir}/gsock/g.sock" if st.get("gate") else "",
            "egress": f"{run_dir}/egress.sock" if st.get("egress") else "",
            "risk": f"{run_dir}/risk.sock" if launch.risk is not None else "",
            "pull": f"{run_dir}/pull.sock"}


# Returns: {ref: {"lock": the lock's copy there, "debs": the folder there holding its Debian
#   packages by sha256}} of each image of ``part`` (an engine's or a stack's request here) that
#   is assembled from a lock (its "assembled": {ref: lock here}): the lock shipped as a pinned
#   tree, and its packages fetched here (harness.runtime.deb_image.fetch_deb, each checked by
#   its size and sha256, kept in Haskap's cache) and shipped as one, so the machine assembles the
#   same image from the same bytes without reaching Debian itself.
def _assembled(m: Machine, part: dict) -> dict:
    from harness.runtime import deb_image

    out = {}
    for ref, lock_here in sorted((part.get("assembled") or {}).items()):
        lock = deb_image.load_lock(Path(lock_here))
        cache = _deb_cache()
        with file_lock.temporary_folder(prefix="hx-debs-", dir=spool_dir()) as d:
            for deb in lock.get("debs") or []:
                deb_image.fetch_deb(deb, cache)
                shutil.copy2(cache / f"{deb['sha256']}.deb", Path(d) / f"{deb['sha256']}.deb")
            debs = m.tree(Path(d))
        out[ref] = {"lock": m.tree(Path(lock_here)), "debs": debs}
    return out


# Returns: Haskap's cache folder of Debian packages by sha256 (deb_image's ``cache``).
def _deb_cache() -> Path:
    from harness.paths import cache_dir

    d = cache_dir() / "deb-packages"
    d.mkdir(parents=True, exist_ok=True)
    return d


# Returns: {base ref: base digest} of each image of ``launch`` assembled from a lock there.
def _assembled_bases(launch: Launch) -> dict[str, str]:
    from harness.runtime import deb_image

    out = {}
    for part in (launch.engine or {}, launch.stack or {}):
        for lock_here in (part.get("assembled") or {}).values():
            base = deb_image.load_lock(Path(lock_here))["base"]
            out[str(base["ref"])] = str(base["digest"])
    return out


# The one way a machine's agent pulls a run's pinned images (a container engine's or a service
# stack's) when the machine has no network of its own (an Incus instance's): a Unix socket here,
# reached there through a tunnel home, that fetches for it only what a pull of those pins asks,
# from their registries, anonymously: a manifest or blob of a pinned repository by digest
# (``/v2/<repo>/manifests/sha256:...`` or ``/blobs/sha256:...``, never by tag) and an anonymous
# token from the realm one of those registries named in its challenge. Anything else is refused.
# Only Accept and Authorization (that anonymous token) are passed on; redirects (a blob's
# storage) are followed here (harness.runtime.container._urlopen: https only, Authorization not
# sent on). Every byte is checked there against its digest (harness.runtime.container.pull), so
# a pull through this gate is the same pinned image as one here.
# One request per connection: a JSON line {"url", "headers"}; the answer a JSON line {"status",
# "headers"}, then the body until the connection ends.
class PullGate:

    def __init__(self, images: dict[str, str]) -> None:
        from harness.runtime import container

        self.allowed = {container.Pin(ref=r, digest=d).where() for r, d in images.items()}
        self.realms: set[str] = set()
        # What it fetched and refused: (url, status), for the run's record and tests.
        self.seen: list[tuple[str, int]] = []
        if sys.platform == "win32":
            # A short folder of this user's own (a Unix socket's path has 107 bytes at most);
            # Python names no AF_UNIX there, Winsock has it (harness.runtime.winsock_unix).
            from harness.platform.windows import windows_sandbox
            from harness.runtime import socket_path, winsock_unix

            self._dir = Path(tempfile.mkdtemp(prefix="hxp-", dir=socket_path.SHORT_DIR))
            windows_sandbox.make_owner_only(str(self._dir))
            self.path = self._dir / "p.sock"
            self._srv = winsock_unix.unix_listen(str(self.path), 16)
        else:
            self._dir = Path(tempfile.mkdtemp(prefix="hxp-"))
            os.chmod(self._dir, 0o700)
            self.path = self._dir / "p.sock"
            self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._srv.bind(str(self.path))
            os.chmod(self.path, 0o600)
            sock_compat.no_files(self._srv)
            self._srv.listen(16)
        threading.Thread(target=self._accept, daemon=True, name="pull-gate").start()

    def close(self) -> None:
        from harness.runtime import served

        served.close(self._srv)
        with contextlib.suppress(OSError):
            self.path.unlink()
        with contextlib.suppress(OSError):
            os.rmdir(self._dir)

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    # Returns: (registry host, repository) of a pinned repository ``url`` asks by digest, or
    #   None.
    def _pinned(self, url: str) -> tuple[str, str] | None:
        import re
        from urllib.parse import urlsplit

        u = urlsplit(url)
        m = re.fullmatch(r"/v2/(.+)/(manifests|blobs)/sha256:[0-9a-f]{64}", u.path)
        if u.scheme != "https" or u.query or u.fragment or m is None:
            return None
        where = (u.hostname or "", m.group(1))
        return where if where in self.allowed else None

    def _one(self, conn: socket.socket) -> None:
        from harness.runtime import container

        with conn:
            try:
                conn.settimeout(120)
                f = conn.makefile("rb")
                req = json.loads(f.readline(64 * 1024) or b"{}")
                url = str(req.get("url") or "")
                asked = req.get("headers") if isinstance(req.get("headers"), dict) else {}
                headers = {k: str(v) for k, v in asked.items() if k in ("Accept",
                                                                         "Authorization")}
                pinned = self._pinned(url)
                if pinned is None and not (url.startswith("https://")
                                           and url.split("?", 1)[0] in self.realms):
                    self.seen.append((url, 403))
                    conn.sendall(json.dumps({"status": 403, "headers": {}}).encode() + b"\n")
                    return
                status, h, body = container._urlopen(url, headers)
                self.seen.append((url, status))
                if status == 401 and pinned is not None:
                    realm = container._challenge(h.get("www-authenticate", "")).get("realm", "")
                    if realm.startswith("https://"):
                        self.realms.add(realm)
                keep = {k: v for k, v in h.items()
                        if k in ("www-authenticate", "content-type", "content-length")}
                conn.sendall(json.dumps({"status": status, "headers": keep}).encode() + b"\n")
                with contextlib.closing(body):
                    for chunk in iter(lambda: body.read(1 << 20), b""):
                        conn.sendall(chunk)
            except (OSError, ValueError, container.ImageError):
                return


# Returns: The display part of a run's request for X server ``server`` (harness.runtime
#   .display.Server): its jail command as built here by the same code as on this computer
#   (the same arguments as harness.runtime.display.Display.argv: no network, its socket folder
#   writable at /tmp/.X11-unix, a pinned server's folder read-only), its sources mapped to the
#   machine's copies and this computer's system places taken out ("argv", "view_at"), its
#   socket folder there ("dir") and the socket the agent waits for.
def _display_request(m: Machine, server, run_dir: str, jail) -> dict:
    from harness.runtime import display as display_mod

    there = f"{run_dir}/x11"
    binds = tuple(Path(b) for b in getattr(server, "binds", ()))
    # A pinned server's folder is shipped and bound at the same path as here, so its binary
    # has the same path in its jail.
    shipped = {b: m.tree(b) for b in binds}
    binary = Path(getattr(server, "binary", display_mod.SYSTEM_XVFB))
    mounts = (("--unshare-net",), ("--bind", there, "/tmp/.X11-unix"),
              *(("--ro-bind", copy, str(b)) for b, copy in shipped.items()))
    inner = [str(binary), f":{display_mod.NUMBER}", "-screen", "0", display_mod.SCREEN,
             "-nolisten", "tcp", "-nolisten", "local", "-noreset"]
    from harness.entries.broker import Refused

    try:
        cmd = jail.argv(jail.JailSpec(chdir=Path("/"), mounts=mounts, here=False), inner, missing=Refused(
            "bubblewrap (bwrap) is not installed here, so the display for the machine "
            "cannot be built"))
    except Exception as exc:  # noqa: BLE001 - confine_check refusals included
        raise RemoteRefused(str(exc)) from None
    sent, view_at = _without_view(cmd)
    return {"argv": sent, "view_at": view_at, "dir": there,
            "socket": f"{there}/X{display_mod.NUMBER}"}


# Returns: The next JSON event the agent printed ({} at the end of its output).
def _event(session: subprocess.Popen) -> dict:
    for line in iter(session.stdout.readline, b""):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if isinstance(got, dict) and "event" in got:
            return got
    return {}


# Ends ``session`` (its input closed; killed if it does not end in STOP_WAIT seconds).
def _finish(session: subprocess.Popen) -> None:
    with contextlib.suppress(OSError, ValueError):
        session.stdin.close()
    try:
        session.wait(timeout=STOP_WAIT)
    except subprocess.TimeoutExpired:
        session.kill()
        session.wait(timeout=5)


# Returns: What the session said on its standard error (why a connection failed).
def _lost(session: subprocess.Popen) -> str:
    try:
        err = (session.stderr.read() or b"").decode("utf-8", "replace").strip()
    except (OSError, ValueError):
        err = ""
    if session.returncode == 255 and err:
        from harness.machines import tunnel

        return tunnel.reason(err)
    return err.splitlines()[-1][:300] if err else f"exit {session.returncode}"
