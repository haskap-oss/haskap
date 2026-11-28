# harness/machines/vm_session.py
# Purpose: One run of a catalog entry in this Mac's Linux VM (harness.machines.local_vm), for
#   an entry macOS cannot hold natively (local_vm.reason). The run itself stays on the Mac
#   (harness.entries.run: its grants on the model proxy, the command check, the person's
#   answers, its records, its outputs' checks); only what must be Linux happens in the guest,
#   by Haskap's own Linux code there (harness.machines.vm_guest):
#   * the entry is installed there as pinned (its Linux build), the first time it runs;
#   * its adapter says what to start there (``prepare``);
#   * Haskap's entry broker there checks the launch and starts it in its bubblewrap jail, with
#     every Linux control (the exec check, a network namespace, a display, containers).
#   No folder of the Mac is shared with the guest. The run's own places (its working copy, its
#   outputs and scratch folders, its input files) are shipped to the same paths there, each
#   archive and tree checked by digest (harness.entries.remote's shipping), and brought back
#   and mirrored here when the adapter has prepared and when the entry has ended; its outputs
#   are then checked here as always. Each service socket of the run on the Mac is a Unix
#   socket at the same path there, forwarded home over the one SSH session, so every model
#   request is admitted and charged on the Mac and the guest holds only the run's grant.
#   The Claude plan's own client (the pinned Claude Code) is relayed, as on a machine: it holds
#   only the run's grant, and Haskap's proxy on the Mac sends its requests with the plan's
#   sign-in, which never leaves the Mac (harness.entries.support.relayed_on_machine). A live
#   preview (and a port its entry point exposes) is served on the Mac through its bridge there,
#   which dials home over the same SSH session (harness.entries.inbound.serve_machine_bridge).
#   Not given in the VM yet, each refused before anything starts: any other plan's own sign-in
#   in the sandbox, agents in jails of their own, a caller's own runner.
# Used by: harness.entries.run (run_entry on a Mac), tests/machines/test_vm_session.py,
#   scripts/macos_vm_smoke.py.

from __future__ import annotations

import contextlib
import json
import os
import shlex
import stat
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from harness.entries import remote
from harness.entries.remote_agent import tree_digest
from harness.machines import local_vm, vm_guest
from harness.machines.registry import MachineError

READY_WAIT = 60.0
INSTALL_TIMEOUT = 3600.0


class VmRefused(ValueError):
    pass


# harness.entries.remote's transport to the guest: each command one SSH command there.
class SshTransport:

    def run(self, command: str, *, stdin=None, stdout=None,
            timeout: float = remote.COMMAND_TIMEOUT) -> subprocess.CompletedProcess:
        if isinstance(stdin, bytes) or stdin is None:
            return local_vm.run(command, input=stdin, stdout=stdout, timeout=timeout,
                                binary=True)
        return local_vm.run(command, stdin=stdin, stdout=stdout, timeout=timeout, binary=True)


# Returns: Why entry ``m`` (and its skill pack's manifest ``pack``, or None) runs in the VM on
#   this Mac ("" when it runs natively).
def wanted(m, pack=None) -> str:
    return local_vm.reason(m) or (local_vm.reason(pack) if pack is not None else "")


# One run in the VM. ``transport`` and ``popen`` stand in for SSH in tests.
class Session:

    def __init__(self, *, transport=None, popen=None, guest: str | None = None) -> None:
        self.t = transport or SshTransport()
        self.m = remote.Machine(self.t)
        self.popen = popen or self._popen
        # The guest command prefix (Haskap's environment there) and its Python.
        self.guest = guest if guest is not None else (
            local_vm.guest_env() + local_vm.guest_python())
        self.places: list[Path] = []
        self.id = uuid.uuid4().hex[:10]
        self._ssh: subprocess.Popen | None = None
        self._made: list[str] = []
        self._local_sock: Path | None = None
        self._record: str = ""

    @staticmethod
    def _popen(argv: list[str]) -> subprocess.Popen:
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=local_vm.subprocess_env())

    def _guest(self, *args: str, input: bytes | None = None,
               timeout: float = remote.COMMAND_TIMEOUT) -> dict:
        cmd = f"{self.guest} -m harness.machines.vm_guest {shlex.join(args)}"
        try:
            p = self.t.run(cmd, stdin=input, timeout=timeout)
        except (MachineError, subprocess.TimeoutExpired, OSError) as exc:
            raise VmRefused(f"the Linux VM did not answer: {exc}") from None
        out = (p.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        if p.returncode != 0 or not out:
            err = (p.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:]
            raise VmRefused("the Linux VM refused: " + (err[0][:400] if err else
                                                        f"exit {p.returncode}"))
        try:
            return json.loads(out[-1])
        except ValueError:
            raise VmRefused("the Linux VM answered nothing readable") from None

    # Returns: Where ``entry`` is installed in the guest as pinned, installing it there first
    #   when it is not (``said`` is told before a first install, which can take minutes).
    # Errors: VmRefused when it cannot be installed there.
    def installed(self, entry, said=None) -> Path:
        got = self._guest("installed", entry.id).get("installed")
        if not got:
            if said:
                said({"event": "adapter_control", "control": "vm_install",
                      "reason": f"installing {entry.manifest.name} in this Mac's Linux VM "
                                "(the first run there)"})
            got = self._guest("installed", entry.id, "--install",
                              timeout=INSTALL_TIMEOUT).get("installed")
        if not got:
            raise VmRefused(f"{entry.manifest.name} could not be installed as pinned in this "
                            "Mac's Linux VM")
        return Path(got)

    # Ships ``paths`` (folders or files here) to the same paths in the guest, each replaced
    # there by a copy whose digest is checked; one already the same there is not sent again.
    def push(self, paths) -> None:
        for p in dict.fromkeys(Path(x) for x in paths if x):
            if not os.path.lexists(p):
                continue
            digest = tree_digest(p)
            if self.m._agent("have", digest, str(p), ok=(0, 3, 4)).returncode != 0:
                self.m._ship(p, digest, str(p))

    # Brings ``paths`` back from the guest and makes each place here what it is there.
    # Errors: remote.RemoteRefused for an archive that is unsafe or could not be fetched.
    def pull(self, paths) -> None:
        paths = [Path(p) for p in dict.fromkeys(paths) if p]
        if not paths:
            return
        with tempfile.TemporaryDirectory(prefix="hx-vm-back-", dir=remote.spool_dir()) as d:
            self.m.fetch([str(p) for p in paths], Path(d))
            for i, here in enumerate(paths):
                got = Path(d) / str(i)
                if os.path.lexists(got):
                    here.parent.mkdir(parents=True, exist_ok=True)
                    remote.mirror(got, here)

    # Has the entry's adapter prepare the run in the guest (its places shipped first, and what
    # the adapter wrote into them brought back after).
    # Returns: The LaunchPlan, its paths the guest's (the same as here for the run's places).
    # Errors: ValueError with the adapter's own refusal; VmRefused.
    def prepare(self, ctx, extra=()) -> object:
        self.places = [p for p in dict.fromkeys(
            (ctx.workspace, ctx.outputs_dir, ctx.scratch)) if p]
        inside = lambda p: any(Path(p) == w or w in Path(p).parents
                               for w in self.places)
        self.push([*self.places,
                   *(p for p in (*ctx.inputs.values(), *extra) if p and not inside(p))])
        got = self._guest("prepare",
                          input=json.dumps(vm_guest.context_data(ctx)).encode() + b"\n")
        if got.get("refused"):
            raise ValueError(str(got["refused"]))
        plan = vm_guest.plan_from(got["plan"])
        if plan.agent_jails:
            raise VmRefused("its agents each run in a jail of their own, which Haskap does not "
                            "give in this Mac's Linux VM yet")
        self.pull(self.places)
        return plan

    # Starts Haskap's broker in the guest for launch ``request`` (as harness.entries.run built
    # it), with every service socket it names forwarded home, and the run's places shipped
    # again (what the Mac's side wrote since the adapter prepared).
    # Returns: The broker's socket here, for the launch to be sent to.
    # Errors: VmRefused when the request needs what the VM does not give, or the broker there
    #   did not start.
    def broker(self, request: dict, tmp: Path) -> str:
        if request.get("signin"):
            raise VmRefused("it uses the plan's own sign-in in its sandbox, which never leaves "
                            "this Mac, so it cannot run in the Linux VM on this connection")
        if request.get("agents_socket"):
            raise VmRefused("its agents each run in a jail of their own, which Haskap does not "
                            "give in this Mac's Linux VM yet")
        socks, folders = _sockets_and_folders(request, Path(tmp))
        self._record = str(request.get("exec_record") or "")
        tmp = Path(tmp)
        self.push([*self.places, *(f for f in folders
                                   if not any(f == w or w in f.parents for w in self.places))])
        there = f"/tmp/hx-vm-{self.id}"
        dirs = sorted({str(Path(s).parent) for s in socks}
                      | ({str(Path(self._record).parent)} if self._record else set())
                      | {there, str(tmp)})
        self._made = [there]
        self.m.sh("mkdir -p -m 700 -- " + " ".join(shlex.quote(d) for d in dirs))
        fd, name = tempfile.mkstemp(prefix="hxvm-", suffix=".sock", dir=str(tmp))
        os.close(fd)
        os.unlink(name)
        self._local_sock = Path(name)
        conf = {"socket": f"{there}/broker.sock", "private_tmp": str(tmp),
                "writable": [str(p) for p in self.places]}
        argv = local_vm.ssh_argv(
            f"{self.guest} -m harness.machines.vm_guest broker",
            local=((name, conf["socket"]),), reverse=tuple((s, s) for s in socks))
        self._ssh = self.popen(argv)
        self._ssh.stdin.write(json.dumps(conf).encode() + b"\n")
        self._ssh.stdin.flush()
        got: list[bytes] = []
        t = threading.Thread(target=lambda: got.append(self._ssh.stdout.readline()), daemon=True)
        t.start()
        t.join(READY_WAIT)
        if not got or got[0].strip() != b"ready":
            err = b""
            with contextlib.suppress(Exception):
                self._ssh.kill()
                err = self._ssh.stderr.read() or b""
            last = err.decode("utf-8", "replace").strip().splitlines()[-1:]
            raise VmRefused("Haskap's broker did not start in the Linux VM"
                            + (f": {last[0][:300]}" if last else ""))
        return name

    # After the entry ended: brings its places (and the exec check's record) back here.
    # Returns: "" or what could not be brought back.
    def finish(self) -> str:
        try:
            self.pull(self.places)
            if self._record:
                with tempfile.TemporaryDirectory(prefix="hx-vm-rec-",
                                                 dir=remote.spool_dir()) as d:
                    self.m.fetch([self._record], Path(d))
                    got = Path(d) / "0"
                    if got.is_file():
                        with open(self._record, "ab") as out:
                            out.write(got.read_bytes())
        except (remote.RemoteRefused, OSError) as exc:
            return f"what the entry wrote in the Linux VM could not be brought back: {exc}"
        return ""

    # Ends the session: the broker there stops (its input closes), and the run's places and
    # folders there are removed.
    def close(self) -> None:
        if self._ssh is not None:
            with contextlib.suppress(OSError, ValueError):
                self._ssh.stdin.close()
            try:
                self._ssh.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self._ssh.kill()
            self._ssh = None
        if self._local_sock is not None:
            with contextlib.suppress(OSError):
                self._local_sock.unlink()
        gone = [*self._made, *(str(p) for p in self.places)]
        if gone:
            with contextlib.suppress(Exception):
                self.m.sh("rm -rf -- " + " ".join(shlex.quote(g) for g in gone))


# Returns: (the Unix sockets ``request`` names that exist here; the folders it names in the
#   run's private tmp that are not sockets, e.g. its interception folder), each found among
#   its top-level text values. A value the run names as /tmp/<relative> (harness.entries.run's
#   _as_tmp) is the file under ``tmp`` here, which the broker there finds at the same place.
def _sockets_and_folders(request: dict, tmp: Path) -> tuple[list[str], list[Path]]:
    socks, folders = [], []
    for key, v in request.items():
        if not isinstance(v, str) or not v.startswith("/"):
            continue
        real = str(Path(tmp) / v[len("/tmp/"):]) if v.startswith("/tmp/") else v
        try:
            mode = os.stat(real).st_mode
        except OSError:
            continue
        if stat.S_ISSOCK(mode):
            socks.append(real)
        elif stat.S_ISDIR(mode) and key in ("intercept_dir", "skills_dir"):
            folders.append(Path(real))
    return list(dict.fromkeys(socks)), folders


# Opens a session for one run: the VM held (started when it is stopped) until the run ends.
# Errors: VmRefused when the VM is not set up or does not start.
@contextlib.contextmanager
def open_session(**kw):
    try:
        with local_vm.use():
            s = Session(**kw)
            try:
                yield s
            finally:
                s.close()
    except MachineError as exc:
        raise VmRefused(str(exc)) from None
