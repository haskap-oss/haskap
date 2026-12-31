# harness/machines/machine_guest.py
# Purpose: A saved Linux machine reached by SSH alone (harness.machines.ssh_machine, its record's
#   kind "ssh") as the guest of a run's session on Windows (harness.machines.vm_session's
#   ``backend``, in place of this PC's Linux VM). Haskap on Windows installs each entry for
#   Windows, so it cannot ship that installation to a Linux machine as Linux Haskap does
#   (harness.entries.remote); instead the run goes the way a run in this PC's Linux VM goes:
#   Haskap's own Linux side there installs the entry as pinned (its Linux build), its adapter
#   prepares it there, and Haskap's broker there starts it in its bubblewrap jail, while the
#   run itself (its grants on the model proxy, the command check, the person's answers, its
#   records) stays on this PC. Everything there is the machine user's own (STEPS_USER, whom
#   the machine's setup made; nothing needs root): Haskap's folder in its home (the probe's
#   root, ~/.cache/haskap-remote, BASE under it) holds
#   * haskap: a copy of Haskap's source (local_vm's archive: never the person's data, settings
#     or keys), sent again when it changes;
#   * uv: the pinned uv for the machine's platform (config/toolchains.yaml), downloaded here,
#     checked against its pinned sha256, sent checked by digest and unpacked there; with it
#     Python GUEST_ENTRY_PYTHON (uv checks what it downloads) and haskap-env, Haskap's small
#     environment there (windows_vm.GUEST_WHEELS, each pinned by hash in requirements.lock);
#     Haskap's native library comes in its copy (the Windows package carries Linux's), or, from
#     a checkout, is built there with the pinned Rust and the machine's C compiler
#     (windows_vm.guest_library);
#   * haskap-data: Haskap's data there (HASKAP_HOME: the entries installed there, the pinned
#     uv where Haskap looks for it); it holds no key or sign-in of the person's;
#   * hx: this PC's paths, each at its guest form (C:\Users\x at hx/c/Users/x), where the
#     run's places are shipped (by digest, as for the VM) and brought back;
#   * runs: each session's own folder (its broker's socket).
#   Every command and the session are the machine's SSH with Haskap's options
#   (harness.machines.tunnel: its pinned host keys, StrictHostKeyChecking=yes, never trusted on
#   first use; on Windows its own OpenSSH client), the session Haskap's link over it
#   (harness.machines.vm_link), so each service socket of the run is reached from there only
#   through it. Only the run's grant crosses: the session refuses a run that would carry the
#   plan's own sign-in, and harness.entries.run one whose accounts' keys would.
# Used by: harness.entries.run (run_entry on Windows with a saved machine),
#   tests/machines/test_machine_guest.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from harness.entries import remote
from harness.entries.remote_agent import tree_digest
from harness.machines import local_vm, ssh_machine, tunnel, windows_vm
from harness.machines.vm_session import VmRefused

# Haskap's Linux side's folder in the probe's root there.
BASE = "linux"
# The platforms whose pinned uv Haskap's Linux side there is set up with (the probe's
# "platform": remote_agent._platform), each its tag in config/toolchains.yaml.
UV_TAGS = {"linux-x64": "linux-x64", "linux-arm64": "linux-arm64"}
SETUP_TIMEOUT = windows_vm.SETUP_TIMEOUT
SOURCE_TIMEOUT = 900.0
DOWNLOAD_TIMEOUT = 300.0


# A saved machine reached by SSH alone (its record ``m``), as a session's guest.
# ``transport`` stands in for its SSH in tests; ``opener`` for the uv download.
class MachineGuest:

    def __init__(self, m: dict, *, transport=None, opener=None) -> None:
        self.m = m
        self.t = transport or ssh_machine.SSHTransport(m)
        self.machine = remote.Machine(self.t)
        self.opener = opener or urllib.request.urlopen
        self._base = ""

    # Returns: The machine in a sentence ("the machine lab-box").
    def name(self) -> str:
        return f"the machine {self.m.get('label') or (self.m.get('ssh') or {}).get('host')}"

    # Returns: Haskap's Linux side's folder there (absolute), read from the machine's probe once.
    # Errors: VmRefused when the machine could not be probed.
    @property
    def base(self) -> str:
        if not self._base:
            try:
                root = self.machine.probe()["root"]
            except (remote.RemoteRefused, KeyError, OSError, subprocess.TimeoutExpired) as exc:
                raise VmRefused(f"{self.name()} could not be read: {exc}") from None
            if not str(root).startswith("/"):
                raise VmRefused(f"{self.name()} named no folder of its own for Haskap")
            self._base = f"{str(root).rstrip('/')}/{BASE}"
        return self._base

    # Returns: The folder there of this PC's drives (each run's places under it).
    @property
    def drives(self) -> str:
        return f"{self.base}/hx"

    # Returns: The folder there of each session's own folder.
    @property
    def runs_dir(self) -> str:
        return f"{self.base}/runs"

    # Returns: Where path ``p`` of this PC is there (windows_vm.guest_path under ``drives``).
    def guest_path(self, p) -> str:
        return windows_vm.guest_path(p, self.drives)

    # Returns: The path on this PC of path ``s`` there (guest_path's inverse).
    def host_path(self, s: str) -> str:
        return windows_vm.host_path(s, self.drives)

    # Returns: ``data`` with this PC's paths in it given as their places there.
    def guest_data(self, data):
        return windows_vm.guest_data(data, self.drives)

    # Runs shell ``command`` there (as the machine's user, over its SSH).
    # Returns: The CompletedProcess (its output bytes).
    # Errors: subprocess.TimeoutExpired, OSError; MachineError when ssh is not installed here.
    def run(self, command: str, *, timeout: float = 120.0, input=None, stdin=None, stdout=None,
            binary: bool = True) -> subprocess.CompletedProcess:
        if isinstance(input, str):
            input = input.encode("utf-8")
        return self.t.run(command, stdin=stdin if stdin is not None else input, stdout=stdout,
                          timeout=timeout)

    # Returns: The argv of one session there (harness.machines.vm_link's client here, its
    #   server there on Haskap's Python there): ``command`` run with its standard input and
    #   output here, each (here, there) of ``local`` a Unix socket here joined to one there,
    #   each (there, here) of ``reverse`` one there joined to one here.
    def ssh_argv(self, command: str | None = None, *, local: tuple[tuple[str, str], ...] = (),
                 reverse: tuple[tuple[str, str], ...] = ()) -> list[str]:
        from harness.machines import vm_link

        spec = {"command": command or "true", "local": [list(x) for x in local],
                "reverse": [list(x) for x in reverse]}
        link = f"{self.base}/haskap/harness/machines/vm_link.py"
        serve = f"exec {shlex.quote(self.guest_python())} -I {shlex.quote(link)} serve"
        return [_python(), "-I", str(Path(vm_link.__file__).resolve()), "client",
                json.dumps(spec), "--", *self.transport_argv(serve)]

    # Returns: The argv running shell ``command`` there with its standard input and output
    #   here: the machine's ssh with Haskap's options (tunnel.argv: its pinned host keys).
    # Errors: MachineError when ssh is not installed here.
    def transport_argv(self, command: str) -> list[str]:
        return tunnel.dies_with_parent(tunnel.argv(self.m, command=command))

    # Returns: The environment a session's process runs with here (tunnel's: ssh's alone).
    def subprocess_env(self) -> dict[str, str]:
        return tunnel.subprocess_env()

    # Returns: The command prefix running Haskap's Linux side there: in its copy of Haskap, its
    #   own data folder, never sudo.
    def guest_env(self) -> str:
        b = self.base
        return (f"cd {shlex.quote(b + '/haskap')} && HASKAP_HOME={shlex.quote(b + '/haskap-data')} "
                "HASKAP_LINUX_DESKTOP=1 PATH=/usr/local/bin:/usr/bin:/bin ")

    # Returns: Haskap's Python there.
    def guest_python(self) -> str:
        return f"{self.base}/haskap-env/bin/python"

    # Holds the machine for one run: Haskap's Linux side there made ready first (provision).
    # Errors: VmRefused when it cannot be.
    @contextlib.contextmanager
    def use(self):
        self.provision()
        yield self

    # Makes Haskap's Linux side there the one here (see the file's header), unless its record
    # there (BASE/ready) says it already is.
    # Errors: VmRefused with what failed.
    def provision(self, *, progress=None) -> None:
        from harness.paths import harness_root

        say = progress or (lambda *_a: None)
        facts = self._probe()
        tag = UV_TAGS.get(str(facts.get("platform") or ""))
        if not tag:
            raise VmRefused(f"{self.name()} is {facts.get('platform')}; Haskap on Windows runs "
                            "entries on a Linux machine (x64 or ARM64)")
        decl = uv_decl(tag)
        root = harness_root()
        stamp = f"{local_vm.source_stamp(root)}:{decl['sha256']}"
        b = shlex.quote(self.base)
        ready = self._text(f"cat {b}/ready 2>/dev/null || true", 60).strip()
        if ready == stamp:
            return
        self._ok(f"mkdir -p -m 700 -- {b} && chmod 700 -- {b} && rm -f -- {b}/ready", 60,
                 "its folder for Haskap could not be made")
        say("source")
        src = shlex.quote(self.base + "/haskap")
        with local_vm._source_archive(root) as fh:
            self._ok(f"mkdir -p {src} && cd {src} && find . -mindepth 1 -maxdepth 1 "
                     "-exec rm -rf {} + && tar -xzf -", SOURCE_TIMEOUT,
                     "Haskap could not be copied there", stdin=fh)
        say("uv")
        uv = self._ship_uv(decl)
        say("setup")
        venv = self.base + "/haskap-env"
        reqs = windows_vm.guest_requirements(
            (root / "requirements.lock").read_text(encoding="utf-8"))
        q, qv = shlex.quote(uv), shlex.quote(venv)
        py = windows_vm.GUEST_ENTRY_PYTHON
        self._ok(f"{q} python install {py} 2>&1 | tail -n 5 && "
                 f"{{ [ -x {qv}/bin/python ] || {q} venv --quiet --python {py} {qv}; }} && "
                 f"cat > {qv}/wheels.txt && {q} pip install --quiet --python {qv}/bin/python "
                 f"--no-deps --require-hashes --only-binary :all: -r {qv}/wheels.txt 2>&1 "
                 "| tail -n 20 && "
                 + windows_vm.guest_library(self.guest_env(), self.guest_python()) + " && "
                 + self.guest_env() + f"{shlex.quote(self.guest_python())} "
                 "-c 'import harness.machines.vm_guest, harness.entries.broker'",
                 SETUP_TIMEOUT, "Haskap's Linux side did not finish there",
                 stdin=reqs.encode("utf-8"))
        # The pinned uv where Haskap's Linux side there looks for it (toolchains.uv_home_dir in
        # its data folder), its marker the pinned sha256 as install_uv writes it.
        place = ("import shutil, sys; from harness.runtime import toolchains as t; "
                 "h = t.uv_home_dir(); "
                 "(t.pinned_uv() is None) and (h.parent.mkdir(parents=True, exist_ok=True), "
                 "shutil.rmtree(h, ignore_errors=True), "
                 "shutil.copytree(sys.argv[1], h, symlinks=True)); "
                 "sys.exit(0 if t.pinned_uv() else 1)")
        # (Not -I: Haskap's copy there, its working folder, is what it imports.)
        self._ok(self.guest_env() + f"{shlex.quote(self.guest_python())} -c "
                 f"{shlex.quote(place)} {shlex.quote(self.base + '/uv')}", 300,
                 "the pinned uv could not be put in place there")
        self._ok(f"printf '%s' {shlex.quote(stamp)} > {b}/ready", 60,
                 "its folder for Haskap could not be written")

    # Returns: The machine's probe (remote_agent.probe).
    # Errors: VmRefused.
    def _probe(self) -> dict:
        _ = self.base
        return self.machine.probe()

    # Returns: What ``command`` printed there (text).
    # Errors: VmRefused when it could not run or failed.
    def _text(self, command: str, timeout: float) -> str:
        return self._ok(command, timeout, "it did not answer")

    # Runs ``command`` there (``stdin`` bytes or a file).
    # Returns: Its output as text.
    # Errors: VmRefused saying ``what`` and the end of what it printed, when it failed.
    def _ok(self, command: str, timeout: float, what: str, *, stdin=None) -> str:
        try:
            p = self.t.run(command, stdin=stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise VmRefused(f"{self.name()}: {what} (no answer in {timeout:g} s)") from None
        except OSError as exc:
            raise VmRefused(f"{self.name()} could not be reached: {exc}") from None
        out = (p.stdout or b"").decode("utf-8", "replace")
        if p.returncode != 0:
            err = (p.stderr or b"").decode("utf-8", "replace")
            if p.returncode == 255:
                raise VmRefused(f"{self.name()} could not be reached: {tunnel.reason(err)}")
            tail = "\n".join((out + err).strip().splitlines()[-8:])
            raise VmRefused(f"{self.name()}: {what}" + (f":\n{tail}" if tail else ""))
        return out

    # Puts the pinned uv of ``decl`` there, unless it is there with its marker (the pinned
    # sha256): its archive downloaded here and its sha256 checked (fetch_uv), sent as a file
    # checked by digest there, and unpacked there by the machine's python3 with tarfile's data
    # filter (which keeps its program's mode, as this PC's file system cannot), its marker
    # written as install_uv writes it.
    # Returns: Its program's path there.
    # Errors: VmRefused when the download is not the pinned file, or it could not be sent or
    #   unpacked.
    def _ship_uv(self, decl: dict) -> str:
        from harness.runtime import toolchains

        dest = f"{self.base}/uv"
        binary = f"{dest}/{decl['binary']}"
        marker = f"{dest}/{toolchains.MARKER}"
        sha = decl["sha256"]
        have = self._text(f"[ -x {shlex.quote(binary)} ] && cat {shlex.quote(marker)} "
                          "2>/dev/null || true", 60).strip()
        if have == sha:
            return binary
        archive_there = f"{self.base}/uv.tar.gz"
        with tempfile.TemporaryDirectory(prefix="hx-uv-", dir=remote.spool_dir()) as tmp:
            archive = fetch_uv(decl, Path(tmp), opener=self.opener)
            try:
                self.machine._ship(archive, tree_digest(archive), archive_there)
            except remote.RemoteRefused as exc:
                raise VmRefused(f"{self.name()}: the pinned uv could not be sent: {exc}") \
                    from None
        new = shlex.quote(dest + ".new")
        unpack = ("import sys, tarfile; t = tarfile.open(sys.argv[1]); "
                  "t.extractall(sys.argv[2], filter='data')")
        self._ok(f"rm -rf -- {new} && mkdir -m 700 -- {new} && /usr/bin/python3 -I -c "
                 f"{shlex.quote(unpack)} {shlex.quote(archive_there)} {new} && "
                 f"[ -x {new}/{shlex.quote(decl['binary'])} ] && "
                 f"printf '%s\\n' {shlex.quote(sha)} > {new}/{toolchains.MARKER} && "
                 f"rm -rf -- {shlex.quote(dest)} {shlex.quote(archive_there)} && "
                 f"mv -- {new} {shlex.quote(dest)}", 300,
                 "the pinned uv could not be unpacked there")
        return binary


# Returns: The uv declaration of config/toolchains.yaml for platform ``tag`` (resolved as
#   harness.runtime.toolchains.resolve does there).
# Errors: VmRefused when none is pinned for it.
def uv_decl(tag: str) -> dict:
    import yaml

    from harness.paths import harness_root
    from harness.runtime import toolchains

    raw = yaml.safe_load((harness_root() / toolchains.DECLARED).read_text(encoding="utf-8"))
    decl = toolchains.resolve(dict((raw or {}).get("uv") or {}), tag)
    if not all(decl.get(k) for k in ("version", "url", "sha256", "binary")) \
            or decl.get("unavailable"):
        raise VmRefused(f"config/toolchains.yaml pins no uv for {tag}")
    return decl


# Downloads the uv archive ``decl`` names into ``into`` and checks its sha256.
# Returns: The archive.
# Errors: VmRefused when the download failed or is not the pinned file.
def fetch_uv(decl: dict, into: Path, *, opener=urllib.request.urlopen) -> Path:
    archive = into / "uv.tar.gz"
    try:
        with opener(decl["url"], timeout=DOWNLOAD_TIMEOUT) as resp, open(archive, "wb") as fh:
            shutil.copyfileobj(resp, fh)
    except OSError as exc:
        raise VmRefused(f"the pinned uv could not be downloaded: {exc}") from None
    h = hashlib.sha256()
    with open(archive, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != decl["sha256"]:
        raise VmRefused(f"refused: the uv download has sha256 {h.hexdigest()}, not the pinned "
                        f"{decl['sha256']}")
    return archive


# Returns: This PC's Python for the link's side here (the interpreter Haskap runs on).
def _python() -> str:
    return getattr(sys, "_base_executable", "") or sys.executable
