# harness/entries/remote.py
# Purpose: Runs a whole catalog entry on a saved machine (an SSH host pinned on the Hosts
#   page: harness.runtime.exec_hosts), with the same controls as on this computer:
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
#   * the way out: an SSH reverse tunnel (ssh -R) from a Unix socket in the run's folder
#     on the machine to the run's way out here (the proxy relay or allow-list gate) and to
#     the risk-check service, so every model request is admitted and charged here and the
#     command check is the same service. The machine is sent a grant token and nothing
#     else: no provider key, no plan token, no sign-in (a plan reached through its own
#     sign-in is refused remotely);
#   * the kernel-level exec check (harness.runtime.execve_guard) runs on the machine,
#     asking the same risk service through the tunnel; its record is brought back;
#   * a virtual display (sandbox.needs "display") is an Xvfb of its own there, in a jail
#     of its own with no network, built here by the same code as on this computer
#     (harness.runtime.display: the pinned Xvfb shipped like any tree, else the machine's
#     own), reachable only through its socket bound into the entry's jail;
#   * a memory and process limit (compute.memory_mb, max_tasks) is a systemd user scope
#     there, as here (harness.runtime.memory_limit): a machine that cannot set one is
#     refused, never run without it;
#   * afterwards: what the entry wrote (its writable places) is brought back, checked as
#     an archive (tarfile's "data" filter: no absolute or escaping links, no devices),
#     mirrored into the same places here, and its outputs are checked here as always
#     (harness.entries.run); pause, resume and stop go to the machine over the same SSH
#     session, and a lost connection stops the jail there.
# Used by: harness.entries.broker (a launch that names a saved machine),
#   harness.entries.support (whether a saved machine can take entries), tests/entries.
#
# The transport is an interface (run one command; open one session with reverse tunnels):
# SSHTransport is the real one (pinned host key, the host's own key file, no agent, no
# config file: harness.runtime.exec_hosts); LocalTransport runs the same commands on this
# computer with the tunnels made by relays, for tests and for checking the pipeline
# without an SSH server.

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import socket
import stat
import subprocess
import tarfile
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from harness.entries.remote_agent import SKIP, tree_digest
from harness.runtime import no_core

AGENT = Path(__file__).resolve().with_name("remote_agent.py")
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
        # A transparent way out's network (harness.runtime.netjail), made there before the jail.
        ("harness/runtime/netjail.py", "harness/runtime/netjail.py"))
_KIT_PACKAGES = ("harness", "harness/runtime", "adapters", "adapters/_shared",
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


# Time limits for one SSH command (shipping a large tree included).
COMMAND_TIMEOUT = 120.0
SHIP_TIMEOUT = 3600.0
STOP_WAIT = 30.0


class RemoteRefused(ValueError):
    pass


# Returns: The shell command running the agent with ``args`` on the machine.
def agent_command(*args: str) -> str:
    return shlex.join([REMOTE_PYTHON, "-I", "-c", AGENT.read_text(encoding="utf-8"),
                       *[str(a) for a in args]])


# ---------------------------------------------------------------------------------------
# Transports


# The real transport: ssh with the saved machine's pinned host key and its key file
# (harness.runtime.exec_hosts._ssh_argv), killed if this process ends.
class SSHTransport:

    def __init__(self, host: dict) -> None:
        self.host = host

    # Returns: The ssh command running ``command``, ``extra`` options first (ssh keeps the
    #   first value it is given for an option).
    def argv(self, command: str, extra: tuple[str, ...] = ()) -> list[str]:
        from harness.runtime import exec_hosts

        base = exec_hosts._ssh_argv(self.host, command)
        return exec_hosts._dies_with_parent([base[0], *extra, *base[1:]])

    # Returns: The ssh client's environment: the remote hosts' base environment through
    #   subprocess_env (no credentials).
    def _subprocess_env(self) -> dict[str, str]:
        from harness.runtime import exec_hosts
        from harness.runtime.run_env import subprocess_env

        return subprocess_env(base=exec_hosts._base_env())

    # Runs ``command``; ``stdin`` is bytes or an open file; ``stdout`` an open file its
    #   output goes to (else it is captured).
    # Returns: The CompletedProcess (stdout and stderr as bytes).
    def run(self, command: str, *, stdin=None, stdout=None, timeout: float = COMMAND_TIMEOUT
            ) -> subprocess.CompletedProcess:
        kw = {"input": stdin} if isinstance(stdin, bytes) or stdin is None else {"stdin": stdin}
        return subprocess.run(self.argv(command), **_outs(stdout), timeout=timeout,
                              env=self._subprocess_env(), check=False, **kw)

    # Starts ``command`` in a connection of its own with each (path on the machine, path
    # here) in ``forwards`` as a reverse tunnel from a Unix socket there to one here.
    # Returns: The Popen (stdin and stdout pipes).
    def session(self, command: str, forwards: list[tuple[str, str]]) -> subprocess.Popen:
        extra = ("-o", "ControlMaster=no", "-o", "ControlPath=none",
                 "-o", "ExitOnForwardFailure=yes", "-o", "StreamLocalBindMask=0177",
                 "-o", "StreamLocalBindUnlink=yes",
                 *(a for there, here in forwards for a in ("-R", f"{there}:{here}")))
        return subprocess.Popen(self.argv(command, extra), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self._subprocess_env(), preexec_fn=no_core.off)  # noqa: PLW1509 - see no_core


# A stand-in that runs the machine's commands on this computer (sh -c) and makes each
# reverse tunnel with a relay from a Unix socket at the machine's path to the one here.
class LocalTransport:

    def __init__(self) -> None:
        self._relays: list[_Relay] = []

    def run(self, command: str, *, stdin=None, stdout=None, timeout: float = COMMAND_TIMEOUT
            ) -> subprocess.CompletedProcess:
        kw = {"input": stdin} if isinstance(stdin, bytes) or stdin is None else {"stdin": stdin}
        from harness.runtime.run_env import subprocess_env

        return subprocess.run(["/bin/sh", "-c", command], **_outs(stdout),
                              timeout=timeout, check=False, env=subprocess_env(), **kw)

    def session(self, command: str, forwards: list[tuple[str, str]]) -> subprocess.Popen:
        for there, here in forwards:
            self._relays.append(_Relay(there, here).start())
        from harness.runtime.run_env import subprocess_env

        proc = subprocess.Popen(["/bin/sh", "-c", command], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=subprocess_env(), preexec_fn=no_core.off)  # noqa: PLW1509 - see no_core
        threading.Thread(target=self._close_after, args=(proc,), daemon=True).start()
        return proc

    def _close_after(self, proc: subprocess.Popen) -> None:
        proc.wait()
        for r in self._relays:
            r.close()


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
        srv.listen(16)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def _accept(self) -> None:
        from harness.runtime.proxy_socket import _pipe

        while True:
            try:
                conn, _ = self._srv.accept()
                up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                up.connect(self.here)
            except OSError:
                return
            threading.Thread(target=_pipe, args=(conn, up), daemon=True).start()
            threading.Thread(target=_pipe, args=(up, conn), daemon=True).start()

    def close(self) -> None:
        if self._srv is not None:
            with contextlib.suppress(OSError):
                self._srv.close()
        with contextlib.suppress(OSError):
            os.unlink(self.there)


# Returns: The output arguments of subprocess.run: ``stdout`` (an open file) or captured.
def _outs(stdout) -> dict:
    if stdout is None:
        return {"capture_output": True}
    return {"stdout": stdout, "stderr": subprocess.PIPE}


# Returns: The transport to saved machine ``machine`` (its id or label on the Hosts page):
#   its pinned host key and its key file checked now (harness.compute.remote.prepare_host).
# Errors: RemoteRefused naming why it cannot be used.
def transport_for(machine: str, *, forbidden_roots=()) -> SSHTransport:
    from harness.compute import remote as compute_remote

    try:
        return SSHTransport(compute_remote.prepare_host(machine,
                                                        forbidden_roots=forbidden_roots))
    except compute_remote.RemoteExecutionError as exc:
        raise RemoteRefused(str(exc)) from None


# ---------------------------------------------------------------------------------------
# Whether a saved machine can take entries (the support matrix's "remote" cells)


# Returns: "" when at least one saved machine has a pinned key and passed its last
#   connection test with bubblewrap and python3, else why none can take an entry.
def machine_problem() -> str:
    try:
        from harness.runtime import exec_hosts

        hosts = exec_hosts.load()
    except Exception:  # noqa: BLE001 - unreadable settings: no machine can be used
        return "needs a saved machine, and the saved machines cannot be read"
    if not hosts:
        return "needs a saved machine (Hosts page), and none is saved"
    for h in hosts:
        last = h.get("last") or {}
        caps = set(last.get("capabilities") or ())
        if h.get("pinned") and last.get("state") == "ready" and {"bubblewrap",
                                                                 "python3"} <= caps:
            return ""
    return ("needs a saved machine that passed its connection test with bubblewrap and "
            "python3 (Hosts page: Test connection), and none has")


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
    proxy: Path | None = None          # the way out here (relay or gate), or None
    risk: Path | None = None           # the risk service here, or None
    gpu: str = "none"
    guard: dict | None = None          # {"enforce", "agent", "record" (here)} or None
    forbidden: list[Path] = field(default_factory=list)
    # Whether it needs a virtual display, and the pinned X server here (harness.runtime
    # .display.pinned(), shipped when the machine has no Xvfb of its own; None for none).
    display: bool = False
    display_pinned: object | None = None
    # Its memory limit (MB, 0 for none) and process limit (0 for none), set there as here.
    memory_mb: int = 0
    tasks_max: int = 0
    # Sockets of services that stay on this computer (its browser's relay:
    # harness.runtime.browser_relay), each bound into the jail there through a tunnel home.
    tunnels: tuple[Path, ...] = ()


# One saved machine, through ``transport``; ``root`` is its folder for Haskap (default
# ~/.cache/haskap-remote there).
class Machine:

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
            raise RemoteRefused(f"the saved machine did not answer in {timeout:g} s") from None
        except OSError as exc:
            raise RemoteRefused(f"the saved machine could not be reached: {exc}") from None
        if p.returncode not in ok:
            raise RemoteRefused(self._why(p, args[0]))
        return p

    # Returns: Why command ``what`` failed there, in the person's words.
    @staticmethod
    def _why(p: subprocess.CompletedProcess, what: str) -> str:
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        if p.returncode == 255:
            from harness.runtime import exec_hosts

            return "the saved machine could not be reached: " + exec_hosts.classify(err, 255)[1]
        if p.returncode == 127 and "python3" in err:
            return "the saved machine has no python3"
        last = err.splitlines()[-1] if err else f"exit {p.returncode}"
        return f"the saved machine refused {what}: {last[:300]}"

    # Returns: What the machine has for an entry's jail (remote_agent.probe), read once.
    def probe(self) -> dict:
        if self.facts is None:
            p = self._agent("probe", self.root)
            try:
                self.facts = json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])
            except (ValueError, IndexError):
                raise RemoteRefused("the saved machine's probe answered nothing readable") \
                    from None
            self.root = self.facts["root"]
        return self.facts

    # Returns: Why the machine cannot run this launch ("" when it can): no working bwrap,
    #   another platform than the installation's, no /usr/bin/python3 for the forwarder,
    #   no tar filter, no exec check when the entry needs it.
    def problem(self, launch: Launch) -> str:
        from harness.entries import install

        f = self.probe()
        if not f.get("bwrap"):
            return ("the saved machine has no bubblewrap (bwrap), so the entry cannot be kept "
                    "in a sandbox there (Ubuntu: sudo apt install bubblewrap)")
        if not f.get("bwrap_works"):
            return f"the saved machine's {f.get('bwrap_problem') or 'bubblewrap does not work'}"
        if f.get("platform") != install.platform_key():
            return (f"the saved machine is {f.get('platform')}, and the entry is installed here "
                    f"for {install.platform_key()}")
        if not f.get("system_python"):
            return "the saved machine has no /usr/bin/python3 (the sandbox's way out runs on it)"
        if not f.get("tar_filter"):
            return "the saved machine's python3 is too old to unpack archives safely"
        if launch.guard and launch.guard.get("enforce") and not self.guard_ok():
            return (f"{launch.entry_name} checks every command at exec, which needs Linux "
                    "seccomp user notification and Python 3.12 on the saved machine")
        if launch.memory_mb and not f.get("scope"):
            return (f"{launch.entry_name} runs with a memory and process limit, and the saved "
                    "machine's systemd user manager cannot set one there"
                    + (f" ({f.get('scope_problem')})" if f.get("scope_problem") else ""))
        if launch.display and launch.display_pinned is None and not f.get("xvfb"):
            return (f"{launch.entry_name} needs a virtual display, and the saved machine has no "
                    "Xvfb (Ubuntu: sudo apt install xvfb)")
        return ""

    # Returns: Whether the exec check can run there.
    def guard_ok(self) -> bool:
        f = self.probe()
        return bool(f.get("notify")) and tuple(f.get("python") or ()) >= GUARD_PYTHON

    # Returns: The path there of the copy of tree ``real`` (a folder or a file here), shipped
    #   when the machine has no copy with its digest (checked there either way).
    def tree(self, real: Path) -> str:
        digest = tree_digest(real)
        dest = f"{self.probe()['root']}/trees/{digest}"
        if self._agent("have", digest, dest, ok=(0, 3, 4)).returncode != 0:
            self._ship(real, digest, dest)
        return dest

    # Sends ``real`` as an archive; the agent there checks its sha256 and tree digest.
    def _ship(self, real: Path, digest: str, dest: str) -> None:
        import hashlib

        with tempfile.TemporaryFile(dir=spool_dir()) as fh:
            with tarfile.open(fileobj=fh, mode="w") as tar:
                tar.add(str(real), arcname="t", filter=_shippable)
            fh.seek(0)
            h = hashlib.sha256()
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
            fh.seek(0)
            self._agent("unpack", h.hexdigest(), digest, dest, stdin=fh, timeout=SHIP_TIMEOUT)

    # Runs ``command`` there with a POSIX shell (mkdir and the like).
    def sh(self, command: str) -> None:
        p = self.t.run(command, timeout=COMMAND_TIMEOUT)
        if p.returncode != 0:
            raise RemoteRefused(self._why(p, command.split()[0]))

    # Brings back each path there (as "0", "1", ...) into ``into`` here.
    # Errors: RemoteRefused for an archive that is unsafe (tarfile's "data" filter) or that
    #   could not be fetched.
    def fetch(self, paths: list[str], into: Path) -> None:
        with tempfile.TemporaryFile(dir=spool_dir()) as fh:
            try:
                p = self.t.run(agent_command("pack", *paths), stdout=fh, timeout=SHIP_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise RemoteRefused("what the entry wrote on the saved machine could not be "
                                    f"brought back: {exc}") from None
            if p.returncode != 0:
                raise RemoteRefused("what the entry wrote on the saved machine could not be "
                                    f"brought back (exit {p.returncode})")
            fh.seek(0)
            try:
                with tarfile.open(fileobj=fh, mode="r:") as tar:
                    tar.extractall(into, filter="data")
            except (tarfile.TarError, OSError) as exc:
                raise RemoteRefused("what the entry wrote on the saved machine was refused "
                                    f"when brought back: {exc}") from None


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
        (kit / pkg / "__init__.py").write_text("")
    for src, dest in _KIT:
        shutil.copyfile(harness_root() / src, kit / dest)
    return kit


# ---------------------------------------------------------------------------------------
# Mirroring what the entry wrote back into the run's places here


# Makes ``dst`` (here) what ``src`` (an unpacked copy) is: files written, links made,
# what is no longer there removed (byte-code caches and what was never shipped kept).
# Links in ``dst`` are never followed.
def mirror(src: Path, dst: Path) -> None:
    s = os.lstat(src)
    if stat.S_ISDIR(s.st_mode):
        if os.path.lexists(dst) and not (os.path.isdir(dst) and not os.path.islink(dst)):
            _remove(dst)
        if not os.path.lexists(dst):
            os.mkdir(dst, 0o700)
        names = set(os.listdir(src))
        for name in os.listdir(dst):
            if name in names or os.fsencode(name) in SKIP:
                continue
            mode = os.lstat(dst / name).st_mode
            if stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode):
                _remove(dst / name)
        for name in sorted(names):
            mirror(src / name, dst / name)
        os.chmod(dst, stat.S_IMODE(s.st_mode) | 0o700)
        return
    if stat.S_ISLNK(s.st_mode):
        target = os.readlink(src)
        if os.path.islink(dst) and os.readlink(dst) == target:
            return
        if os.path.lexists(dst):
            _remove(dst)
        os.symlink(target, dst)
        return
    if os.path.lexists(dst) and stat.S_ISREG(os.lstat(dst).st_mode) and _same(src, dst):
        return
    if os.path.lexists(dst):
        _remove(dst)
    shutil.copy2(src, dst, follow_symlinks=False)


def _same(a: Path, b: Path) -> bool:
    import filecmp

    return filecmp.cmp(a, b, shallow=False)


def _remove(p: Path) -> None:
    if os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p)
    else:
        os.unlink(p)


# ---------------------------------------------------------------------------------------
# A run there


# What the jail there binds in place of a source here.
@dataclass
class _Plan:
    mounts: list[tuple[str, ...]]
    back: list[tuple[str, Path]]       # (copy there, place here) brought back after the run
    forwards: list[tuple[str, str]]    # (socket there, socket here)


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
        if launch.risk is not None and src == launch.risk:
            there = f"{run_dir}/risk.sock"
            plan.forwards.append((there, str(src)))
        elif src in launch.tunnels:
            there = f"{run_dir}/tunnel-{i}.sock"
            plan.forwards.append((there, str(src)))
        elif any(src == w or w in src.parents for w in launch.writable):
            there = f"{run_dir}/places/{i}"
            m.sh(f"mkdir -p -m 700 -- {shlex.quote(run_dir + '/places')}")
            digest = tree_digest(src)
            m._ship(src, digest, there)
            if op == "--bind":
                plan.back.append((there, src))
        else:
            there = m.tree(src)
        plan.mounts.append((op, there, *group[2:]))
    return plan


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
         f"mkdir -p -m 700 -- {shlex.quote(root + '/runs')} {shlex.quote(run_dir)}")
    try:
        exited = _run(m, launch, run_dir, send, ops, on_start, jail, FORWARDER)
    finally:
        with contextlib.suppress(RemoteRefused, OSError, subprocess.TimeoutExpired):
            m._agent("clean", run_dir)
    # Sent once the run's folder there is gone and what it wrote is back here.
    send(exited)


# Returns: The "exited" event to send (after the run's folder there is removed).
def _run(m: Machine, launch: Launch, run_dir: str, send, ops, on_start, jail,
         forwarder: Path) -> dict:
    plan = _map_mounts(m, launch, run_dir)
    forward = None
    if launch.spec.forward is not None:
        there = f"{run_dir}/proxy.sock"
        plan.forwards.append((there, str(launch.spec.forward.socket)))
        from dataclasses import replace

        # Its in-jail relay: the transparent way out's own (netjail_forward), else the
        # forwarder every jail has.
        relay = (launch.spec.forward.forwarder if launch.spec.forward.transparent
                 else Path(forwarder))
        forward = replace(launch.spec.forward, socket=Path(there),
                          forwarder=Path(m.tree(Path(relay))))
    display = None
    if launch.display:
        # Its own X server there (the machine's own Xvfb, else the pinned one shipped): the
        # socket folder bound into its jail at /tmp/.X11-unix.
        from harness.runtime import display as display_mod

        server = (display_mod.Server(binary=display_mod.SYSTEM_XVFB) if m.probe().get("xvfb")
                  else launch.display_pinned)
        display = _display_request(m, server, run_dir, jail)
        plan.mounts.append(("--bind", display["dir"], "/tmp/.X11-unix"))
    spec = jail.JailSpec(chdir=launch.spec.chdir, mounts=tuple(plan.mounts), forward=forward,
                         root_ro=launch.spec.root_ro)
    from harness.entries.broker import Refused

    try:
        cmd = jail.argv(spec, launch.argv, missing=Refused(
            "bubblewrap (bwrap) is not installed here, so the sandbox for the saved machine "
            "cannot be built"))
    except Exception as exc:  # noqa: BLE001 - confine_check refusals included
        raise RemoteRefused(str(exc)) from None
    netjail = None
    if forward is not None and forward.transparent:
        # The jail's network is made there by netjail (shipped in the kit), started by the
        # agent before bubblewrap: what is sent is the jail command alone.
        netjail = {"tcp": int(cmd[3]), "dns": int(cmd[4])}
        cmd = cmd[6:]
    sent, view_at = _without_view(cmd)
    with tempfile.TemporaryDirectory(prefix="hx-kit-") as d:
        kit = m.tree(build_kit(Path(d)))
    guard = None
    if launch.guard and m.guard_ok():
        trust = [launch.argv] + ([forward.wrap(launch.argv)] if forward else [])
        guard = {"enforce": bool(launch.guard.get("enforce")), "agent": launch.guard["agent"],
                 "record": f"{run_dir}/execve-audit.jsonl" if launch.guard.get("record")
                 else "", "risk": f"{run_dir}/risk.sock" if launch.risk else "",
                 "trust": trust}
    request = {"kit": kit, "argv": sent, "view_at": view_at, "env": launch.env,
               "gpu": launch.gpu, "sockets": [there for there, _ in plan.forwards],
               "netjail": netjail,
               "guard": guard, "display": display,
               "limit": ({"memory_mb": int(launch.memory_mb),
                          "tasks_max": int(launch.tasks_max or 0)}
                         if launch.memory_mb else None)}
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
        reason = first.get("reason") or _lost(session)
        raise RemoteRefused(f"{launch.entry_name} did not start on the saved machine: {reason}")
    send({"event": "started", "pid": first.get("pid"), "machine": True,
          **({"memory": first["memory"]} if first.get("memory") else {})})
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
                  "output": "the connection to the saved machine was lost: " + _lost(session)}
    problem = _bring_back(m, plan, launch, run_dir, guard)
    if problem:
        exited = {**exited, "returncode": -1,
                  "output": (str(exited.get("output") or "") + "\n" + problem).strip()}
    return {**exited, "stopped": bool(exited.get("stopped")) or stopped.is_set()}


# Brings back the run's writable places and the exec record.
# Returns: "" or what could not be brought back.
def _bring_back(m: Machine, plan: _Plan, launch: Launch, run_dir: str, guard) -> str:
    paths = [there for there, _ in plan.back]
    record = guard.get("record") if guard else ""
    if record:
        paths.append(record)
    if not paths:
        return ""
    with tempfile.TemporaryDirectory(prefix="hx-back-", dir=spool_dir()) as d:
        try:
            m.fetch(paths, Path(d))
        except RemoteRefused as exc:
            return str(exc)
        try:
            for i, (_there, here) in enumerate(plan.back):
                got = Path(d) / str(i)
                if os.path.lexists(got):
                    mirror(got, here)
            if record and launch.guard and launch.guard.get("record"):
                got = Path(d) / str(len(plan.back))
                if got.is_file():
                    with open(launch.guard["record"], "ab") as out:
                        out.write(got.read_bytes())
        except OSError as exc:
            return f"what the entry wrote could not be put back here: {exc}"
    return ""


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
        cmd = jail.argv(jail.JailSpec(chdir=Path("/"), mounts=mounts), inner, missing=Refused(
            "bubblewrap (bwrap) is not installed here, so the display for the saved machine "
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
        from harness.runtime import exec_hosts

        if "forwarding" in err.lower():
            return ("the saved machine's SSH server refused the tunnel home (it must allow "
                    "AllowStreamLocalForwarding)")
        return exec_hosts.classify(err, 255)[1]
    return err.splitlines()[-1][:300] if err else f"exit {session.returncode}"
