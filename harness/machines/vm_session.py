# harness/machines/vm_session.py
# Purpose: One run of a catalog entry in this Mac's Linux VM (harness.machines.local_vm), for
#   an entry macOS cannot hold natively (local_vm.reason), or in this PC's Linux VM on Windows
#   (harness.machines.windows_vm, for an entry that runs Linux containers: windows_vm.reason),
#   the same way: on Windows each path of the run is the guest's form of it
#   (windows_vm.guest_path: C:\Users\x at /hx/c/Users/x), the context, plan and launch
#   crossing with their paths given in it, and the SSH session is Haskap's own link
#   (harness.machines.vm_link) over wsl.exe or the QEMU guest's SSH. The run itself stays on the Mac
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
# Used by: harness.entries.run (run_entry on a Mac or Windows), tests/machines/test_local_vm.py,
#   tests/machines/test_windows_vm.py, scripts/macos_vm_smoke.py.

from __future__ import annotations

import contextlib
import json
import os
import shlex
import stat
import subprocess
import sys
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


# Returns: This computer's Linux VM module: the Mac's (local_vm) or Windows' (windows_vm).
def vm():
    if sys.platform == "win32":
        from harness.machines import windows_vm

        return windows_vm
    return local_vm


# Returns: The VM's name in a sentence ("this Mac's Linux VM", "this PC's Linux VM").
def name() -> str:
    return "this PC's Linux VM" if sys.platform == "win32" else "this Mac's Linux VM"


# Returns: Where path ``p`` of this computer is in the guest (the same path on a Mac).
def there(p) -> str:
    return vm().guest_path(p) if sys.platform == "win32" else str(p)


# Returns: ``data`` with this computer's paths in it given as the guest's (as it is on a Mac).
def guest_data(data):
    return vm().guest_data(data) if sys.platform == "win32" else data


# Returns: The guest's ``plan`` with the paths of its places (each a Path) given as this
#   computer's (the same plan on a Mac); a path only the guest has keeps its guest form.
def host_plan(plan):
    if sys.platform != "win32":
        return plan
    import dataclasses

    here = vm().host_path
    conv = lambda xs: tuple(Path(here(str(x).replace(os.sep, "/"))) for x in xs)
    one = lambda x: Path(here(str(x).replace(os.sep, "/"))) if x is not None else None
    return dataclasses.replace(
        plan, chdir=one(plan.chdir), ro=conv(plan.ro), rw=conv(plan.rw),
        hidden=conv(plan.hidden), sealed=conv(plan.sealed),
        browser_uploads=conv(plan.browser_uploads),
        offered_skills=one(plan.offered_skills), login_shell=one(plan.login_shell))


# harness.entries.remote's transport to the guest: each command one SSH command there.
class SshTransport:

    def run(self, command: str, *, stdin=None, stdout=None,
            timeout: float = remote.COMMAND_TIMEOUT) -> subprocess.CompletedProcess:
        if isinstance(stdin, bytes) or stdin is None:
            return vm().run(command, input=stdin, stdout=stdout, timeout=timeout,
                            binary=True)
        return vm().run(command, stdin=stdin, stdout=stdout, timeout=timeout, binary=True)


# Returns: Why entry ``m`` (and its skill pack's manifest ``pack``, or None) runs in the VM on
#   this computer ("" when it runs natively).
def wanted(m, pack=None) -> str:
    return vm().reason(m) or (vm().reason(pack) if pack is not None else "")


# One run in the VM. ``transport`` and ``popen`` stand in for SSH in tests.
class Session:

    def __init__(self, *, transport=None, popen=None, guest: str | None = None) -> None:
        self.t = transport or SshTransport()
        self.m = remote.Machine(self.t)
        self.popen = popen or self._popen
        # The guest command prefix (Haskap's environment there) and its Python.
        self.guest = guest if guest is not None else (vm().guest_env() + vm().guest_python())
        self.places: list[Path] = []
        self.id = uuid.uuid4().hex[:10]
        self._ssh: subprocess.Popen | None = None
        self._made: list[str] = []
        self._local_sock: Path | None = None
        self._record: str = ""

    @staticmethod
    def _popen(argv: list[str]) -> subprocess.Popen:
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=vm().subprocess_env())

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
                      "reason": f"installing {entry.manifest.name} in {name()} "
                                "(the first run there)"})
            got = self._guest("installed", entry.id, "--install",
                              timeout=INSTALL_TIMEOUT).get("installed")
        if not got:
            raise VmRefused(f"{entry.manifest.name} could not be installed as pinned in "
                            f"{name()}")
        return Path(got)

    # Ships ``paths`` (folders or files here) to the same paths in the guest, each replaced
    # there by a copy whose digest is checked; one already the same there is not sent again.
    def push(self, paths) -> None:
        for p in dict.fromkeys(Path(x) for x in paths if x):
            if not os.path.lexists(p):
                continue
            digest = tree_digest(p)
            if self.m._agent("have", digest, there(p), ok=(0, 3, 4)).returncode != 0:
                self.m._ship(p, digest, there(p))

    # Brings ``paths`` back from the guest and makes each place here what it is there.
    # Errors: remote.RemoteRefused for an archive that is unsafe or could not be fetched.
    def pull(self, paths) -> None:
        paths = [Path(p) for p in dict.fromkeys(paths) if p]
        if not paths:
            return
        with tempfile.TemporaryDirectory(prefix="hx-vm-back-", dir=remote.spool_dir()) as d:
            self.m.fetch([there(p) for p in paths], Path(d))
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
        got = self._guest("prepare", input=json.dumps(
            guest_data(vm_guest.context_data(ctx))).encode() + b"\n")
        if got.get("refused"):
            raise ValueError(str(got["refused"]))
        plan = host_plan(vm_guest.plan_from(got["plan"]))
        if plan.agent_jails:
            raise VmRefused("its agents each run in a jail of their own, which Haskap does not "
                            f"give in {name()} yet")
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
                            "this computer, so it cannot run in the Linux VM on this connection")
        if request.get("agents_socket"):
            raise VmRefused("its agents each run in a jail of their own, which Haskap does not "
                            f"give in {name()} yet")
        socks, folders = _sockets_and_folders(request, Path(tmp))
        self._record = str(request.get("exec_record") or "")
        tmp = Path(tmp)
        self.push([*self.places, *(f for f in folders
                                   if not any(f == w or w in f.parents for w in self.places))])
        own = f"/tmp/hx-vm-{self.id}"
        dirs = sorted({there(Path(s).parent) for s in socks}
                      | ({there(Path(self._record).parent)} if self._record else set())
                      | {own, there(tmp)})
        self._made = [own]
        self.m.sh("mkdir -p -m 700 -- " + " ".join(shlex.quote(d) for d in dirs))
        fd, sock_name = tempfile.mkstemp(prefix="hxvm-", suffix=".sock", dir=str(tmp))
        os.close(fd)
        os.unlink(sock_name)
        self._local_sock = Path(sock_name)
        conf = {"socket": f"{own}/broker.sock", "private_tmp": there(tmp),
                "writable": [there(p) for p in self.places]}
        if sys.platform == "win32":
            # (The launch goes to the broker there as it is now: with the guest's paths.)
            request.update(guest_data(dict(request)))
        argv = vm().ssh_argv(
            f"{self.guest} -m harness.machines.vm_guest broker",
            local=((sock_name, conf["socket"]),), reverse=tuple((there(s), s) for s in socks))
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
        return sock_name

    # After the entry ended: brings its places (and the exec check's record) back here.
    # Returns: "" or what could not be brought back.
    def finish(self) -> str:
        try:
            self.pull(self.places)
            if self._record:
                with tempfile.TemporaryDirectory(prefix="hx-vm-rec-",
                                                 dir=remote.spool_dir()) as d:
                    self.m.fetch([there(self._record)], Path(d))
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
        gone = [*self._made, *(there(p) for p in self.places)]
        if gone:
            with contextlib.suppress(Exception):
                self.m.sh("rm -rf -- " + " ".join(shlex.quote(g) for g in gone))


# Windows marks a Unix socket's file with this reparse tag (IO_REPARSE_TAG_AF_UNIX); its
#   stat mode says no socket.
_AF_UNIX_TAG = 0x80000023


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
            st = os.lstat(real) if sys.platform == "win32" else os.stat(real)
        except OSError:
            continue
        mode = st.st_mode
        if stat.S_ISSOCK(mode) or getattr(st, "st_reparse_tag", 0) == _AF_UNIX_TAG:
            socks.append(real)
        elif stat.S_ISDIR(mode) and key in ("intercept_dir", "skills_dir"):
            folders.append(Path(real))
    return list(dict.fromkeys(socks)), folders


# Opens a session for one run: the VM held (started when it is stopped) until the run ends.
# Errors: VmRefused when the VM is not set up or does not start.
@contextlib.contextmanager
def open_session(**kw):
    try:
        with vm().use():
            s = Session(**kw)
            try:
                yield s
            finally:
                s.close()
    except MachineError as exc:
        raise VmRefused(str(exc)) from None
