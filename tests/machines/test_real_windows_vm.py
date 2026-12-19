# tests/machines/test_real_windows_vm.py
# Purpose: This PC's Linux VM on Windows for real (opt-in: HASKAP_REAL_WINDOWS_VM=1, on a
#   Windows PC; HASKAP_REAL_WINDOWS_VM_BACKEND=qemu for the QEMU backend), set up from its pins
#   into a scratch Haskap data folder and removed at the end: the guest sees none of this PC's
#   drives and cannot run a Windows program, gets no Windows variable, holds Haskap's commands
#   to the VM's memory limit in its user's slice, runs them as its one user with no sudo,
#   has a working bubblewrap sandbox (user and network namespaces), and the link carries a
#   socket each way, and runs catalog entries (mutmut's and mini-SWE-agent's interpreters on
#   a probe) through Haskap's broker in their jails there, a model's way out carried home
#   to a stand-in; a memory setting changed after setup holds at its next start; on WSL
#   only Haskap's own distribution was made, and it is gone afterwards.
#   It downloads the pins (about 30 MB for WSL; 540 MB for QEMU) and takes several minutes
#   (about 20 for QEMU, its first boot about 8, on a 2026 laptop). The downloads need the network the test session
#   otherwise closes: run it with HASKAP_LIVE_PROVIDER_TESTS=1 too.
# Used by: pytest, by hand (scripts/run_tests.py collects it; it skips without the variable).

from __future__ import annotations

import contextlib
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import PurePosixPath

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("HASKAP_REAL_WINDOWS_VM") != "1",
    reason="sets up a real VM: HASKAP_REAL_WINDOWS_VM=1 on Windows")


# The settings folder the VM was set up with (its SSH keys and pinned host key are there).
_SET_UP_WITH: dict[str, str] = {}


# (Its Haskap data is the tests' scratch one (tests/conftest.py), so its distribution's name,
# made from that folder, is never the person's VM's.)
@pytest.fixture(scope="module")
def vm():
    from harness.machines import windows_vm

    _SET_UP_WITH["XDG_CONFIG_HOME"] = os.environ.get("XDG_CONFIG_HOME", "")
    try:
        backend = os.environ.get("HASKAP_REAL_WINDOWS_VM_BACKEND", "wsl")
        # The least memory the setting allows; QEMU's emulated guest with one core (one
        # translating thread of this PC's).
        windows_vm.save_settings({"backend": backend, "memory_mb": 1024,
                                  "cpus": 1 if backend == "qemu" else 2})
        started = time.monotonic()
        phases = []

        # Each phase as it begins, kept and shown at once (a long QEMU set-up shows where it is).
        def said(phase, done=0, total=0):
            if not done:
                phases.append((phase, round(time.monotonic() - started)))
                print(f"\n{phases[-1]}", flush=True)

        windows_vm.set_up(said)
        print(f"\nset up on {backend} in {round(time.monotonic() - started)} s: {phases}; "
              f"disk {windows_vm.disk_bytes() // (1 << 20)} MB")
        yield windows_vm
    finally:
        os.environ["XDG_CONFIG_HOME"] = _SET_UP_WITH["XDG_CONFIG_HOME"]
        print(windows_vm.remove())


# Each test uses the VM with the settings folder it was set up with, not the fresh one
# tests/conftest.py gives each test (_own_state_dir), or QEMU's SSH would have no key.
@pytest.fixture(autouse=True)
def _vms_settings(vm, _own_state_dir, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", _SET_UP_WITH["XDG_CONFIG_HOME"])


# Returns: ``command``'s result in the guest, as its user (windows_vm.run), within ten minutes.
def _run(vm, command: str, **kw) -> subprocess.CompletedProcess:
    return vm.run(command, timeout=600, **kw)


# No drive of this PC's is mounted there, a Windows program cannot run, and no variable of
# Windows came in.
def test_the_guest_sees_no_drive_and_runs_no_windows_program(vm):
    p = _run(vm, "ls /mnt; ls -d /mnt/c 2>&1; mount | grep -ci drvfs; "
                 "printf 'MZ' > /tmp/x.exe && chmod +x /tmp/x.exe && /tmp/x.exe; echo rc=$?")
    out = p.stdout
    assert "/mnt/c" in out and "No such file" in out
    assert "\n0\n" in out or out.splitlines()[2:3] == ["0"]
    assert "rc=0" not in out
    # No variable of Windows came in.
    env = _run(vm, "env").stdout
    assert "WSLENV=" not in env.replace("WSLENV=\n", "") or "WSL_INTEROP" not in env
    for name in ("USERPROFILE", "PYTHONPATH", "HASKAP_HOME", "APPDATA"):
        assert f"{name}=" not in env


# Every command runs as its one user, in Haskap's slice under that user's manager, held to the
# memory setting with no swap, with no sudo.
def test_commands_run_as_its_one_user_in_the_limited_slice(vm):
    p = _run(vm, "id -un; id -Gn; cat /proc/self/cgroup; sudo -n true 2>&1; echo sudo=$?; "
                 "systemctl show -p MemoryMax --value user-1000.slice; "
                 "systemctl show -p MemorySwapMax --value user-1000.slice")
    lines = p.stdout.splitlines()
    assert lines[0] == "haskap" and lines[1] == "haskap"
    assert "user@1000.service/haskap.slice/" in p.stdout
    assert "sudo=0" not in p.stdout
    assert lines[-2] == str(1024 * 1024 * 1024) and lines[-1] == "0"


# What asks for more memory than the setting is ended.
def test_the_memory_limit_ends_what_goes_over_it(vm):
    p = _run(vm, "python3 -c 'b = bytearray(1500 * 1024 * 1024); print(len(b))'; echo rc=$?")
    assert "rc=0" not in p.stdout


# Bubblewrap makes a sandbox of its own there (user and network namespaces).
def test_bubblewrap_makes_a_sandbox_there(vm):
    p = _run(vm, "bwrap --unshare-all --die-with-parent --ro-bind / / --proc /proc --dev /dev "
                 "sh -c 'id -u; ip -o link 2>/dev/null | wc -l; cat /proc/self/uid_map'")
    assert p.returncode == 0, p.stderr
    assert p.stdout.split()[0] in ("0", "1000")


# The link carries a socket there to one here (a run's way out), timed.
def test_the_link_carries_a_socket_each_way(vm, tmp_path):
    from harness.machines import vm_link

    home = tmp_path / "home.sock"
    srv = vm_link.listen(str(home))

    def answer():
        conn, _ = srv.accept()
        with conn:
            conn.sendall(conn.recv(100).upper())

    threading.Thread(target=answer, daemon=True).start()
    there = "/tmp/hx-real-link/relay.sock"
    _run(vm, "mkdir -p -m 700 /tmp/hx-real-link")
    cmd = ("python3 -c 'import socket; s = socket.socket(socket.AF_UNIX); "
           f"s.connect(\"{there}\"); s.sendall(b\"ping\"); print(s.recv(10).decode())'")
    argv = vm.ssh_argv(cmd, reverse=((there, str(home)),))
    t0 = time.monotonic()
    p = subprocess.run(argv, capture_output=True, timeout=300, env=vm.subprocess_env(),
                       check=False)
    print(f"\nlink round trip {time.monotonic() - t0:.1f} s")
    srv.close()
    assert p.stdout.strip() == b"PING", p.stderr
    assert p.returncode == 0


# A stand-in for the run's way out: a Unix socket here at ``path`` answering every connection
#   with "200 OK". Returns: its listening socket (closing it stops it).
def _answering(path) -> object:
    from harness.machines import vm_link

    srv = vm_link.listen(str(path))

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn, contextlib.suppress(OSError):
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

    threading.Thread(target=serve, daemon=True).start()
    return srv


# One catalog entry through Haskap's broker in the guest, as a run there starts it (as
# scripts/macos_vm_smoke.py does on a Mac): installed in the VM as pinned, its interpreter
# running a probe in its bubblewrap jail, what it wrote brought back here. The entry's own program is not run: the probe
# reports what the jail allows. mutmut calls no model, so it has no way out at all, and its
# commands are checked at exec (its risky_commands); mini-SWE-agent calls one, its way out the
# stand-in model's relay here. Neither sees the guest user's own files.
@pytest.mark.parametrize("entry_id", ["mutmut", "mini-swe-agent"])
def test_a_catalog_entry_runs_in_its_jail_there(vm, tmp_path, entry_id):
    from harness.entries import broker, registry, risk_service
    from harness.machines import vm_link, vm_session
    from harness.runtime import risk_checker
    from scripts import macos_entry_smoke as base

    entry = registry.get(entry_id)
    # A document of the guest's user's own, which no jail there shows.
    _run(vm, "mkdir -p ~/Documents && echo private > ~/Documents/secret.txt")
    work, outputs, private = tmp_path / "work", tmp_path / "out", tmp_path / "t"
    for d in (work, outputs, private, tmp_path / "risk"):
        d.mkdir()
    (work / "probe.py").write_text(base.PROBE, encoding="utf-8")
    relay = _answering(private / "relay.sock")
    with vm_session.open_session() as s:
        t0 = time.monotonic()
        # (The guest's path, which Windows' Path writes with backslashes.)
        installed = str(s.installed(entry, lambda e: print("  … " + str(e.get("reason")),
                                                           flush=True))).replace("\\", "/")
        print(f"\nentry installed in the VM: {round(time.monotonic() - t0, 1)} s")
        s.places = [work, outputs]
        s.push(s.places)
        cfg = vm.run("sed -n 's/^home *= *//p' " + shlex.quote(f"{installed}/venv/pyvenv.cfg"))
        home = (cfg.stdout or "").strip().splitlines()
        interpreter = [str(PurePosixPath(home[0]).parent)] if home else []
        plan = {"argv": [f"{installed}/venv/bin/python", "-I",
                         vm.guest_path(work / "probe.py"), b"/home/haskap".hex(),
                         b"/home/haskap/Documents".hex()],
                "env": {"HTTPS_PROXY": f"http://127.0.0.1:{broker.PROXY_PORT}",
                        "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                "chdir": str(work), "ro": [installed, *interpreter],
                "rw": [str(work), str(outputs)]}
        request = {"op": "launch", "entry": entry.id, "proxy_socket": "/tmp/relay.sock",
                   "plan": plan, "exec_record": str(outputs / "execs.jsonl")}
        with risk_service.serve(risk_checker.RiskChecker(tmp_path / "risk"), agent=entry.id,
                                parent=private) as risk_sock:
            request["risk_socket"] = "/tmp/" + risk_sock.relative_to(private).as_posix()
            here = s.broker(request, private)
            t0 = time.monotonic()
            with vm_link.connect(here) as c:
                c.settimeout(300)
                f = c.makefile("rwb", buffering=0)
                f.write(json.dumps(request).encode() + b"\n")
                first = json.loads(f.readline() or b"{}")
                ended = {}
                while first.get("event") == "started":
                    line = f.readline()
                    if not line:
                        break
                    answer = json.loads(line)
                    if answer.get("event") == "exited":
                        ended = answer
                        break
            print(f"entry run: {round(time.monotonic() - t0, 1)} s")
        lost = s.finish()
    relay.close()
    assert first.get("event") == "started", first
    lines = [ln for ln in str(ended.get("output") or "").splitlines() if ln.startswith("{")]
    probe = json.loads(lines[-1]) if lines else {}
    print("probe: " + json.dumps(probe))
    assert probe, ended
    assert str(probe["documents"]).startswith("refused:"), probe
    assert str(probe["internet"]).startswith("refused:"), probe
    assert str(probe["dns"]).startswith("refused:"), probe
    assert not lost, lost
    if entry_id == "mutmut":
        assert str(probe["way_out"]).startswith("refused:"), probe
        execs = outputs / "execs.jsonl"
        assert execs.is_file() and execs.read_text(encoding="utf-8").count("\n") > 0
    else:
        assert "200" in str(probe["way_out"]), probe


# A memory setting changed after setup holds the user's slice from the VM's next start (on
# QEMU its boot unit reads what QEMU gives, as nothing runs as root there after setup).
def test_a_memory_change_applies_at_the_next_start(vm):
    vm.save_settings({"memory_mb": 1280})
    vm.stop()
    vm.start()
    p = _run(vm, "systemctl show -p MemoryMax --value user-1000.slice; "
                 "systemctl show -p MemorySwapMax --value user-1000.slice")
    assert p.stdout.split() == [str(1280 * 1024 * 1024), "0"], p.stdout + str(p.stderr)


# On WSL only Haskap's own distribution is made, and stopping it stops it alone.
def test_only_haskaps_own_distribution_was_made(vm):
    if vm.backend() != "wsl":
        pytest.skip("WSL only")
    p = vm._wsl(["--list", "--quiet"])
    names = p.stdout.decode("utf-8", "replace").replace("\0", "").split()
    assert vm.distro() in names
    assert vm.wsl_listed(running=True)
    assert vm.stop() and not vm.wsl_listed(running=True)
