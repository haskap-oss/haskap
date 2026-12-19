# tests/machines/test_real_snippet_machine.py
# Purpose: A new machine without Incus made from Haskap's cloud-init snippet, for real, as a
#   person makes one: `harness machines new --without-incus` prints the snippet (the person's
#   SSH agent here a throwaway one holding a key made for this test); a local Debian 13 VM (the
#   pinned genericcloud image the real-VM tests keep, booted by QEMU with KVM, an overlay disk)
#   gets it as its user-data on its first boot, which runs prepare_ssh.sh; the person logs in
#   once to accept its host key (here: ssh-keyscan over the loopback port, checked against the
#   fingerprints cloud-init printed on the VM's console); `harness machines add
#   haskap-steps@127.0.0.1 --port P --without-incus --prepared` adds it (nothing installed from
#   here), and a catalog entry runs on it as a step placed there (harness.machines.placement ->
#   ssh_machine.run: the step user's bubblewrap jail, its memory scope's peak read); then
#   `harness machines remove`. HOME is a throwaway folder for every command (the person's own
#   ~/.ssh is never read or written). Opt-in (HASKAP_REAL_VM=1); needs /dev/kvm,
#   qemu-system-x86_64, qemu-img, genisoimage, ssh, ssh-agent and ssh-keyscan. The VM is killed
#   when the module ends (and with the test process), its disk under /var/tmp removed.
# Used by: pytest (scripts/run_tests.py collects it; skipped unless opted in).

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests.machines import test_real_ssh_steps as steps
from tests.machines.test_real_vm import _die_with_parent, _image

BOOT_WAIT = 900.0


def _wanted() -> str:
    if os.environ.get("HASKAP_REAL_VM") != "1":
        return "a real VM is booted only with HASKAP_REAL_VM=1"
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "no usable /dev/kvm"
    for tool in ("qemu-system-x86_64", "qemu-img", "genisoimage", "ssh", "ssh-keygen",
                 "ssh-agent", "ssh-add", "ssh-keyscan"):
        if shutil.which(tool) is None:
            return f"{tool} is not installed"
    if os.uname().machine != "x86_64":
        return "the pinned image is amd64"
    return ""


pytestmark = pytest.mark.skipif(bool(_wanted()), reason=_wanted() or "-")


# Returns: `harness ...`'s CompletedProcess, run as the person runs it, with ``env``.
def _harness(env: dict, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    code = "import sys; from harness.cli import main; sys.exit(main(sys.argv[1:]))"
    return subprocess.run([sys.executable, "-c", code, *args], env=env, capture_output=True,
                          text=True, timeout=timeout, check=False)


# Returns: The SHA256 fingerprints cloud-init printed on the console for the VM's host keys.
def _console_prints(console: Path) -> set[str]:
    if not console.exists():
        return set()
    text = console.read_text(errors="replace", encoding="utf-8")
    block = text.split("BEGIN SSH HOST KEY FINGERPRINTS", 1)[-1].split(
        "END SSH HOST KEY FINGERPRINTS", 1)[0]
    return set(re.findall(r"SHA256:[A-Za-z0-9+/]{43}", block))


# The VM made from the snippet, with the throwaway HOME and agent the commands run with.
@pytest.fixture(scope="module")
def snippet_vm():
    image = _image()
    work = Path(tempfile.mkdtemp(prefix="hx-snip-", dir="/var/tmp"))
    home = work / "home"
    (home / ".ssh").mkdir(parents=True, mode=0o700)
    agent = proc = None
    try:
        out = subprocess.run(["ssh-agent", "-s", "-a", str(work / "agent.sock")],
                             capture_output=True, text=True, check=True).stdout
        agent = int(re.search(r"SSH_AGENT_PID=(\d+)", out).group(1))
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "hx-person",
                        "-f", str(home / ".ssh" / "id_ed25519")], check=True)
        env = {**os.environ, "HOME": str(home), "SSH_AUTH_SOCK": str(work / "agent.sock")}
        subprocess.run(["ssh-add", "-q", str(home / ".ssh" / "id_ed25519")], env=env,
                       check=True)
        made = _harness(env, "machines", "new", "--without-incus", "--name", "snippet-test")
        assert made.returncode == 0, made.stderr
        assert "--without-incus --prepared" in made.stderr
        seed = work / "seed"
        seed.mkdir()
        (seed / "user-data").write_text(made.stdout, encoding="utf-8")
        (seed / "meta-data").write_text("instance-id: hx-snippet\nlocal-hostname: hx-snip\n", encoding="utf-8")
        subprocess.run(["genisoimage", "-quiet", "-output", str(work / "seed.iso"), "-volid",
                        "cidata", "-joliet", "-rock", str(seed / "user-data"),
                        str(seed / "meta-data")], check=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b",
                        str(image), str(work / "disk.qcow2"), "8G"], check=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen(
            ["qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-m", "2048", "-smp", "2",
             "-display", "none", "-serial", f"file:{work / 'console.log'}", "-no-reboot",
             "-drive", f"file={work / 'disk.qcow2'},if=virtio,format=qcow2",
             "-drive", f"file={work / 'seed.iso'},if=virtio,format=raw,readonly=on",
             "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{port}-:22",
             "-device", "virtio-net-pci,netdev=n0"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            preexec_fn=_die_with_parent)  # noqa: PLW1509 - the VM dies with the test
        # The person's first login: the host key accepted once it is the one the console shows.
        known = home / ".ssh" / "known_hosts"
        login = ["ssh", "-F", "/dev/null", "-p", str(port), "-o", "BatchMode=yes",
                 "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known}",
                 "-o", "ConnectTimeout=5", "haskap-steps@127.0.0.1"]
        began = time.monotonic()
        while True:
            if proc.poll() is not None:
                raise AssertionError("the VM stopped: "
                                     + (proc.stderr.read() or b"").decode()[-500:])
            if time.monotonic() - began > BOOT_WAIT:
                raise AssertionError("the VM's first boot did not finish: " + (
                    work / "console.log").read_text(errors="replace", encoding="utf-8")[-3000:])
            prints = _console_prints(work / "console.log")
            if prints and not known.exists():
                scan = subprocess.run(["ssh-keyscan", "-p", str(port), "-t", "ed25519",
                                       "127.0.0.1"], capture_output=True, text=True,
                                      check=False).stdout
                got = subprocess.run(["ssh-keygen", "-l", "-f", "-"], input=scan,
                                     capture_output=True, text=True, check=False).stdout
                fp = (re.findall(r"SHA256:[A-Za-z0-9+/]{43}", got) or [""])[0]
                if fp:
                    assert fp in prints, (fp, prints)
                    known.write_text(scan, encoding="utf-8")
            if known.exists() and subprocess.run(
                    [*login, "test -e /etc/ssh/haskap/haskap-steps && command -v bwrap"],
                    env=env, capture_output=True, timeout=60, check=False).returncode == 0:
                break
            time.sleep(5)
        print(f"first boot from the snippet: {time.monotonic() - began:.0f} s")
        yield {"env": env, "port": port, "work": work, "home": home}
    finally:
        if proc is not None:
            proc.kill()
            proc.wait(timeout=30)
        if agent:
            with contextlib.suppress(OSError):
                os.kill(agent, signal.SIGTERM)
        shutil.rmtree(work, ignore_errors=True)


def test_a_machine_made_from_the_snippet_is_added_and_takes_a_step(snippet_vm, tmp_path,
                                                                     monkeypatch):
    from harness.machines import registry

    # The commands' environment now (this test's own Haskap settings), the person's HOME and
    # agent.
    port = snippet_vm["port"]
    env = {**os.environ, "HOME": snippet_vm["env"]["HOME"],
           "SSH_AUTH_SOCK": snippet_vm["env"]["SSH_AUTH_SOCK"]}
    # Its user logs in with the person's key alone: no sudo, no group but its own.
    added = None
    for _ in range(30):
        added = _harness(env, "machines", "add", "haskap-steps@127.0.0.1", "--port", str(port),
                         "--without-incus", "--prepared", "--name", "snippet-test")
        if added.returncode == 0:
            break
        time.sleep(10)
    assert added.returncode == 0, added.stderr
    listed = _harness(env, "machines", "list")
    print(added.stdout, listed.stdout)
    mid = added.stdout.split(":", 1)[0].strip()
    assert f"{mid}: snippet-test (haskap-steps@127.0.0.1, without Incus) -- ready" in listed.stdout
    checked = _harness(env, "machines", "check", mid)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    # A step placed there, this process the person's (their HOME and agent).
    monkeypatch.setenv("HOME", env["HOME"])
    monkeypatch.setenv("SSH_AUTH_SOCK", env["SSH_AUTH_SOCK"])
    m = registry.get(mid)
    assert m["kind"] == "ssh" and m["facts"]["sandbox"] == {"bwrap": True, "memory_limit": True}
    outcome, events = steps._step(tmp_path, monkeypatch, memory_mb=256,
                                  spec="gpt-x hold=100 keep=2", machine=mid)
    print("a step on it:", outcome.status, steps._memory(events))
    assert outcome.status == "completed", outcome
    assert 100 <= steps._memory(events)["peak_mb"] < 256
    removed = _harness(env, "machines", "remove", mid)
    assert removed.returncode == 0, removed.stderr
    assert "removed" in removed.stdout
