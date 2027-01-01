# tests/machines/test_vm_hold.py
# Purpose: Checks who uses a VM of this computer across programs (harness.machines.vm_hold): any number
#   use it at once, it is stopped only when nobody does, a use that begins while it is being stopped
#   waits, one program at a time starts it, a program that is killed lets go of it, one that waits to
#   have it alone waits for another that has it, never for a use, and it is idle from its last use in
#   any program. On each system with its own locks.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import types

import pytest

from harness.machines import kvm_vm, local_vm, vm_hold, windows_vm
from harness.runtime import run_control

HOLD = """import sys, time
from harness.machines import vm_hold
with vm_hold.Holds('a-vm').using():
    print('holds', flush=True)
    time.sleep(60)
"""


def test_it_is_stopped_only_when_no_program_uses_it():
    holds = vm_hold.Holds("a-vm")
    with holds.alone() as free:
        assert free
    other = subprocess.Popen([sys.executable, "-c", HOLD], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "holds"
        with holds.using(), holds.alone() as free:
            assert not free
        with holds.alone() as free:
            assert not free
        with vm_hold.Holds("another-vm").alone() as free:
            assert free
    finally:
        other.kill()
        other.wait(timeout=30)
        other.stdout.close()
    with holds.alone() as free:
        assert free


def test_a_use_waits_while_it_is_stopped_and_one_starts_it_at_a_time():
    holds, seen = vm_hold.Holds("a-vm"), []

    def use():
        with holds.using(), holds.starting():
            seen.append("in")
            time.sleep(0.1)
            seen.append("out")

    threads = [threading.Thread(target=use) for _ in range(3)]
    with holds.alone() as free:
        assert free
        for t in threads:
            t.start()
        time.sleep(0.3)
        assert seen == []
    for t in threads:
        t.join(timeout=30)
    assert seen == ["in", "out"] * 3


def test_who_waits_to_have_it_alone_waits_for_a_stop_and_never_for_a_use():
    holds, got = vm_hold.Holds("a-vm"), []

    def want():
        with holds.alone(wait=True) as free:
            got.append(free)
            time.sleep(0.1)

    # Several at once while it is being stopped: each has it alone in turn.
    threads = [threading.Thread(target=want) for _ in range(3)]
    with holds.alone() as free:
        assert free
        for t in threads:
            t.start()
        time.sleep(0.3)
        assert got == []
    for t in threads:
        t.join(timeout=30)
    assert got == [True] * 3
    with holds.using():
        began = time.monotonic()
        with holds.alone(wait=True) as free:
            assert not free and time.monotonic() - began < 5


def test_it_is_idle_from_its_last_use_in_any_program():
    app, run, stopped = vm_hold.Holds("a-vm"), vm_hold.Holds("a-vm"), []

    def look(idle_s, runs=True):
        return app.stop_if_idle(idle_s, lambda: runs, lambda: stopped.append(1))

    assert app.last_used() is None and not look(0.0)
    with run.using():
        assert not look(0.0) and not stopped        # however long it lasts
    assert not look(60.0)
    # Found stopped: not asked about again until it is used again.
    time.sleep(0.05)
    assert not look(0.0, runs=False) and not look(0.0)
    with run.using():
        pass
    time.sleep(0.05)
    assert look(0.0) and stopped == [1] and not look(0.0)
    # A clock set back does not keep it running for good.
    ahead = time.time() + 3600
    os.utime(app._path("use"), (ahead, ahead))
    assert not look(1.0)
    assert app.last_used() < ahead - 3000


def test_a_program_started_meanwhile_keeps_no_hold():
    holds = vm_hold.Holds("a-vm")
    with holds.using():
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with holds.alone() as free:
            assert free
    finally:
        child.kill()
        child.wait(timeout=30)


# The guest's own check, once a minute: powered off after GUEST_IDLE_MIN of them with nobody logged
# in, also when no check ever saw a login (a short run's ends between two); never in its first boot.
@pytest.mark.skipif(sys.platform == "win32", reason="it is the guest's shell script")
@pytest.mark.parametrize("vm", [local_vm, kvm_vm])
def test_the_guest_powers_itself_off_though_no_check_saw_a_login(vm, tmp_path):
    for name, does in (("pgrep", f'[ -e "{tmp_path}/login" ]'), ("systemctl", f'echo "$1" >> "{tmp_path}/did"')):
        (tmp_path / name).write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / name).chmod(0o755)
    done = tmp_path / "boot-finished"
    script = vm._IDLE_SCRIPT.replace("/run/", f"{tmp_path}/").replace(
        "/var/lib/cloud/instance/boot-finished", str(done))

    def checks(n: int) -> bool:
        for _ in range(n):
            subprocess.run(["/bin/sh", "-c", script], check=True, timeout=30,
                           env={"PATH": f"{tmp_path}:/usr/bin:/bin"})
        return (tmp_path / "did").exists()

    assert not checks(vm.GUEST_IDLE_MIN + 5)        # its first boot goes on
    done.touch()
    assert not checks(vm.GUEST_IDLE_MIN - 1)
    (tmp_path / "login").touch()
    assert not checks(1)                            # counted from the last login seen
    (tmp_path / "login").unlink()
    assert not checks(vm.GUEST_IDLE_MIN - 1) and checks(1)
    assert (tmp_path / "did").read_text() == "poweroff\n"


# Ending a run ends what it started, but not what it set apart (the VM it happened to start), told by
# its start time too: another process that has its number is the run's.
def test_what_is_set_apart_outlives_the_run_that_started_it():
    starts = ("import subprocess, sys, time\n"
              "ps = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])"
              " for _ in range(2)]\n"
              "print(*(p.pid for p in ps), flush=True)\ntime.sleep(60)\n")
    run = subprocess.Popen([sys.executable, "-c", starts], stdout=subprocess.PIPE, text=True,
                           start_new_session=True)
    vm, tool = (run_control.identify(int(n)) for n in run.stdout.readline().split())
    try:
        run_control.set_apart("a-vm", vm.pid)
        run_control.end_tree(run_control.identify(run.pid), deadline=time.time() + 5, leader=True)
        run.wait(timeout=30)
        end = time.monotonic() + 10
        while run_control.alive(tool) and time.monotonic() < end:
            time.sleep(0.05)
        assert run_control.alive(vm) and not run_control.alive(tool)
    finally:
        run.stdout.close()
        for one in (vm, tool):
            run_control.send(one, getattr(signal, "SIGKILL", signal.SIGTERM))


# The app's own look at whether its VM is idle loads the VM's module only once some program used one here.
def test_the_app_looks_after_a_vm_only_once_there_was_one(monkeypatch):
    from harness.ui import server

    assert {"linux": kvm_vm.ID, "darwin": local_vm.ID, "win32": windows_vm.ID} == {
        system: server._VM_IDS.get(system, "pc-linux-vm") for system in ("linux", "darwin", "win32")}
    watched, asked = threading.Event(), []
    monkeypatch.setattr(vm_hold, "LOOK_S", 0.02)
    monkeypatch.setattr(server, "_linux_vm", lambda: asked.append(1) or types.SimpleNamespace(watch=watched.set))
    server._watch_vm()
    time.sleep(0.2)
    assert not asked
    with vm_hold.Holds(server._VM_IDS.get(sys.platform, "pc-linux-vm")).using():
        assert watched.wait(30)
