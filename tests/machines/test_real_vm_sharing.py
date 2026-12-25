# tests/machines/test_real_vm_sharing.py
# Purpose: Programs of Haskap's share this computer's own Linux VM for real: the app and runs, each
#   a program of its own with Haskap's own code (tests/support/vm_program.py, "real"), on a real VM
#   set up in this test's own Haskap folders and removed after. Runs that begin at once share one
#   boot (the guest's boot id); stopping the run that started it, or killing one, leaves it to the
#   others; new memory and cores apply once, when nothing uses it, and the guest has them; it stops
#   after its last use, as the app quits, and a setting changed while it is off applies at its start.
#   Opt-in, as each system's other real VM test: HASKAP_REAL_VM=1 on Linux with KVM (the image taken
#   from HASKAP_REAL_VM_CACHE when it is there), HASKAP_REAL_MAC_VM=1 on a Mac, and
#   HASKAP_REAL_WINDOWS_VM=1 on Windows (HASKAP_REAL_WINDOWS_VM_BACKEND=qemu for QEMU). On Linux
#   Windows' QEMU guest is tried too (vm_program's "windows-guest"): Haskap's code for Windows and
#   its guest, on this PC's QEMU with KVM.
# Used by: pytest (scripts/run_tests.py collects it; skipped unless opted in);
#   .github/workflows/linux-vm-desktops.yml.

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import run_control
from tests.support.vm_program import Program

WANTED = {"darwin": "HASKAP_REAL_MAC_VM", "win32": "HASKAP_REAL_WINDOWS_VM"}.get(
    sys.platform, "HASKAP_REAL_VM")
WSL = sys.platform == "win32" and os.environ.get("HASKAP_REAL_WINDOWS_VM_BACKEND", "wsl") == "wsl"
# (QEMU's emulated guest on Windows, with no hardware help, boots in minutes.)
BOOT_S = 900.0


def _why_not() -> str:
    if os.environ.get(WANTED) != "1":
        return f"a real VM is booted only with {WANTED}=1"
    if sys.platform == "linux":
        from harness.machines import kvm_vm

        return kvm_vm.unavailable()
    return ""


pytestmark = pytest.mark.skipif(bool(_why_not()), reason=_why_not() or "-")


def _image() -> Path:
    from harness.machines import kvm_vm

    cache = Path(os.environ.get("HASKAP_REAL_VM_CACHE") or "/var/tmp/haskap-test-vm")
    return cache / Path(kvm_vm.pin()["url"]).name


@pytest.fixture(params=["real", "windows-guest"] if sys.platform == "linux" else ["real"])
def program(request, tmp_path_factory, monkeypatch):
    kind = request.param
    if kind == "windows-guest" and not _image().is_file():
        pytest.skip(f"it needs the pinned image at {_image()}")
    root = tmp_path_factory.mktemp("vm")
    for name, folder in (("XDG_DATA_HOME", "d"), ("XDG_CONFIG_HOME", "c"), ("XDG_STATE_HOME", "s")):
        monkeypatch.setenv(name, str(root / folder))
    if sys.platform == "linux":
        from harness.machines import kvm_vm, windows_vm

        base = (kvm_vm.home() / "base.qcow2" if kind == "real" else windows_vm._qpaths()["base"])
        if _image().is_file():
            shutil.copyfile(_image(), base)
            os.chmod(base, 0o400)
    made: list[Program] = []

    def one() -> Program:
        made.append(Program(kind, root))
        return made[-1]

    one.kind = kind
    yield one
    for p in made:
        if p.p.poll() is None:
            p.kill()
    last = Program(kind, root)
    try:
        last("stop", seconds=120)
        last("remove", seconds=300)
    finally:
        last.kill()


# Returns: The boot a program sees the guest in, its cores and its memory in MB.
def guest(p: Program) -> tuple[str, int, int]:
    said = p("out", "cat /proc/sys/kernel/random/boot_id; nproc; "
                    "awk '/MemTotal/ {print int($2 / 1024)}' /proc/meminfo; "
                    "systemctl show -p MemoryMax --value user-1000.slice; "
                    "systemctl show -p CPUQuotaPerSecUSec --value user-1000.slice",
             seconds=300).split()
    if not WSL:
        return said[0], int(said[1]), int(said[2])
    # (WSL gives every distribution the PC's memory and cores: Haskap's is held by a limit.)
    return said[0], round(float(said[4].rstrip("s"))), int(said[3]) >> 20


def test_programs_share_the_real_vm(program):
    app = program()
    size = {"memory_mb": 2048, "cpus": 2}
    if sys.platform == "win32" or program.kind == "windows-guest":
        size["backend"] = "wsl" if WSL else "qemu"
    began = time.monotonic()
    app("set_up", size, seconds=3600)
    print(f"set up in {time.monotonic() - began:.0f} s")
    # (Set up with more than it then runs with here.)
    app("settings", {"memory_mb": 1024, "cpus": 1})
    app("quit", seconds=120)
    assert not app("where")

    # Several at once: one boot.
    starter = program()
    starter.ask("use")
    runs = [program() for _ in range(3)]
    for r in runs:
        r.ask("use")
    for r in (starter, *runs):
        r.read(BOOT_S)
    boot, cpus, memory = guest(runs[0])
    assert cpus == 1 and 700 <= memory <= 1024
    assert {guest(r)[0] for r in runs} == {boot}
    # (WSL ends an idle distribution itself; every other guest powers itself off.)
    assert WSL or runs[0]("out", "systemctl is-active haskap-idle.timer") == "active"

    # The app quits; the run that started it is stopped, another killed: it stays for the others.
    app("quit", seconds=120)
    run_control.end_tree(run_control.identify(starter.pid), deadline=time.time() + 5, leader=True)
    starter.p.wait(timeout=20)
    runs[0].kill()
    assert guest(runs[1])[0] == boot

    # New memory and cores: not under a run, then once, for two that begin at once.
    app("settings", {"memory_mb": 1536, "cpus": 2})
    late = program()
    late("use", seconds=BOOT_S)
    assert guest(late) == (boot, cpus, memory)
    runs[1]("leave")
    runs[2]("leave")
    assert guest(late)[0] == boot
    late("leave")
    for r in runs[1:]:
        r.ask("use")
    for r in runs[1:]:
        r.read(BOOT_S)
    now = guest(runs[1])
    assert now == guest(runs[2])
    assert now[1] == 2 and 1200 <= now[2] <= 1536
    assert WSL or now[0] != boot
    for r in runs[1:]:
        r("leave")
    late("use", seconds=BOOT_S)
    assert guest(late) == now
    late("leave")

    # Stopped a while after its last use, wherever that was.
    # (By another program, as the app opened again: this one set the VM up, and looks as the app does.)
    program()("watch", 5.0)
    end = time.monotonic() + 120
    while app("where", seconds=120):
        assert time.monotonic() < end, "it did not stop by itself"
        time.sleep(1)
    # A change while it is off applies as it starts; a run killed as it starts it is not in the way.
    app("settings", {"memory_mb": 1024, "cpus": 1})
    dying = program()
    dying.ask("use")
    time.sleep(1.5)
    dying.kill()
    late("use", seconds=BOOT_S)
    last = guest(late)
    assert last[1] == 1 and 700 <= last[2] <= 1024
    late("leave")
    app("quit", seconds=120)
    assert not app("where")
