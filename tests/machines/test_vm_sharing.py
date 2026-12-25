# tests/machines/test_vm_sharing.py
# Purpose: Checks that the programs of Haskap's (the app and each run) share this Mac's Linux VM and
#   Windows' (on QEMU and on WSL) without stopping it under each other: Haskap's own code for each
#   system in programs of their own at once, with stand-ins for vfkit, QEMU, ssh and wsl.exe that are
#   programs too (tests/support/vm_program.py, vm_tools_standin.py). One boot however many begin at
#   once; it stays while any uses it, whichever run started it or is stopped; new memory and cores
#   apply once, when nothing uses it; it stops a while after its last use and as the app quits; a
#   program killed as it starts, stops or uses the VM leaves nothing stuck; a process that has its
#   number is never taken for it; an update's copy goes in once, and never under a run.
#   tests/machines/test_real_vm_sharing.py does the same with a real VM.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import run_control
from tests.support import vm_program
from tests.support.vm_program import Program

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="its stand-ins are scripts, which Windows starts no program "
    "from: tests/machines/test_real_vm_sharing.py uses the real ones there")


# The computer: its programs, the VM's folder and what was done to it.
class Computer:
    def __init__(self, kind: str, root: Path) -> None:
        self.kind, self.root, self.programs = kind, root, []
        self.app = self.program()
        self.folder = Path(self.app("install"))

    def program(self) -> Program:
        self.programs.append(Program(self.kind, self.root))
        return self.programs[-1]

    # Returns: Every event, in order.
    def log(self) -> list[dict]:
        try:
            return [json.loads(x) for x in (self.folder / "events.log").read_text().splitlines()]
        except OSError:
            return []

    # Returns: The events of the names given, in order; a VM on a disk in use is never right.
    def events(self, *names) -> list[dict]:
        all_ = self.log()
        assert not [e for e in all_ if e["event"] == "double"], "two VMs were started on one disk"
        return [e for e in all_ if e["event"] in names]

    # Returns: The memory and cores of each start (on WSL, each limit written).
    def sizes(self) -> list[tuple[int, int]]:
        return [(e["memory_mb"], e["cpus"]) for e in self.events("boot", "limits")]

    def boots(self) -> int:
        return len(self.events("boot", "started"))

    def pace(self, **s) -> None:
        (self.folder / "pace.json").write_text(json.dumps(s))

    def end(self) -> None:
        for p in self.programs:
            if p.p.poll() is None:
                p.kill()
        for e in self.log():
            vm = run_control.identify(e["pid"]) if e["event"] == "boot" else None
            if vm and any(b"vm_tools_standin.py" in a for a in run_control.arguments(vm.pid)):
                run_control.send(vm, signal.SIGKILL)


@pytest.fixture(params=vm_program.KINDS)
def pc(request, tmp_path_factory, monkeypatch):
    # (Short: a Mac's and Linux's socket paths are.)
    root = tmp_path_factory.mktemp("pc")
    monkeypatch.setenv("XDG_DATA_HOME", str(root / "d"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(root / "s"))
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root / "t"))
    got = Computer(request.param, root)
    yield got
    got.end()


def wait(until, seconds: float = 30.0) -> None:
    end = time.monotonic() + seconds
    while not until():
        assert time.monotonic() < end, "it did not come to that in time"
        time.sleep(0.05)


def test_runs_that_begin_at_once_share_one_vm_and_it_stays_until_the_last_has_ended(pc):
    runs = [pc.program() for _ in range(4)]
    for r in runs:
        r.ask("use")
    assert len({r.read() for r in runs}) == 1 and pc.boots() == 1
    # The app quits, and all but one end.
    pc.app("quit")
    for r in runs[:3]:
        r("leave")
        r("quit")
    assert runs[3]("run", "true") == 0 and not pc.events("stopped")
    with pytest.raises(AssertionError, match="A run is using the Linux VM now"):
        pc.app("remove")
    runs[3]("leave")
    pc.app("quit")
    assert not pc.app("where") and pc.boots() == 1


# Stop ends a run's process and all it started, by parentage (harness.ui.host_runs.stop): the VM it
# happened to start is another run's too.
def test_stopping_the_run_that_started_it_leaves_it_to_the_others(pc):
    first, second = pc.program(), pc.program()
    at = first("use")
    assert second("use") == at
    run_control.end_tree(run_control.identify(first.pid), deadline=time.time() + 5, leader=True)
    assert first.p.wait(timeout=10) is not None
    assert second("where") == at and second("run", "true") == 0
    second("leave")
    assert pc.program()("use") == at and pc.boots() == 1


def test_new_memory_and_cores_apply_once_when_nothing_uses_it(pc):
    first, second = pc.program(), pc.program()
    first("settings", {"memory_mb": 4096, "cpus": 3})
    at = first("use")
    pc.app("settings", {"memory_mb": 2048, "cpus": 1})
    # One that begins meanwhile shares the VM as it is.
    assert second("use") == at
    first("leave")
    assert second("run", "true") == 0 and pc.sizes() == [(4096, 3)] and pc.boots() == 1
    second("leave")
    # Then once, however many begin at once.
    runs = [pc.program() for _ in range(4)]
    for r in runs:
        r.ask("use")
    for r in runs:
        r.read()
    assert pc.sizes() == [(4096, 3), (2048, 1)] and pc.boots() == 2
    for r in runs:
        r("leave")
    first("use")
    assert pc.boots() == 2
    # Changed and changed back: nothing to apply.
    pc.app("settings", {"memory_mb": 3072})
    pc.app("settings", {"memory_mb": 2048})
    first("leave")
    first("use")
    assert pc.boots() == 2


def test_a_run_killed_as_it_starts_or_uses_it_leaves_nothing_stuck(pc):
    pc.pace(boot_s=1.5)
    first, second = pc.program(), pc.program()
    first.ask("use")
    if pc.kind != "windows-wsl":        # (WSL's own service starts it: one command, killed or not)
        wait(pc.boots)
    first.kill()
    # The VM it was starting is waited for, not started again and not used before it answers.
    second("use")
    assert second("run", "true") == 0 and pc.boots() == 1
    second.kill()
    pc.app("quit")
    assert not pc.app("where")


@pytest.mark.parametrize("pc", ["mac", "windows-qemu"], indirect=True)
def test_a_stop_cut_short_is_finished_before_it_is_used_again(pc):
    first, second = pc.program(), pc.program()
    at = first("use")
    first("leave")
    pc.pace(stop_s=2.0)
    pc.app.ask("quit")
    wait(lambda: second("state").get("stopping") == at)
    pc.app.kill()                       # (Haskap's window ends its server when it takes too long.)
    now = second("use")
    assert now and now != at and second("run", "true") == 0
    time.sleep(2.5)
    assert second("where") == now and second("run", "true") == 0


def test_it_stops_a_while_after_its_last_use_wherever_that_was(pc):
    pc.app("watch", 2.0)
    pc.app("use")
    pc.app("leave")
    run = pc.program()
    time.sleep(1.5)
    run("use")
    time.sleep(3.0)
    assert run("run", "true") == 0 and not pc.events("stopped")
    run("leave")
    run.kill()
    left = time.monotonic()
    wait(lambda: not pc.app("where"))
    assert time.monotonic() - left > 1.5 and pc.boots() == 1


# One copy of Haskap goes into the guest after an update, however many runs begin at once; while a
# run from before it goes on, the next is told so, and its files stay.
def test_an_update_goes_in_once_and_never_under_a_run(pc):
    before = pc.program()
    before("use")
    (pc.root / "checkout" / "new.py").write_text("x = 1\n")
    with pytest.raises(AssertionError, match="started before Haskap was updated"):
        pc.app("use")
    assert before("run", "true") == 0 and not pc.events("copy-begins")
    before("leave")
    runs = [pc.program() for _ in range(3)]
    for r in runs:
        r.ask("use")
    for r in runs:
        r.read()
    assert [e["event"] for e in pc.events("copy-begins", "copy-ends")] == ["copy-begins", "copy-ends"]


@pytest.mark.parametrize("pc", ["mac", "windows-qemu"], indirect=True)
def test_a_process_that_has_its_number_is_never_taken_for_it(pc):
    name = "vfkit" if pc.kind == "mac" else "qemu-system-x86_64.exe"
    other = subprocess.Popen(["/bin/sh", "-c", "sleep 60; :", name,
                              "file=/another/disk.qcow2,if=virtio"], start_new_session=True)
    try:
        (pc.folder / ("vfkit.pid" if pc.kind == "mac" else "qemu.pid")).write_text(str(other.pid))
        assert not pc.app("where") and not pc.app("stop")
        assert pc.program()("use") not in (0, other.pid)
        pc.app("stop")
        assert other.poll() is None
    finally:
        os.killpg(other.pid, signal.SIGKILL)
        other.wait()


# Runs beginning and ending by chance, the settings changing and the app stopping what is idle: no
# run finds the VM gone, and no disk is ever in two VMs.
def test_a_crowd_never_loses_it(pc):
    runs = [pc.program() for _ in range(5)]
    for i, r in enumerate(runs):
        r.ask("churn", 4, 0.1 + i * 0.07)
    for n in range(6):
        pc.app("settings", {"memory_mb": 1024 + 512 * (n % 3), "cpus": 1 + n % 2})
        pc.app("quit")
        time.sleep(0.3)
    assert [r.read() for r in runs] == [4] * 5
    pc.app("quit")
    assert not pc.app("where")
    pc.events()
