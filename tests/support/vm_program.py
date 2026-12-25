# tests/support/vm_program.py
# Purpose: One program of Haskap's (the app, or a run) that uses this computer's Linux VM through
#   Haskap's own code for a Mac (harness.machines.local_vm) or for Windows (harness.machines.windows_vm,
#   on QEMU or WSL; harness.machines.kvm_vm on Linux), with the stand-ins of tests/support/vm_tools_standin.py in place of the programs
#   that start and reach a VM. Nothing of Haskap's is replaced but what names this computer: its
#   memory and cores, the pins of another system's downloads, where its ssh is, and the checkout the
#   guest is given (a small one). The kind "real" replaces nothing: this computer's own VM. The kind
#   "windows-guest" is Windows' QEMU guest for real on a Linux PC with KVM: this PC's QEMU and ssh
#   behind the names of Windows' (hardware help in place of its emulation), the rest Haskap's.
#   ``Program`` starts one and asks it things.
# Used by: tests/machines/test_vm_sharing.py, tests/machines/test_real_vm_sharing.py, as
#   `python -m tests.support.vm_program <kind> <folder>`: one JSON command a line on its input, one
#   JSON answer a line on its output.

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

STANDIN = Path(__file__).resolve().with_name("vm_tools_standin.py")
KINDS = ("mac", "windows-qemu", "windows-wsl")
SHA = "a" * 64


# One program, asked one thing at a time.
class Program:
    def __init__(self, kind: str, root: Path) -> None:
        self.p = subprocess.Popen([sys.executable, "-m", "tests.support.vm_program", kind, str(root)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  cwd=STANDIN.parents[2], start_new_session=True)
        self.said: queue.Queue = queue.Queue()
        threading.Thread(target=self._hear, daemon=True).start()
        self.pid = self.read()

    def _hear(self) -> None:
        with self.p.stdout as f:
            for line in f:
                self.said.put(line)
        self.said.put('{"error": "it ended"}')

    # Returns: The answer to what was asked.
    # Errors: AssertionError when it was refused, or did not come within ``seconds``.
    def read(self, seconds: float = 60.0):
        try:
            said = json.loads(self.said.get(timeout=seconds))
        except queue.Empty:
            raise AssertionError("it did not answer in time") from None
        assert "error" not in said, said["error"]
        return said["ok"]

    def ask(self, *what) -> None:
        self.p.stdin.write(json.dumps(what) + "\n")
        self.p.stdin.flush()

    def __call__(self, *what, seconds: float = 60.0):
        self.ask(*what)
        return self.read(seconds)

    def kill(self) -> None:
        self.p.kill()
        self.p.wait(timeout=30)
        self.p.stdin.close()


# Makes ``path`` the stand-in ``role``.
def tool(path: Path, role: str, folder: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{STANDIN}" {role} "{folder}" "$@"\n')
    path.chmod(0o755)


# Returns: The VM's module for ``kind``, set up for a computer whose files are in ``root``.
def module(kind: str, root: Path):
    if kind == "real":
        from harness.ui import server

        return server._linux_vm()
    if kind == "windows-guest":
        return windows_guest(root)
    import harness.paths
    from harness.machines import local_vm, vm_hold, windows_vm

    harness.paths.harness_root = lambda: root / "checkout"
    vm_hold.LOOK_S = 0.2
    facts = {"memory_mb": 16384, "cores": 8}
    if kind == "mac":
        local_vm.host_facts = lambda read=None: facts
        local_vm.pins = lambda: {"vfkit": {"version": "0", "binary": "vfkit", "sha256": SHA},
                                 "image": {}}
        local_vm.SSH = str(root / "bin" / "ssh")
        return local_vm
    windows_vm.host_facts = lambda: facts
    windows_vm.pins = lambda: {"rootfs": {}, "qemu": {"sha256": SHA}, "image": {}}
    os.environ["SystemRoot"] = str(root / "windows")
    return windows_vm


# Returns: Windows' VM's module on a Linux PC, its programs this PC's (as Windows' names them, in
#   ``root``) and its image the one HASKAP_REAL_VM_CACHE holds.
def windows_guest(root: Path):
    import yaml

    from harness.machines import windows_vm as vm
    from harness.runtime import toolchains

    os.environ["SystemRoot"] = str(root / "windows")
    vm.unavailable, vm.host_facts = lambda: "", lambda: {"memory_mb": 16384, "cores": 8}
    pinned = yaml.safe_load((
        STANDIN.parents[2] / "config" / "toolchains.yaml").read_text(encoding="utf-8"))
    vm.pins = lambda: {name: toolchains.resolve(pinned[key], "win32-x64") for name, key in (
        ("rootfs", "wsl_rootfs"), ("qemu", "qemu_windows"), ("image", "linux_vm_image"))}
    qemu, ssh = vm._qemu_dir(), vm.ssh_exe().parent
    if not (qemu / "qemu-system-x86_64.exe").exists():
        for folder in (qemu, ssh):
            folder.mkdir(parents=True)
        for path, does in (
                (qemu / "qemu-img.exe", 'exec /usr/bin/qemu-img "$@"'),
                (ssh / "ssh.exe", 'exec /usr/bin/ssh "$@"'),
                (ssh / "ssh-keygen.exe", 'exec /usr/bin/ssh-keygen "$@"'),
                (qemu / "qemu-system-x86_64.exe",
                 ('n=$#\nwhile [ "$n" -gt 0 ]; do\n  a=$1; shift; n=$((n - 1))\n'
                 '  case "$a" in tcg,*) a=kvm ;; esac\n  set -- "$@" "$a"\ndone\n'
                 'exec /usr/bin/qemu-system-x86_64 -cpu host "$@"'))):
            path.write_text(f"#!/bin/sh\n{does}\n")
            path.chmod(0o755)
    return vm


# Makes the VM as a finished setup leaves it.
def install(kind: str, root: Path, vm) -> Path:
    from harness.machines import local_vm
    from harness.runtime import toolchains

    (root / "checkout").mkdir()
    for name in ("setup.sh", "requirements.lock"):
        (root / "checkout" / name).write_bytes((STANDIN.parents[2] / name).read_bytes())
    for name in ("id_ed25519", "known_hosts"):
        (vm.secrets_dir() / name).write_text("-")
    made = {"created": 1.0, "ready": True,
            "source": local_vm.source_stamp(root / "checkout")}
    if kind == "mac":
        home = vm.home()
        tool(root / "bin" / "ssh", "ssh", home)
        tool(vm.runner_home() / "vfkit", "vfkit", home)
        (vm.runner_home() / toolchains.MARKER).write_text(SHA + "\n")
        vm._paths()["disk"].write_bytes(b"")
        vm._save(**made, booted=True, mac="52:54:00:00:00:01")
        return home
    system = root / "windows" / "System32"
    if kind == "windows-qemu":
        disk = vm._qpaths()["disk"]
        tool(system / "OpenSSH" / "ssh.exe", "ssh", disk.parent)
        tool(vm._qemu_dir() / "qemu-system-x86_64.exe", "qemu", disk.parent)
        disk.write_bytes(b"")
        vm._save(**made, backend="qemu", first_boot=True)
        return disk.parent
    folder = root / "wsl"
    folder.mkdir()
    (folder / "name").write_text(vm.distro())
    tool(system / "wsl.exe", "wsl", folder)
    vm._save(**made, backend="wsl", first_boot=True)
    return folder


def main() -> None:
    kind, root = sys.argv[1], Path(sys.argv[2])
    vm = module(kind, root)
    held: list = []

    # Uses the VM ``times`` times for a moment each, checking it is the same VM all through.
    def churn(times: int, hold: float) -> int:
        for _ in range(times):
            with vm.use():
                was = where()
                time.sleep(hold)
                assert where() == was and vm.run("true").returncode == 0, "it was stopped in use"
        return times

    # Returns: The VM's process id, or for WSL whether its distribution runs.
    def where():
        if kind == "real" and sys.platform == "win32":
            return bool(vm.running())
        if kind == "real":
            return vm.pid()
        return (vm.pid() if kind == "mac" else vm.qemu_pid() if kind != "windows-wsl"
                else vm.running())

    def use() -> object:
        held.append(vm.use())
        try:
            held[-1].__enter__()
        except BaseException:
            held.pop()
            raise
        return where()

    # Quits as the app does on the system the VM is for.
    def quit_app() -> None:
        if kind != "real":
            vm.sys = types.SimpleNamespace(platform="darwin" if kind == "mac" else "win32",
                                           executable=sys.executable)
        vm.stop_on_quit()

    def watch(idle_s: float) -> None:
        vm.IDLE_S = idle_s
        vm.watch()

    # Sets the real VM up with ``size``, each phase said on this program's error output.
    def set_up(size: dict) -> None:
        vm.save_settings(size)
        vm.set_up(lambda phase, done=0, total=0: None if done else print(phase, file=sys.stderr,
                                                                         flush=True))

    # Returns: What ``command`` says in the real guest.
    def out(command: str) -> str:
        if sys.platform in ("darwin", "win32") or kind != "real":
            return vm.run(command).stdout.strip()
        from harness.machines import tunnel

        return tunnel.run(vm.record(), command, timeout=120).stdout.strip()

    does = {"set_up": set_up, "out": out,
            "install": lambda: str(install(kind, root, vm)), "use": use, "where": where,
            "leave": lambda: held.pop().__exit__(None, None, None), "churn": churn,
            "settings": vm.save_settings, "quit": quit_app, "watch": watch,
            "stop": vm.stop, "remove": vm.remove, "state": vm.state,
            "run": lambda c: vm.run(c).returncode}
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    print(json.dumps({"ok": os.getpid()}), flush=True)
    for line in sys.stdin:
        name, *args = json.loads(line)
        try:
            said = {"ok": does[name](*args)}
        except Exception as exc:  # noqa: BLE001 - the test reads what was refused
            said = {"error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(said), flush=True)


if __name__ == "__main__":
    main()
