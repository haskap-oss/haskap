# harness/machines/placement.py
# Purpose: Runs one step (a whole catalog entry's launch, as the broker checked it) on a machine:
#   in an Incus instance of its own there, made for the step and deleted after it, with the same
#   controls as on this PC:
#   * the instance starts from the machine's prepared image (haskap-base: python3, bubblewrap,
#     xvfb, git, an unprivileged "haskap" user) in the machine's "haskap" project, which Incus keeps
#     restricted (no network device, unprivileged containers, managed disks only, proxy and GPU
#     devices allowed), so the instance has no network at all;
#   * inside it, the step runs in the same bubblewrap jail built by the same code as here
#     (harness.entries.remote: its pinned trees shipped and checked by digest, the exec check,
#     the display), as the instance's unprivileged user;
#   * its way out: each socket the jail needs (Haskap's model proxy or allow-list gate, the
#     command check, a browser's relay) is an Incus proxy device inside the instance, whose other
#     end is this PC's own socket: directly on this PC's own Incus, else through an SSH reverse
#     tunnel to the machine. Every model request is admitted and charged here; the machine holds
#     only the run's grant;
#   * its memory and process limit is the instance's (limits.memory, limits.processes), its CPU
#     share limits.cpu; a GPU is passed in (an Incus gpu device) only when the step asks for one
#     and the machine has one;
#   * afterwards, what it wrote is packed in the instance, pulled with Incus's file pull, and
#     checked against the fingerprints the instance gave (the archive's sha256, then each file's)
#     before it is put back in the run's places here, where the run's outputs are checked as
#     always;
#   * a step that can resume keeps a snapshot of its instance when it pauses, and is resumed
#     from it.
#   * before anything is made there, the step's instance must fit what the machine and
#     Haskap's share of it have now (fit: harness.machines.fit), or it stops with why.
#   A machine reached by SSH alone (kind "ssh") has no Incus: there the step runs in the
#   machine's own bubblewrap sandbox as Haskap's user, by harness.machines.ssh_machine; this
#   PC's Linux VM (harness.machines.kvm_vm) is one, started for the step.
# Used by: harness.entries.broker (a launch placed on a machine), tests/machines.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from harness.entries import brought_home, remote
from harness.machines import incus, registry, tunnel
from harness.machines.fit import fit  # placement.fit(step needs, machine)
from harness.runtime import file_lock, no_core
from harness.runtime.language import kept
from harness.ui.words import saying

IMAGE = "haskap-base"
# The unprivileged user each step runs as in its instance (made in the prepared image).
USER_ID = 1000
HOME = "/home/haskap"
# Haskap's folder in the instance (the jail's trees, the run's folder).
ROOT = f"{HOME}/.cache/haskap-remote"
# Where the ends of reverse tunnels are on a remote machine (made by prepare_incus.sh, owned
# by the SSH user, 0700).
TUNNELS = "/var/lib/haskap/tunnels"
# Memory the instance has beyond the step's own limit (its init and the agent).
OVERHEAD_MB = 256
DEFAULT_MEMORY_MB = 4096
READY_WAIT = 20.0


# Where a step goes: an Incus remote in Haskap's client configuration, its project, and the
# machine's record (None for this PC's own Incus).
@dataclass
class Target:
    remote: str
    project: str | None
    machine: dict | None = None
    gpu: bool = False
    # Incus can put the NVIDIA driver's libraries in a container there (the setup installed
    # NVIDIA's container toolkit; never so on this PC).
    nvidia: bool = False
    # This PC's storage pool: its instances are made with no profile (so no network device of
    # the default profile's) and a root disk on it.
    pool: str = ""

    @property
    def local(self) -> bool:
        return self.machine is None

    # Whether it is a machine reached by SSH alone (harness.machines.ssh_machine: no Incus).
    @property
    def ssh_only(self) -> bool:
        return (self.machine or {}).get("kind") == "ssh"

    # Returns: The client's project option ([] for the remote's default).
    def p(self) -> list[str]:
        return ["--project", self.project] if self.project else []


# Returns: The target named ``name`` ("this-pc", "local", or an added machine's id or label).
# Errors: registry.MachineError when there is no such machine, or this PC has no Incus.
def target(name: str) -> Target:
    if name in (registry.LOCAL_ID, "local", "this PC"):
        if incus.local_socket() is None:
            raise registry.MachineError(
                "This PC has no Incus you can use yet. Run ./setup.sh again: it installs Incus and "
                "sets it up for you, asking for your password once.")
        return Target(remote=incus.LOCAL_REMOTE, project=None, machine=None,
                      gpu=_local_gpu())
    m = registry.get(name)
    gpu = bool(((m.get("facts") or {}).get("gpu") or {}).get("present"))
    if m.get("kind") == "ssh":
        # Reached by SSH alone: no Incus remote; a step runs in its bubblewrap sandbox there.
        return Target(remote="", project=None, machine=m, gpu=gpu)
    nvidia = gpu and (m.get("facts") or {}).get("nvidia_runtime") is True
    return Target(remote=m["remote"], project=m.get("project") or incus.PROJECT, machine=m,
                  gpu=gpu, nvidia=nvidia)


def _local_gpu() -> bool:
    return any(Path(p).exists() for p in ("/dev/nvidia0", "/dev/dri/renderD128"))


# One instance of a step: the client calls that make, drive and delete it.
class Instance:

    def __init__(self, t: Target, name: str = "") -> None:
        self.t = t
        self.name = name or "hx-" + uuid.uuid4().hex[:12]
        if not incus.valid_name(self.name):
            raise ValueError(f"{self.name!r} is not an instance name")

    @property
    def ref(self) -> str:
        return f"{self.t.remote}:{self.name}"

    # Returns: The client calls that make and start it: from the prepared image, no profile
    #   but the project's default (no network device), its limits, nesting for the jail's
    #   namespaces, a GPU when asked for and present (on a machine with NVIDIA's container
    #   toolkit: nvidia.runtime=true, and the device is the NVIDIA card).
    def create_calls(self, *, memory_mb: int, cpus: int = 0, tasks_max: int = 0,
                     gpu: bool = False, vm: bool = False) -> list[list[str]]:
        cfg = [f"limits.memory={int(memory_mb) + OVERHEAD_MB}MiB", "security.nesting=true",
               "security.privileged=false"]
        nvidia = gpu and self.t.nvidia and not vm
        if nvidia:
            cfg.append("nvidia.runtime=true")
        if cpus:
            cfg.append(f"limits.cpu={int(cpus)}")
        if tasks_max and not vm:
            cfg.append(f"limits.processes={int(tasks_max) + 64}")
        # On this PC: no profile at all (its default profile has a network device), only a
        # root disk; on a machine the restricted project's default profile has no network.
        bare = ["--no-profiles", "--storage", self.t.pool] if self.t.local and self.t.pool \
            else []
        calls = [["create", f"{self.t.remote}:{IMAGE}", self.ref, *self.t.p(), *bare,
                  *(a for c in cfg for a in ("-c", c)), *(["--vm"] if vm else [])]]
        if gpu:
            calls.append(["config", "device", "add", self.ref, "gpu0", "gpu", *self.t.p(),
                          *(["vendorid=10de"] if nvidia else [])])
        calls.append(["start", self.ref, *self.t.p()])
        return calls

    # Returns: The client argv part running ``command`` in it as its unprivileged user, with
    #   no terminal (stdin and stdout are the caller's pipes).
    def exec_args(self, command: str) -> list[str]:
        return ["exec", self.ref, *self.t.p(), "--force-noninteractive",
                "--user", str(USER_ID), "--group", str(USER_ID), "--cwd", HOME,
                "--env", f"HOME={HOME}", "--env", "LANG=C.UTF-8",
                "--env", "PATH=/usr/local/bin:/usr/bin:/bin", "--", "/bin/sh", "-c", command]

    # Returns: The client call adding a socket inside it at ``listen`` whose connections go to
    #   ``connect`` on the machine (its own end: this PC's socket, or a reverse tunnel's).
    def proxy_call(self, device: str, listen: str, connect: str) -> list[str]:
        return ["config", "device", "add", self.ref, device, "proxy", f"listen=unix:{listen}",
                f"connect=unix:{connect}", "bind=instance", f"uid={USER_ID}",
                f"gid={USER_ID}", "mode=0600", *self.t.p()]

    def pull_call(self, path: str, dest: Path) -> list[str]:
        return ["file", "pull", f"{self.ref}{path}", str(dest), *self.t.p()]

    def snapshot_call(self, snap: str) -> list[str]:
        return ["snapshot", "create", self.ref, snap, *self.t.p()]

    def delete_call(self) -> list[str]:
        return ["delete", self.ref, "--force", *self.t.p()]


# The client calls a placement makes go through ``call(args, input=None)`` (incus.run by
# default; a stand-in for tests).
def _call(args: list[str], input: str | None = None, timeout: float = incus.TIMEOUT
          ) -> subprocess.CompletedProcess:
    return incus.run(*args, input=input, timeout=timeout)


# The commands that prepare the image steps start from, as root in a fresh Debian instance with
# network (the same as adapters/_shared/machines/prepare_incus.sh does on a machine). git too:
# Gas City's rigs and worktrees, which the Debian image lacks; nftables and iproute2 for a jail's
# own network (harness.platform.linux.netjail: nft and ip), as the Mac's Linux VM has them.
PREPARE = ("i=0; until getent hosts deb.debian.org >/dev/null; do i=$((i+1)); "
           "[ $i -gt 120 ] && exit 5; sleep 1; done; apt-get update -q && "
           "DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "
           "python3 bubblewrap xvfb ca-certificates git nftables iproute2 && apt-get clean && "
           "useradd -m -u 1000 -s /bin/sh haskap")
BUILD_TIMEOUT = 1800.0
# The pin of what the prepared image holds (PREPARE's content), kept with the image as its
# property PIN_KEY and compared at each use: an image made before PREPARE changed (one without
# git) is made again here, and refused on a machine until its setup is run again. The machine
# script (prepare_incus.sh) stores the same pin (tests/machines/test_machines.py checks it).
PREPARE_PIN = hashlib.sha256(PREPARE.encode()).hexdigest()[:16]
PIN_KEY = "user.haskap.prepare"


# Returns: The pin the image ``ref`` was made with ("" when it has none: made before pins).
def image_pin(t: Target, call, ref: str) -> str:
    try:
        return (call(["image", "get-property", ref, PIN_KEY, *t.p()]).stdout or "").strip()
    except incus.IncusError:
        return ""


# Makes sure this PC's Incus has the image steps start from (haskap-base), building it once
# when it is missing, and again when it was made from an older PREPARE (its pin, PIN_KEY, not
# PREPARE_PIN; said in the log, and the old image deleted once the new one is there): a Debian
# instance from the pinned image alias (config/toolchains.yaml incus: image), with network only
# while it is prepared, then published under IMAGE with its pin and deleted. Through the pinned
# client and the user's own Incus access: never sudo. One build at a time (a lock in Haskap's
# cache). A machine's image is made by its setup script instead; one made before its PREPARE is
# refused with why (its setup run again makes it again).
# Also finds this PC's storage pool (Target.pool).
# Errors: incus.IncusError when a step of it fails (the builder is deleted then);
#   remote.RemoteRefused for a machine's image made by an older setup.
def ensure_local_image(t: Target, call=None) -> None:
    from harness.runtime import file_lock

    call = call or _call
    if not t.local:
        pin = image_pin(t, call, f"{t.remote}:{IMAGE}")
        if pin != PREPARE_PIN:
            name = (t.machine or {}).get("label") or t.remote
            raise remote.RemoteRefused(
                f"the machine {name}'s prepared image ({IMAGE}) was made by an older Haskap "
                f"setup and lacks what steps now need there (git, and nftables for a jail's "
                f"network, among them); set the machine "
                f"up again (its setup script makes the image again, nothing else changes)")
        return
    if not t.pool:
        rows = call(["storage", "list", "--format", "csv", *t.p()]).stdout or ""
        t.pool = next((r.split(",")[0] for r in rows.splitlines() if r.strip()), "default")
    from harness.paths import cache_dir

    lock = cache_dir() / "incus-image.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as fh:
        file_lock.flock(fh, file_lock.LOCK_EX)
        old = ""
        try:
            info = call(["image", "info", f"{t.remote}:{IMAGE}", *t.p()]).stdout or ""
            if image_pin(t, call, f"{t.remote}:{IMAGE}") == PREPARE_PIN:
                return
            old = next((ln.split(":", 1)[1].strip() for ln in info.splitlines()
                        if ln.startswith("Fingerprint:")), "")
            import logging

            logging.getLogger(__name__).warning(
                "This PC's prepared image (%s) was made before what it holds changed (git "
                "and nftables among it); it is made again now, once (a few minutes).", IMAGE)
        except incus.IncusError:
            pass
        source = str((toolchains_decl().get("image")) or "images:debian/13")
        b = Instance(t, "hx-base-" + uuid.uuid4().hex[:8])
        try:
            call(["launch", source, b.ref, *t.p()], timeout=BUILD_TIMEOUT)
            call(["exec", b.ref, *t.p(), "--force-noninteractive", "--", "/bin/sh", "-c",
                  PREPARE], timeout=BUILD_TIMEOUT)
            call(["stop", b.ref, *t.p()], timeout=BUILD_TIMEOUT)
            call(["publish", b.ref, "--alias", IMAGE, "--reuse", *t.p(),
                  f"{PIN_KEY}={PREPARE_PIN}"], timeout=BUILD_TIMEOUT)
        finally:
            with contextlib.suppress(incus.IncusError):
                call(b.delete_call())
        # The older image, its alias now the new one's: deleted (its instances are their own).
        if old:
            with contextlib.suppress(incus.IncusError):
                call(["image", "delete", f"{t.remote}:{old}", *t.p()])


def toolchains_decl() -> dict:
    from harness.runtime import toolchains

    return dict(toolchains.declared().get("incus") or {})


# harness.entries.remote's transport for an instance: one command is an ``incus exec`` there;
# a session's sockets are proxy devices, their machine ends this PC's sockets (this PC's
# Incus) or reverse tunnels to them (a remote machine's).
class IncusTransport:

    def __init__(self, inst: Instance, *, call=_call, popen=None) -> None:
        self.inst = inst
        self.call = call
        self.popen = popen or _popen
        self._reverse: subprocess.Popen | None = None
        self._devices = 0

    def _argv(self, command: str) -> list[str]:
        return incus.argv(*self.inst.exec_args(command))

    def run(self, command: str, *, stdin=None, stdout=None,
            timeout: float = remote.COMMAND_TIMEOUT) -> subprocess.CompletedProcess:
        kw = {"input": stdin} if isinstance(stdin, bytes) or stdin is None else {"stdin": stdin}
        outs = {"capture_output": True} if stdout is None else {"stdout": stdout,
                                                                "stderr": subprocess.PIPE}
        return subprocess.run(self._argv(command), **outs, timeout=timeout, env=incus.subprocess_env(),
                              check=False, **kw)

    # Returns: The machine's end of each forward: this PC's socket itself on this PC's Incus;
    #   on a remote machine, a path in its tunnels folder that a reverse tunnel serves.
    def machine_ends(self, forwards: list[tuple[str, str]]) -> list[str]:
        if self.inst.t.local:
            return [here for _there, here in forwards]
        base = (self.inst.t.machine or {}).get("tunnels") or TUNNELS
        return [f"{base}/{self.inst.name}-{i}.sock" for i in range(len(forwards))]

    def session(self, command: str, forwards: list[tuple[str, str]]) -> subprocess.Popen:
        ends = self.machine_ends(forwards)
        if not self.inst.t.local and forwards:
            self._reverse = open_reverse(self.inst.t.machine,
                                         list(zip(ends, [h for _t, h in forwards])))
        for (there, _here), end in zip(forwards, ends):
            self.call(self.inst.proxy_call(f"way{self._devices}", there, end))
            self._devices += 1
        proc = self.popen(self._argv(command))
        if self._reverse is not None:
            threading.Thread(target=self._close_after, args=(proc,), daemon=True).start()
        return proc

    def _close_after(self, proc: subprocess.Popen) -> None:
        proc.wait()
        close_reverse(self._reverse)


def _popen(argv: list[str]) -> subprocess.Popen:
    return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=incus.subprocess_env(),
                            preexec_fn=no_core.off)  # noqa: PLW1509 - see no_core


# Opens the reverse tunnels (machine end, socket here) to machine ``m`` and waits until each
# end is there (the command run there waits for them, then says "ready").
# Returns: The ssh process (ended by close_reverse).
# Errors: remote.RemoteRefused when they did not open.
def open_reverse(m: dict, pairs: list[tuple[str, str]], *, wait: float = READY_WAIT
                 ) -> subprocess.Popen:
    tests = " && ".join(f"[ -S {shlex.quote(end)} ]" for end, _ in pairs) or "true"
    there = (f"i=0; until {tests}; do i=$((i+1)); [ $i -gt 200 ] && exit 7; sleep 0.1; done; "
             "echo ready; exec cat >/dev/null")
    argv = tunnel.dies_with_parent(tunnel.argv(m, reverse=tuple(pairs), command=there))
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=tunnel.subprocess_env())
    line = _readline(proc, wait)
    if line.strip() != b"ready":
        close_reverse(proc)
        err = (proc.stderr.read() or b"").decode("utf-8", "replace")
        raise remote.RemoteRefused("the tunnel home from the machine did not open: "
                                   + tunnel.reason(err))
    return proc


def _readline(proc: subprocess.Popen, wait: float) -> bytes:
    got: list[bytes] = []
    t = threading.Thread(target=lambda: got.append(proc.stdout.readline()), daemon=True)
    t.start()
    t.join(wait)
    return got[0] if got else b""


def close_reverse(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    with contextlib.suppress(OSError, ValueError):
        proc.stdin.close()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


# harness.entries.remote's Machine in an instance: its limits are the instance's, and what a
# step wrote comes back by Incus's file pull, checked against its fingerprints.
class IncusMachine(remote.Machine):
    limits_held_by_instance = True

    def __init__(self, transport: IncusTransport, *, root: str | None = None,
                 pull=None) -> None:
        super().__init__(transport, root=root or ROOT)
        self.pull = pull or self._pull

    def _pull(self, path: str, dest: Path) -> None:
        self.t.call(self.t.inst.pull_call(path, dest))

    # Brings back each path there (as "0", "1", ...) into ``into`` here: packed there, pulled,
    # its archive's sha256 and then each file's checked against what the instance said.
    # Returns: What was left out of each path's copy (remote.unpack).
    # Errors: RemoteRefused when it could not be packed or pulled, a fingerprint differs, or
    #   the archive is refused (remote.unpack, remote.judge); what is in one that was pulled is kept (remote.kept_by).
    #   ``covered`` as in remote.Machine.fetch: places the jail bound read-only, left out.
    def fetch(self, paths: list[str], into: Path,
              covered: dict[int, list[str]] | None = None) -> dict[int, list[tuple[str, str]]]:
        there = f"{self.root}/back-{uuid.uuid4().hex[:8]}.tar"
        p = self._agent("packto", there, *paths)
        try:
            prints = json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise remote.RemoteRefused("the instance gave no fingerprints for what the step "
                                       "wrote") from None
        with file_lock.temporary_folder(prefix="hx-pull-", dir=remote.spool_dir()) as d:
            got = Path(d) / "back.tar"
            try:
                self.pull(there, got)
            except (incus.IncusError, OSError) as exc:
                raise remote.RemoteRefused(f"what the step wrote could not be pulled: {exc}") \
                    from None
            try:
                left = check_pulled(got, prints, into, covered)
                remote.judge(into, covered, left)
            except remote.BROKEN as exc:
                with open(got, "rb") as fh:
                    kept = remote.kept_by(fh)
                raise remote.RemoteRefused("what the step wrote was refused when brought back: "
                                           f"{remote.why_not(exc)}{kept}") from None
        return left


# Extracts the pulled archive ``tar_path`` into ``into`` once its sha256 is ``prints``'s, then
# checks every regular file against ``prints["files"]`` (none missing, none extra, none other).
# Returns: What was left out of it (remote.unpack).
# Errors: remote.RemoteRefused naming the first difference; nothing is left in ``into`` then.
def check_pulled(tar_path: Path, prints: dict, into: Path,
                 covered: dict[int, list[str]] | None = None) -> dict[int, list[tuple[str, str]]]:
    if _sha(tar_path) != prints.get("sha256"):
        raise remote.RemoteRefused("what the step wrote changed on its way back (its "
                                   "archive's fingerprint differs), so none of it was put back")
    want = dict(prints.get("files") or {})
    work = Path(tempfile.mkdtemp(prefix="hx-check-", dir=into))
    try:
        try:
            with open(tar_path, "rb") as fh:
                left = remote.unpack(fh, work, covered)
        except (tarfile.TarError, OSError) as exc:
            raise remote.RemoteRefused(str(exc)) from None
        seen = {}
        for d, _dirs, names in os.walk(work):
            for n in names:
                full = Path(d) / n
                if full.is_file() and not full.is_symlink():
                    seen[full.relative_to(work).as_posix()] = _sha(full)
        if want != seen:
            # (The system here may take two names for one: then a file is under that of another, or was left out for it.)
            names = brought_home.Names(work)
            twins = {f"{i}/{rel}": f"{brought_home.TWINS}/{brought_home.number_of(to)}" for i, all_ in left.items()
                     for rel, to in all_ if brought_home.kind_of(to) == "same"}
            here = {twins.get(name) or names.of(name) or name: digest for name, digest in want.items()}
            want = here if len(here) == len(want) else want
        for name in sorted(set(want) | set(seen)):
            if want.get(name) != seen.get(name):
                raise remote.RemoteRefused(f"{name} of what the step wrote is not the file the "
                                           "instance fingerprinted, so none of it was put back")
        for child in work.iterdir():
            file_lock.replace(child, into / child.name)
        return left
    finally:

        file_lock.rmtree(work, ignore_errors=True)


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# What one placement keeps: its instance, the snapshot it can resume from, the API tunnel.
@dataclass
class Placement:
    target: Target
    instance: Instance | None
    api: tunnel.Tunnel | None = None
    snapshots: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.time)


# Opens what a placement on ``t`` needs: the tunnel to a remote machine's Incus API.
# Returns: The open tunnel, or None on this PC.
def open_api(t: Target) -> tunnel.Tunnel | None:
    if t.local:
        return None
    m = t.machine or {}
    return tunnel.Tunnel(m, port=int(m["port"]), there=incus.REMOTE_API).open()


# Runs ``launch`` (harness.entries.remote.Launch) on machine ``name``: makes its instance, runs
# the step there through harness.entries.remote.run (events to ``send``, controls from ``ops``),
# brings back what it wrote, then deletes the instance (kept, with a snapshot, when
# ``resumable`` and the step was paused or stopped before it finished).
# Returns: The placement (its instance and snapshots).
# Errors: remote.RemoteRefused before anything started there.
def run(name: str, launch, send, ops, on_start=None, *, resumable: bool = False,
        call=None, popen=None, pull=None, vm: bool = False, root: str | None = None
        ) -> Placement:
    call = call or _call
    try:
        t = target(name)
    except registry.MachineError as exc:
        raise remote.RemoteRefused(str(exc)) from None
    gpu = getattr(launch, "gpu", "none") not in ("", "none", None)
    if gpu and getattr(launch, "gpu", "") == "required" and not t.gpu:
        raise remote.RemoteRefused(f"{launch.entry_name} needs a GPU, and that machine has none")
    # Its instance must fit what the machine (and Haskap's share of it) has now: else it stops
    # here, before anything is made there, with why and where else it could run.
    why = misfit(t, launch)
    if why:
        raise remote.RemoteRefused(why)
    if t.ssh_only:
        # No instance there: the step runs in the machine's own bubblewrap sandbox, held to its
        # limits by a systemd user scope (harness.machines.ssh_machine); no instance to snapshot (a
        # paused step's outcome says so: ssh_machine.SNAPSHOT_NOTE).
        from harness.machines import ssh_machine

        if (t.machine or {}).get("vm") == "kvm":
            # This PC's Linux VM: started for the step (and stopped a while after the last).
            from harness.machines import kvm_vm

            with contextlib.ExitStack() as held:
                try:
                    m = held.enter_context(kvm_vm.use())
                except registry.MachineError as exc:
                    raise remote.RemoteRefused(str(exc)) from None
                ssh_machine.run(m, launch, send, ops, on_start, resumable=resumable)
            return Placement(target=t, instance=None)
        ssh_machine.run(t.machine, launch, send, ops, on_start,
                        resumable=resumable)
        return Placement(target=t, instance=None)
    inst = Instance(t)
    try:
        api = open_api(t)
    except registry.MachineError as exc:
        raise remote.RemoteRefused(f"the machine could not be reached: {exc}") from None
    placement = Placement(target=t, instance=inst, api=api)
    made = False
    keep = False
    try:
        try:
            ensure_local_image(t, call)
            for c in inst.create_calls(memory_mb=int(launch.memory_mb or DEFAULT_MEMORY_MB),
                                       tasks_max=int(launch.tasks_max or 0),
                                       gpu=gpu and t.gpu, vm=vm):
                call(c)
                made = True
        except incus.IncusError as exc:
            raise remote.RemoteRefused(f"the machine's Incus could not start the step's "
                                       f"instance: {exc}") from None
        _wait_ready(inst, call)
        m = IncusMachine(IncusTransport(inst, call=call, popen=popen), pull=pull, root=root)

        def controls():
            for op in ops:
                if op == "pause" and resumable:
                    snap = f"paused-{len(placement.snapshots) + 1}"
                    with contextlib.suppress(incus.IncusError):
                        call(inst.snapshot_call(snap))
                        placement.snapshots.append(snap)
                yield op

        ended: dict = {}

        # Its "exited" is held until the instance is deleted, as remote.run sends its own only
        # once the run's folder there is removed: the run ends on it, and the broker with it,
        # which would cut the delete short and leave the instance on the machine.
        def record(event: dict) -> None:
            if event.get("event") == "exited":
                ended.update(event)
                return
            send(event)

        remote.run(m, launch, record, controls(), on_start)
        keep = resumable and bool(placement.snapshots) and bool(ended.get("stopped"))
    finally:
        if made and not keep:
            try:
                call(inst.delete_call())
            except incus.IncusError as exc:
                import logging

                logging.getLogger(__name__).warning(
                    "The step's instance %s could not be deleted: %s", inst.ref, exc)
        if api is not None:
            api.close()
    if ended:
        send(dict(ended))
    return placement


# Returns: Why ``launch``'s instance does not fit on target ``t`` now (its memory with the
#   instance's overhead, its GPU), with where else it could run; "" when it fits or what it
#   would need is not known yet. On a machine reached by SSH alone no instance is made: a step
#   with no memory limit of its own is fitted against what its manifest declares (need_mb), as
#   the plan's fit check does, not against an instance's default size.
def misfit(t: Target, launch) -> str:
    from harness.machines import fit as fitting

    own = int(getattr(launch, "memory_mb", 0) or 0)
    if not own and t.ssh_only:
        own = int(getattr(launch, "need_mb", 0) or 0)
    needs = {"entry": getattr(launch, "entry_name", "") or "the step",
             "memory_mb": own or DEFAULT_MEMORY_MB,
             "gpu": str(getattr(launch, "gpu", "none") or "none"), "platforms": ()}
    got = fit(needs, t.machine if t.machine is not None else fitting.this_pc())
    if got.ok:
        return ""
    return (f"{needs['entry']} was not started on {got.label}: " + "; ".join(got.reasons)
            + ". " + fitting.offer(needs, got.machine, got))


# Waits until the new instance runs commands (its init up).
def _wait_ready(inst: Instance, call, wait: float = 60.0) -> None:
    end = time.monotonic() + wait
    while True:
        try:
            p = call(inst.exec_args("true"))
            if getattr(p, "returncode", 0) == 0:
                return
        except incus.IncusError:
            pass
        if time.monotonic() > end:
            raise remote.RemoteRefused("the step's instance did not start in time")
        time.sleep(0.5)


# Returns: Why machine ``name`` cannot take a step now ("" when it can): this PC without an
#   Incus the user can reach, or an added machine whose last check did not find it ready. Its
#   English, keeping its saying (language.kept): the page says it in the person's language.
def problem(name: str) -> str:
    try:
        t = target(name)
    except registry.MachineError as exc:
        return kept(exc.say)
    if t.local:
        return ""
    if (t.machine or {}).get("state") != "ready":
        return kept(saying("that machine did not answer its last check (Settings, Machines: "
                           "Check now)"))
    return ""


# Returns: "" when some machine can take a step now (this PC's own Incus, or an added machine
#   whose last check found it ready), else why none can: a clause after an entry's name, its
#   English keeping its saying (language.kept), so a sentence it is part of
#   (harness.entries.support.here_refusal) is said in the person's language on the page.
def any_ready() -> str:
    if incus.local_socket() is not None:
        return ""
    try:
        ms = registry.load()
    except Exception:  # noqa: BLE001 - unreadable settings: no machine can be used
        return kept(saying("needs a machine, and the machines cannot be read"))
    if any(m.get("state") == "ready" for m in ms):
        return ""
    if not ms:
        return kept(saying("needs a machine (Settings, Machines: Add machine), and none is added, "
                           "and this PC has no Incus"))
    return kept(saying("needs a machine that answered its last check (Settings, Machines: Check "
                       "now), and none did"))
