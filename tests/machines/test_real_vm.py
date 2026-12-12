# tests/machines/test_real_vm.py
# Purpose: Runs on a machine that is a real computer of its own: a Debian 13 VM (the dated
#   genericcloud image of the same release Haskap pins for the Mac's Linux VM, here for amd64,
#   checked by size, sha256 and Debian's own sha512) booted with QEMU and KVM, cloud-init giving
#   it an unprivileged user with this test's key and bubblewrap, reached only over SSH: each of
#   the machine's commands over ssh, each tunnel home an ssh reverse forward of a Unix socket
#   (harness.entries.remote's transport interface, as harness.machines.placement's reverse
#   tunnels are). On it, for real:
#   * an entry that needs the container engine: its pinned image pulled there by digest through
#     the run's pull gate home, each exec a sandbox on the image there, checked by the run's
#     risk service home, held to its memory limit in a systemd user scope there;
#   * an entry that needs the container daemon: its pinned Podman in its own sandbox there, an
#     image built and a container run, its published port reached by the jail through the
#     daemon sandbox's ports socket;
#   * another machine's programs: the jail's emulator shipped and registered in a binfmt_misc
#     of the jail's own user namespace there;
#   * an entry's own account key and a skill pack's: the VM's jail holds a placeholder, the
#     service at the declared host receives the real key, put in on this computer
#     (harness.entries.intercept.KeyGate); nothing sent to the VM, and nothing on its disk,
#     holds a key;
#   * Gas City on the Claude plan: a real city in its jail there (its 8 GB scope: the VM has
#     MEMORY_MB; the VM's git, installed by cloud-init from Debian's archive as bubblewrap is;
#     Gas City's own pinned tmux, jq and lsof, Debian 13's builds, as the VM has none of its
#     own), its polecat's pinned OpenCode terminal re-hosted on the plan;
#   * Claude Code on the Claude plan: the pinned Claude Code in its jail there, its requests
#     through the tunnel to Haskap's proxy here, which relays them with the plan's sign-in
#     (stood in for) to a stand-in for Anthropic; the sign-in never sent there.
#   The VM is killed when the module ends (and with the test process, PR_SET_PDEATHSIG), its
#   disk an overlay in the test's scratch. Opt-in (HASKAP_REAL_VM=1): it downloads the image
#   once (into HASKAP_REAL_VM_CACHE, default /var/tmp/haskap-test-vm, kept only with its pinned
#   digests) and boots a VM. Needs /dev/kvm, qemu-system-x86_64, qemu-img, genisoimage and ssh.
# Used by: pytest (scripts/run_tests.py collects it; skipped unless opted in).

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from harness.entries import remote

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

IMAGE = {
    "name": "debian-13-genericcloud-amd64-20261123-2671.qcow2",
    "url": ("https://cloud.debian.org/images/cloud/trixie/20261123-2671/"
            "debian-13-genericcloud-amd64-20261123-2671.qcow2"),
    "sha256": "6b220af8e98d6f8c47fe64f4a13291cedc8ebd675a6c893797ef2d546c83dfbb",
    # Debian's own digest (https://cloud.debian.org/images/cloud/trixie/20261123-2671/SHA512SUMS).
    "sha512": ("76488ba3bea2349cc595fedad7748b8ba98d6b36da398eaf2bbbae3db896ba10"
               "17d4ff41cd277926784cef2c1c11145a0d600f9b4afde9b8f174d698db0cda03"),
    "size": 342622208,
}
USER = "haskap"
BOOT_WAIT = 600.0
# Its memory (MB): Gas City's city runs in a scope of 8 GB (its manifest's compute.memory_mb),
# beside the VM's own system and database servers.
MEMORY_MB = 10240
# The VM's own database servers (Debian's PostgreSQL and MariaDB), their users' passwords the
# accounts' keys the gate puts in (test values).
PG_SCRAM_PW = "pgREALscram-0123456789abcdef"
PG_MD5_PW = "pgREALmd5-0123456789abcdefgh"
MY_PW = "myREALnative-0123456789abcdef"
DB_SETUP = (
    "set -e; conf=$(ls /etc/postgresql/*/main/postgresql.conf); "
    "echo \"listen_addresses = '*'\" >> $conf; "
    "hba=$(ls /etc/postgresql/*/main/pg_hba.conf); "
    "echo 'host all hxmd5 0.0.0.0/0 md5' >> $hba; "
    "echo 'host all all 0.0.0.0/0 scram-sha-256' >> $hba; systemctl restart postgresql; "
    f"runuser -u postgres -- psql -c \"CREATE ROLE hx LOGIN PASSWORD '{PG_SCRAM_PW}'\"; "
    "runuser -u postgres -- psql -c \"SET password_encryption='md5'; "
    f"CREATE ROLE hxmd5 LOGIN PASSWORD '{PG_MD5_PW}'\"; "
    "printf '[mysqld]\\nbind-address = 0.0.0.0\\n' > /etc/mysql/mariadb.conf.d/99-hx.cnf; "
    "systemctl restart mariadb; "
    f"mariadb -e \"CREATE USER 'hx'@'%' IDENTIFIED BY '{MY_PW}'; "
    "GRANT ALL ON *.* TO 'hx'@'%'\"")


def _wanted() -> str:
    if os.environ.get("HASKAP_REAL_VM") != "1":
        return "a real VM is booted only with HASKAP_REAL_VM=1"
    if not (os.access("/dev/kvm", os.R_OK | os.W_OK)):
        return "no usable /dev/kvm"
    for tool in ("qemu-system-x86_64", "qemu-img", "genisoimage", "ssh", "ssh-keygen"):
        if shutil.which(tool) is None:
            return f"{tool} is not installed"
    if os.uname().machine != "x86_64":
        return "the pinned image is amd64"
    return ""


pytestmark = pytest.mark.skipif(bool(_wanted()), reason=_wanted() or "-")


# Returns: The pinned image, downloaded into the cache once and kept only when its size, sha256
#   and sha512 are the pinned ones (checked again on every use).
def _image() -> Path:
    cache = Path(os.environ.get("HASKAP_REAL_VM_CACHE") or "/var/tmp/haskap-test-vm")
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / IMAGE["name"]
    if not path.exists():
        part = path.with_suffix(".part")
        subprocess.run(["curl", "-sSfL", "-o", str(part), IMAGE["url"]], check=True,
                       timeout=3600)
        part.rename(path)
    h256, h512 = hashlib.sha256(), hashlib.sha512()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h256.update(chunk)
            h512.update(chunk)
    got = (path.stat().st_size, h256.hexdigest(), h512.hexdigest())
    if got != (IMAGE["size"], IMAGE["sha256"], IMAGE["sha512"]):
        path.unlink()
        raise AssertionError(f"{IMAGE['name']} is not the pinned image: {got}")
    return path


def _die_with_parent() -> None:
    import ctypes

    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, SIGKILL)   # PR_SET_PDEATHSIG


# The machine's transport over ssh to the VM (harness.entries.remote's interface: run one
# command; open one session with tunnels home), recording everything it sends.
class SSHTransport:

    def __init__(self, port: int, key: Path, known: Path) -> None:
        self.port, self.key, self.known = port, key, known
        self.sent: list[bytes] = []

    def _ssh(self, *extra: str) -> list[str]:
        return ["ssh", "-F", "/dev/null", "-p", str(self.port), "-i", str(self.key),
                "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={self.known}",
                "-o", "HostKeyAlias=haskap-test-vm", "-o", "ServerAliveInterval=10",
                "-o", "ForwardAgent=no", "-o", "ForwardX11=no", *extra,
                f"{USER}@127.0.0.1"]

    def run(self, command, *, stdin=None, stdout=None, timeout=remote.COMMAND_TIMEOUT):
        self.sent.append(command.encode())
        if isinstance(stdin, bytes):
            self.sent.append(stdin)
        elif stdin is not None:
            pos = stdin.tell()
            self.sent.append(stdin.read())
            stdin.seek(pos)
        kw = {"input": stdin} if isinstance(stdin, bytes) or stdin is None else {"stdin": stdin}
        outs = {"capture_output": True} if stdout is None else {"stdout": stdout,
                                                                "stderr": subprocess.PIPE}
        return subprocess.run([*self._ssh(), command], timeout=timeout, check=False,
                              **outs, **kw)

    def session(self, command, forwards):
        self.sent.append(command.encode())
        tests = " && ".join(f"[ -S {shlex.quote(there)} ]" for there, _ in forwards) or "true"
        wrapped = (f"i=0; until {tests}; do i=$((i+1)); [ $i -gt 200 ] && exit 7; sleep 0.1; "
                   f"done; {command}")
        rev = [x for there, here in forwards for x in ("-R", f"{there}:{here}")]
        proc = subprocess.Popen(
            [*self._ssh("-o", "StreamLocalBindUnlink=yes", "-o", "ExitOnForwardFailure=yes",
                        *rev), wrapped],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            preexec_fn=_die_with_parent)  # noqa: PLW1509 - the session dies with the test
        sent = self.sent

        class _Tee:
            def __init__(self, inner):
                self.inner = inner

            def write(self, data):
                sent.append(bytes(data))
                return self.inner.write(data)

            def __getattr__(self, name):
                return getattr(self.inner, name)

        proc.stdin = _Tee(proc.stdin)
        return proc

    # Returns: The command's standard output there (for the test's own checks).
    def out(self, command: str) -> str:
        p = subprocess.run([*self._ssh(), command], capture_output=True, text=True,
                           timeout=120, check=False)
        return p.stdout


@pytest.fixture(scope="module")
def vm():
    image = _image()
    work = Path(tempfile.mkdtemp(prefix="hx-vm-", dir="/var/tmp"))
    proc = None
    try:
        for name in ("client", "host"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"hx-{name}",
                            "-f", str(work / name)], check=True)
        host_pub = (work / "host.pub").read_text(encoding="utf-8").strip()
        (work / "known_hosts").write_text(f"haskap-test-vm {host_pub}\n", encoding="utf-8")
        seed = work / "seed"
        seed.mkdir()
        (seed / "meta-data").write_text("instance-id: hx-test-vm\nlocal-hostname: hx-vm\n", encoding="utf-8")
        indent = "\n".join("      " + ln for ln in (work / "host").read_text(encoding="utf-8").splitlines())
        (seed / "user-data").write_text(
            "#cloud-config\n"
            f"users:\n  - name: {USER}\n    shell: /bin/bash\n    lock_passwd: true\n"
            f"    ssh_authorized_keys: [\"{(work / 'client.pub').read_text(encoding="utf-8").strip()}\"]\n"
            "ssh_pwauth: false\ndisable_root: true\n"
            f"ssh_keys:\n  ed25519_private: |\n{indent}\n  ed25519_public: {host_pub}\n"
            "ssh_deletekeys: true\nssh_genkeytypes: []\n"
            "package_update: true\n"
            # (git: Gas City's rigs and worktrees, which the genericcloud image lacks. Not tmux,
            # jq or lsof: Gas City's pinned Debian 13 builds of them run there.)
            "packages: [bubblewrap, nftables, postgresql, postgresql-client, mariadb-server, "
            "mariadb-client, busybox-static, git]\n"
            # Its user's systemd manager stays up between ssh sessions (the memory limit's
            # scope); and the test's VM powers itself off after an hour whatever happens.
            f"runcmd:\n  - [loginctl, enable-linger, {USER}]\n"
            f"  - [sh, -c, {json.dumps(DB_SETUP)}]\n"
            "  - [touch, /var/lib/hx-ready]\n"
            "power_state: {mode: poweroff, delay: '+60', condition: true}\n", encoding="utf-8")
        subprocess.run(["genisoimage", "-quiet", "-output", str(work / "seed.iso"), "-volid",
                        "cidata", "-joliet", "-rock", str(seed / "user-data"),
                        str(seed / "meta-data")], check=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b",
                        str(image), str(work / "disk.qcow2"), "12G"], check=True)
        ports = []
        for _ in range(3):
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                ports.append(s.getsockname()[1])
        port, pg_port, my_port = ports
        proc = subprocess.Popen(
            ["qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-m", str(MEMORY_MB),
             "-smp", "4",
             "-display", "none", "-serial", f"file:{work / 'console.log'}", "-no-reboot",
             "-drive", f"file={work / 'disk.qcow2'},if=virtio,format=qcow2",
             "-drive", f"file={work / 'seed.iso'},if=virtio,format=raw,readonly=on",
             "-netdev", (f"user,id=n0,hostfwd=tcp:127.0.0.1:{port}-:22,"
                         f"hostfwd=tcp:127.0.0.1:{pg_port}-:5432,"
                         f"hostfwd=tcp:127.0.0.1:{my_port}-:3306"),
             "-device", "virtio-net-pci,netdev=n0"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            preexec_fn=_die_with_parent)  # noqa: PLW1509 - the VM dies with the test
        t = SSHTransport(port, work / "client", work / "known_hosts")
        t.db_ports = {5432: pg_port, 3306: my_port}
        deadline = time.monotonic() + BOOT_WAIT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise AssertionError("the VM stopped: "
                                     + (proc.stderr.read() or b"").decode()[-500:])
            if t.out("test -e /var/lib/hx-ready && command -v bwrap && command -v git"
                     ).strip():
                break
            time.sleep(3)
        else:
            raise AssertionError("the VM did not come up: "
                                 + (work / "console.log").read_text(errors="replace", encoding="utf-8")[-2000:])
        t.sent.clear()
        yield t
    finally:
        if proc is not None:
            proc.kill()
            proc.wait(timeout=30)
        shutil.rmtree(work, ignore_errors=True)


# The VM is a machine Haskap's probe accepts for a jail: bubblewrap that works, the same platform,
# the system Python, a user scope for limits.
def test_the_vm_is_a_machine_for_a_jail(vm):
    m = remote.Machine(vm, root=f"/home/{USER}/.cache/haskap-remote")
    facts = m.probe()
    assert facts.get("bwrap_works"), facts
    assert facts.get("scope"), facts
    assert m.problem(remote.Launch(entry_name="probe", spec=None, argv=[], env={},
                                   writable=[], memory_mb=256)) == ""


# An entry that needs the container engine, on the VM: tests/entries/test_remote_entry.py's
# engine check, its machine the VM.
def test_an_entry_that_needs_the_container_engine_runs_on_the_vm(vm, tmp_path, monkeypatch):
    from harness.runtime import container
    from tests.entries import test_remote_entry as tre
    from tests.entries.test_needs_jailed import _bash_layer
    from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    digest = _digest(reg.index)
    monkeypatch.setattr(container, "_urlopen", reg)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "no-images-here")
    w, close = tre._world(tmp_path, monkeypatch, script=tre.ENGINE_CHECK, transport=vm,
                          sandbox={"needs": ["container-engine"], "engine_images": [
                              {"ref": "docker.io/library/haskap-test", "digest": digest,
                               "tag": "1"}]},
                          compute={"local": True, "machine": True, "memory_mb": 512})
    root = str(w["root"])
    try:
        outcome = tre._run(w)
        said = json.loads((w["run"] / "out" / "engine.txt").read_text(encoding="utf-8"))
        kept = vm.out(f"ls {shlex.quote(root)}/container-images/echo-agent").split()
        left = vm.out(f"ls {shlex.quote(root)}/runs").split()
    finally:
        close()
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
    assert outcome.status == "completed", outcome
    assert said["version"] == "1.44" and said["image"] == 200 and said["start"] == 204
    assert said["unpinned"] == 404
    code, out, _ = said["echo"]
    assert code == 0 and out.split() == ["in-a-container", "0"], said
    code, _, err = said["refused"]
    assert code == 126 and "Haskap refused" in err, said
    assert "haskap-entry-exec-" in said["cgroup"][1], said
    # Pulled on the VM by digest through the pull gate home, kept in the entry's store there.
    assert kept == [digest.removeprefix("sha256:")]
    assert left == []
    assert all("/manifests/sha256:" in u or "/blobs/sha256:" in u or u.startswith(reg.realm)
               for u, _h in reg.calls)


# The container daemon on the VM (its pinned Podman shipped, in its own sandbox there): an image
# built and a container run, and that container's port published on 127.0.0.1 reached by the
# jail through the ports socket the daemon's sandbox serves (kubectl reaching kind's API
# server): tests/entries/test_remote_entry.py's ports check, its machine the VM.
def test_the_daemons_published_ports_reach_the_jail_on_the_vm(vm, tmp_path, monkeypatch):
    from harness.entries.broker import DAEMON_PORTS_INSIDE
    from tests.entries import test_remote_entry as tre

    if not tre._daemon_here():
        pytest.skip("the pinned Podman or Docker CLI is not here")
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    w, close = tre._world(tmp_path, monkeypatch, script=tre.PORTS_CHECK, transport=vm,
                          sandbox={"needs": ["container-daemon"]})
    root = str(w["root"])
    try:
        outcome = tre._run(w)
        said = (w["run"] / "out" / "ports.txt").read_text(encoding="utf-8")
    finally:
        close()
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
    assert outcome.status == "completed", (outcome, said)
    assert said.startswith("build 0") and "\nrun 0" in said, said
    assert f"socket {DAEMON_PORTS_INSIDE}\n" in said and "answer b'HTTP/1.1 200" in said, said


# Another machine's programs on the VM: the jail's emulator shipped as a pinned tree and
# registered in a binfmt_misc of the jail's own user namespace there (the VM's Debian 13 kernel):
# tests/entries/test_remote_entry.py's emulation check, its machine the VM.
def test_another_machines_programs_run_through_a_shipped_emulator_on_the_vm(vm, tmp_path,
                                                                           monkeypatch):
    from harness.entries import broker
    from tests.entries import test_remote_entry as tre

    fake = tre._fake_emulator(tmp_path)
    if fake is None:
        pytest.skip("no static C compiler here")
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    monkeypatch.setattr(broker, "_emulators", lambda entry, pack, base: (("aarch64",
                                                                          str(fake)),))
    w, close = tre._world(tmp_path, monkeypatch, script=tre.EMULATE_CHECK, transport=vm)
    root = str(w["root"])
    try:
        assert remote.Machine(vm, root=f"/home/{USER}/.cache/haskap-remote").probe()["binfmt"]
        outcome = tre._run(w)
        said = (w["run"] / "out" / "emulated.txt").read_text(encoding="utf-8")
    finally:
        close()
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
    assert outcome.status == "completed", (outcome, said)
    code, line = said.split("\n", 1)
    assert code == "0" and line.startswith("emulated ["), said
    assert "/trees/" in line.split("] [")[0] and line.strip().endswith(
        "/arm-program] [one] [two]"), said


# Account keys on the VM: an entry's own, then a skill pack's.
@pytest.mark.parametrize("kind", ["own", "pack"])
def test_account_keys_are_put_in_here_for_the_vm(vm, tmp_path, monkeypatch, kind):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from tests.entries import test_remote_entry as tre

    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    svc = tre._key_service(tmp_path, monkeypatch)
    vm.sent.clear()
    if kind == "own":
        w, close = tre._world(tmp_path, monkeypatch, script=tre.KEY_CHECK, transport=vm,
                              accounts=["rowan", "definite"],
                              network={"models": "proxy-only", "search": "none",
                                       "hosts": [tre.SVC]})
        (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(tre.KEY_RUNNER, encoding="utf-8")
    else:
        w, close = tre._world(tmp_path, monkeypatch, transport=vm)
        tre._add_key_pack(w)
    root = str(w["root"])
    try:
        events = []
        args = {"proxy_state": w["state"], "proxy_port": w["port"], "provider": "openai",
                "workspace": w["run"] / "ws", "outputs_dir": w["run"] / "out",
                "scratch": w["run"] / "scratch", "inputs": {"task": w["task"]},
                "connection": "api_key", "model": "gpt-x", "checker": tre._Checker(),
                "broker_path": str(w["ptmp"] / broker.SOCKET_NAME), "tmp": w["ptmp"],
                "base": w["co"], "machine": "m1", "on_event": events.append}
        outcome = (entry_run.run_entry("echo-agent", "run", **args) if kind == "own"
                   else entry_run.run_entry("key-pack", "use", **args))
        said = json.loads((w["run"] / "out" / "keys.json").read_text(encoding="utf-8"))
        # Nothing on the VM's disk holds either key (its whole Haskap folder, and /tmp).
        found = vm.out(f"grep -rlaF -e {shlex.quote(tre.KEY)} -e {shlex.quote(tre.OTHER_KEY)} "
                       f"{shlex.quote(root)} /tmp /home/{USER} 2>/dev/null; true")
    finally:
        close()
        svc.close()
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
    tre._assert_stood_in(w, svc, events, said, outcome)
    assert found.strip() == "", found
    # The run really was on the VM: its jail's kernel is the VM's.
    assert said["env"].get("HOME") == str(w["run"] / "scratch")



# The jail's program for the database accounts: the VM's own psql and mariadb clients, with
# what its adapter gave it (the accounts' variables: the password a placeholder there).
DB_CHECK = r"""
import json, os, subprocess
def run(argv):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=90)
    return [p.returncode, p.stdout.strip(), p.stderr.strip()[-400:]]
said = {"env": dict(os.environ),
        "pg": run(["psql", "-tAc", "select current_user"]),
        "my": run(["mariadb", "-h", os.environ["MYSQL_HOST"], "-u", os.environ["MYSQL_USER"],
                   "-N", "-e", "select current_user()"])}
open(os.path.join(os.environ["OUT"], "keys.json"), "w").write(json.dumps(said))
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# DB\n")
"""


# MySQL 8.4's official image, by digest (docker pull mysql:8.4, 2026-11-27).
MYSQL8 = "mysql@sha256:8c233bad33d520a7aae1c1e619c3a9775f4a1ba2d463d692fada04ec7f40be00"


# Starts MySQL 8.4 (its default caching_sha2_password) in Docker on this computer, its user
# "hx" with MY_PW. Yields: its port here. Skips when Docker or the image is not here.
@contextlib.contextmanager
def _mysql8():
    if shutil.which("docker") is None or subprocess.run(
            ["docker", "image", "inspect", MYSQL8], capture_output=True,
            check=False).returncode != 0:
        pytest.skip(f"Docker's {MYSQL8} is not here (docker pull mysql:8.4)")
    cid = subprocess.run(
        ["docker", "run", "-d", "--rm", "-e", "MYSQL_RANDOM_ROOT_PASSWORD=1", "-e",
         "MYSQL_USER=hx", "-e", f"MYSQL_PASSWORD={MY_PW}", "-p", "127.0.0.1::3306",
         MYSQL8], capture_output=True, text=True, check=True).stdout.strip()
    try:
        port = int(subprocess.run(["docker", "port", cid, "3306/tcp"], capture_output=True,
                                  text=True, check=True).stdout.split(":")[-1])
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            logs = subprocess.run(["docker", "logs", cid], capture_output=True, text=True,
                                  check=False)
            if (logs.stdout + logs.stderr).count("ready for connections") >= 2:
                break
            time.sleep(2)
        yield port
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)


# The VM's PostgreSQL (a SCRAM-SHA-256 user; an MD5 one, refused over its unchecked TLS) and
# MariaDB (mysql_native_password), or MySQL 8.4 (caching_sha2_password's full authentication,
# refused over its unchecked TLS), reached by the VM's own clients in the entry's jail there,
# the passwords put in here.
@pytest.mark.parametrize("pg_user,my_server", [("hx", "mariadb"), ("hxmd5", "mariadb"),
                                               ("hx", "mysql8")])
def test_database_passwords_are_given_to_the_servers_here(vm, tmp_path, monkeypatch, pg_user,
                                                          my_server):
    from harness.entries import accounts, way_out
    from tests.entries import test_remote_entry as tre

    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    stack = contextlib.ExitStack()
    ports = dict(vm.db_ports)
    if my_server == "mysql8":
        ports[3306] = ("127.0.0.1", stack.enter_context(_mysql8()))
    else:
        ports[3306] = ("127.0.0.1", ports[3306])
    ports[5432] = ("127.0.0.1", ports[5432])
    pg_pw = PG_SCRAM_PW if pg_user == "hx" else PG_MD5_PW
    saved = {"postgres": {"PGHOST": "db.test", "PGPORT": "5432", "PGDATABASE": "postgres",
                          "PGUSER": pg_user, "PGPASSWORD": pg_pw},
             "mysql": {"MYSQL_HOST": "db.test", "MYSQL_TCP_PORT": "3306", "MYSQL_USER": "hx",
                       "MYSQL_PWD": MY_PW}}
    monkeypatch.setattr(accounts, "_read", lambda: json.loads(json.dumps(saved)))
    # The way out here reaches the VM's servers for db.test (its forwarded ports).
    monkeypatch.setattr(way_out, "service_addresses",
                        lambda name, local: (((socket.AF_INET, ("10.255.0.1", 0)),), ""))

    class Gate(way_out.HostsGate):
        def _service_open(self, conn, host, port, rest):
            up = socket.create_connection(ports[port], timeout=20)
            self._note(f"{host}:{port}", True)
            self._tunnel(conn, up, rest, b"HTTP/1.1 200 Connection established\r\n\r\n")

    monkeypatch.setattr(way_out, "HostsGate", Gate)
    vm.sent.clear()
    w, close = tre._world(tmp_path, monkeypatch, script=DB_CHECK, transport=vm,
                          accounts=["postgres", "mysql"],
                          network={"models": "proxy-only", "search": "none",
                                   "account_ports": {"PGHOST": [5432], "MYSQL_HOST": [3306]}})
    (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(tre.KEY_RUNNER, encoding="utf-8")
    root = str(w["root"])
    try:
        events = []
        outcome = tre._run(w, on_event=events.append)
        assert outcome.status == "completed", (outcome.detail, [e for e in events
                                                         if e.get("event") != "adapter_signal"])
        said = json.loads((w["run"] / "out" / "keys.json").read_text(encoding="utf-8"))
        found = vm.out(f"grep -rlaF -e {shlex.quote(pg_pw)} -e {shlex.quote(MY_PW)} "
                       f"{shlex.quote(root)} /tmp /home/{USER} 2>/dev/null; true")
    finally:
        close()
        stack.close()
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
    assert outcome.status == "completed", outcome
    # Each server took its real password, from here; except PostgreSQL asking for it as MD5:
    # the VM's server has a self-signed certificate, which cannot be checked for its name, and
    # there Haskap gives SCRAM only (harness.entries.key_wire), so it does not log in, and says
    # why.
    if pg_user == "hxmd5":
        assert said["pg"][0] != 0 and "Haskap did not log in" in said["pg"][2], said["pg"]
        assert "as MD5" in said["pg"][2] and "could not be checked" in said["pg"][2]
    else:
        assert said["pg"][:2] == [0, pg_user], said["pg"]
    if my_server == "mysql8":
        # A new MySQL 8.4 asks for caching_sha2_password's full authentication (its cache is
        # empty), the password itself, which Haskap gives only over TLS checked for the host's
        # name; its certificate is self-signed, so it does not log in, and says why.
        assert said["my"][0] != 0 and "Haskap did not log in" in said["my"][2], said["my"]
        assert "full authentication" in said["my"][2]
    else:
        assert said["my"][0] == 0 and said["my"][1].startswith("hx@"), said["my"]
    # The jail there held placeholders, and nothing sent there or left there holds a password.
    assert said["env"]["PGPASSWORD"] != pg_pw and said["env"]["MYSQL_PWD"] != MY_PW
    blob = json.dumps(said)
    assert pg_pw not in blob and MY_PW not in blob
    sent = b"".join(vm.sent)
    assert pg_pw.encode() not in sent and MY_PW.encode() not in sent
    assert found.strip() == "", found
    used = {(e["host"], e["method"]) for e in events if e.get("control") == "account_key"}
    withheld = {(e["host"], e["method"]) for e in events if e.get("control") == "wire_withheld"}
    assert (("db.test", "MYSQL") in (withheld if my_server == "mysql8" else used)), events
    if pg_user == "hxmd5":
        assert ("db.test", "POSTGRES") in withheld and ("db.test", "POSTGRES") not in used
    else:
        assert ("db.test", "POSTGRES") in used and ("db.test", "POSTGRES") not in withheld


# An engine container on the VM, in a run whose jail holds an account's placeholder: its TLS
# clients are pointed at the run's authority too (its way out is the same KeyGate).
def test_the_engines_containers_on_the_vm_trust_the_runs_authority(vm, tmp_path, monkeypatch):
    from harness.runtime import container
    from tests.entries import test_remote_entry as tre
    from tests.entries.test_needs_jailed import _bash_layer
    from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    svc = tre._key_service(tmp_path, monkeypatch)
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    digest = _digest(reg.index)
    monkeypatch.setattr(container, "_urlopen", reg)
    script = tre.ENGINE_CHECK.replace(
        'said["removed"] =',
        'said["ca"] = run(cid, ["/usr/bin/bash", "-c", '
        '"echo $SSL_CERT_FILE; n=0; while read -r l; do [[ $l == *BEGIN\\\\ CERTIFICATE* ]] '
        '&& n=$((n+1)); done < $SSL_CERT_FILE; echo $n"])\n'
        'said["removed"] =')
    w, close = tre._world(tmp_path, monkeypatch, script=script, transport=vm,
                          accounts=["rowan"],
                          network={"models": "proxy-only", "search": "none", "hosts": [tre.SVC]},
                          sandbox={"needs": ["container-engine"], "engine_images": [
                              {"ref": "docker.io/library/haskap-test", "digest": digest,
                               "tag": "1"}]},
                          compute={"local": True, "machine": True, "memory_mb": 512})
    root = str(w["root"])
    try:
        outcome = tre._run(w)
        said = json.loads((w["run"] / "out" / "engine.txt").read_text(encoding="utf-8"))
    finally:
        close()
        svc.close()
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
    from harness.entries import intercept

    assert outcome.status == "completed", outcome
    code, out, _ = said["ca"]
    assert len(out.split()) == 2, said["ca"]
    path, count = out.split()
    assert code == 0 and path == f"{intercept.KEYS_CA_INSIDE}/{intercept.BUNDLE}", said["ca"]
    assert int(count) >= 1


# Claude Code's sign-in on this computer, stood in for (the plan's own client re-hosts the
# run's grant here; its sign-in never goes to the VM).
@pytest.fixture
def claude_plan(monkeypatch, tmp_path):
    from harness.entries import install, registry
    from harness.subscription import claude_code as cc

    cc_entry = registry.get("claude-code")
    if cc_entry is None or install.installed(cc_entry) is None:
        pytest.skip("Claude Code is not installed here")
    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "config_dir", lambda *a, **k: signin)
    return signin


# Gas City on the VM on the Claude plan: tests/entries/test_gascity_adapter.py's machine test
# (there through LocalTransport), its machine the VM over ssh. Gas City and OpenCode shipped
# there, a real city started in its jail there (its scope of 8 GB; the VM's git, Gas City's
# pinned tmux, jq and lsof), a polecat's pane the real pinned OpenCode terminal Gas City started through Haskap's
# wrapper, re-hosted on the plan: its "!" lines checked home through the tunnel (the risky one
# refused), gc reachable there; the run's grant re-hosted, the plan's sign-in never sent there.
# Its folder on the VM is removed afterwards.
def test_a_gas_city_runs_on_the_claude_plan_on_the_vm(vm, tmp_path, claude_plan, monkeypatch):
    from tests.entries import test_gascity_adapter as tg

    if not tg._ready("opencode"):
        pytest.skip("Gas City or OpenCode is not installed here, or no sandbox")
    root = f"/home/{USER}/.cache/haskap-remote-gascity"
    spool = Path(tempfile.mkdtemp(prefix="hxgcvm-spool-", dir="/var/tmp"))
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    monkeypatch.setattr(remote, "spool_dir", lambda: str(spool))
    # (Its run's machine "m1" is the VM: the transport test_gascity_adapter gives it.)
    monkeypatch.setattr(remote, "LocalTransport", lambda: vm)
    gc_line = "command -v gc >/dev/null && printf 'HASKAP_%s' GCOK"
    steps = [["sleep", 20], ["idle", 300], ["shot", "start"],
             ["retype", "!printf 'HASKAP_%s' OK42", "HASKAP_OK42", 6],
             ["retype", f"!{gc_line}", "HASKAP_GCOK", 6],
             ["retype", f"!{tg.RISKY}; touch ran-by-agent", "safetycheck", 4],
             ["shot", "end"]]
    vm.sent.clear()
    try:
        _outcome, checker, ctx, said = tg._terminal_run(
            tmp_path, "opencode", steps, model=tg.MODELS["claude_sub"], provider="claude-code",
            connection="claude_sub", machine_root=Path(root), named=False)
        left = vm.out(f"ls -A {shlex.quote(root)}/runs 2>/dev/null").split()
    finally:
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
        shutil.rmtree(spool, ignore_errors=True)
    assert ctx.compute == "machine"
    # It ran on the VM: what was sent there names its folder there. Its tmux, jq and lsof were
    # its own pinned Debian 13 builds: the VM has neither tmux nor jq (its image has lsof).
    assert any(root.encode() in x for x in vm.sent)
    assert vm.out("for t in tmux jq; do command -v $t; done; echo end").split() == ["end"]
    panes = said["panes"][-3:]
    assert said["seen"].get("HASKAP_OK42"), panes
    assert said["seen"].get("HASKAP_GCOK"), panes
    assert not any(tmp_path.rglob("ran-by-agent"))
    got = [(x["action"].get("command") or "", x["decision"]) for x in checker.records]
    assert {d for c, d in got if "printf 'HASKAP_%s' OK42" in c} == {"allow"}, got
    assert {d for c, d in got if f"{tg.RISKY}; touch ran-by-agent" in c} == {"block"}, got
    grants = list(checker.proxy_state._grants.values())
    assert grants and all(g.rehost == "claude_sub" for g in grants if g.entry_id == "gascity")
    # Nothing of the run was left there.
    assert left == [], left


# Claude Code on the VM on the Claude plan: tests/entries/test_claude_code_machine.py's machine
# run, its machine the VM over ssh. The pinned Claude Code shipped there and run in its jail
# there, its requests through the tunnel to Haskap's proxy here, which relays each, in its own
# shape, with the plan's sign-in on this computer (stood in for) to a stand-in for Anthropic: it
# writes a file with its own tool, brought back here; nothing of the sign-in sent to the VM.
def test_claude_code_runs_on_the_claude_plan_on_the_vm(vm, tmp_path, monkeypatch):
    from harness.entries import install, registry
    from harness.runtime import proxy
    from tests.entries import test_claude_code_machine as tcm

    entry = registry.get("claude-code")
    if entry is None or install.installed(entry) is None:
        pytest.skip("Claude Code is not installed here")
    import threading
    from http.server import ThreadingHTTPServer

    srv = ThreadingHTTPServer(("127.0.0.1", 0), tcm.Anthropic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tcm.Anthropic.seen = []
    monkeypatch.setitem(proxy.UPSTREAM, "claude-code", f"http://127.0.0.1:{srv.server_address[1]}")
    root = f"/home/{USER}/.cache/haskap-remote-claude-code"
    spool = Path(tempfile.mkdtemp(prefix="hxccvm-spool-", dir="/var/tmp"))
    monkeypatch.setattr(remote, "spool_dir", lambda: str(spool))
    vm.sent.clear()
    try:
        got = tcm.run_on_machine(tmp_path, monkeypatch, vm, root)
        left = vm.out(f"ls -A {shlex.quote(root)}/runs 2>/dev/null").split()
    finally:
        srv.shutdown()
        with contextlib.suppress(Exception):
            vm.out(f"rm -rf {shlex.quote(root)}")
        shutil.rmtree(spool, ignore_errors=True)
    # It ran on the VM: what was sent there names its folder there.
    assert any(root.encode() in x for x in vm.sent)
    tcm.check_machine_run(got, b"".join(vm.sent))
    assert left == [], left
