# tests/support/vm_tools_standin.py
# Purpose: Stand-ins for the programs this Mac's and Windows' Linux VMs are run with, each a program
#   of its own started by Haskap's own code: vfkit (the options of its pinned release's doc/usage.md
#   alone, its control socket's /vm/state, its guest reached on the VM's socket), QEMU for Windows
#   (ended at once by TerminateProcess, as SIGTERM ends this one), ssh to either's guest, and wsl.exe
#   with one distribution. A guest answers every command with success once it has booted. What each
#   did is added to events.log beside the VM's disk (for WSL, in the folder it is given): a boot with
#   its memory and cores, a stop, a copy of Haskap taken in, a limit written, and "double" when two
#   VMs are started on one disk (which would ruin it).
# Used by: tests/support/vm_program.py, as `python -I vm_tools_standin.py <role> <its folder> <args>`.

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import signal
import socket
import sys
import threading
import time
from pathlib import Path

VFKIT = {"--cpus", "--memory", "--bootloader", "--device", "--cloud-init", "--restful-uri"}
DEVICES = {"virtio-blk", "virtio-net", "virtio-rng", "virtio-balloon", "virtio-serial", "virtio-vsock"}


# Adds one event to ``folder``'s log.
def log(folder: Path, event: str, **more) -> None:
    fd = os.open(folder / "events.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.write(fd, (json.dumps({"event": event, "at": time.time(), "pid": os.getpid(), **more})
                  + "\n").encode())
    os.close(fd)


# Returns: How long the guest takes to boot and to stop, as a test set it.
def pace(folder: Path) -> dict:
    try:
        return {"boot_s": 0.3, "stop_s": 0.2, **json.loads((folder / "pace.json").read_text())}
    except OSError:
        return {"boot_s": 0.3, "stop_s": 0.2}


# What the guest does for ``command``; a copy of Haskap takes a moment.
def guest(folder: Path, command: str) -> None:
    if "tar -xzf -" in command:
        log(folder, "copy-begins")
        time.sleep(0.4)
        log(folder, "copy-ends")


# Serves the guest's SSH on ``server`` once it has booted; before, and while ``off`` is set, each
# connection is closed.
def serve(server: socket.socket, folder: Path, ready_at: float, off: threading.Event) -> None:
    def one(conn: socket.socket) -> None:
        with conn, conn.makefile("rwb") as f:
            if time.monotonic() < ready_at or off.is_set():
                return
            ask = json.loads(f.readline())
            f.read(ask["stdin"])
            guest(folder, ask["command"])
            f.write(b"0\n")

    while True:
        conn, _ = server.accept()
        threading.Thread(target=one, args=(conn,), daemon=True).start()


# Records the boot, unless the disk's VM runs already.
def boot(disk: Path, **size) -> float:
    lock = os.open(str(disk) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log(disk.parent, "double")
        sys.exit("its disk is in use")
    log(disk.parent, "boot", **size)
    return time.monotonic() + pace(disk.parent)["boot_s"]


def vfkit(args: list[str]) -> None:
    got: dict[str, list[str]] = {}
    for name, value in zip(args[::2], args[1::2], strict=True):
        if name not in VFKIT:
            sys.exit(f"unknown flag: {name}")
        got.setdefault(name, []).append(value)
    dev = {d.split(",")[0]: d.split(",")[1:] for d in got["--device"]}
    assert set(dev) <= DEVICES and got["--bootloader"][0].startswith("efi,variable-store=")
    disk = Path(dev["virtio-blk"][0].removeprefix("path="))
    port, sock, mode = dev["virtio-vsock"]
    assert port == "port=2222" and mode == "connect"
    ready_at = boot(disk, memory_mb=int(got["--memory"][0]), cpus=int(got["--cpus"][0]))
    off = threading.Event()

    def end(*_a) -> None:
        if not off.is_set():
            off.set()
            time.sleep(pace(disk.parent)["stop_s"])
            log(disk.parent, "stopped")
            os._exit(0)

    signal.signal(signal.SIGTERM, lambda *_a: threading.Thread(target=end).start())
    ssh = socket.socket(socket.AF_UNIX)
    ssh.bind(sock.removeprefix("socketURL="))
    ssh.listen()
    threading.Thread(target=serve, args=(ssh, disk.parent, ready_at, off), daemon=True).start()
    rest = socket.socket(socket.AF_UNIX)
    rest.bind(got["--restful-uri"][0].removeprefix("unix://"))
    rest.listen()
    while True:
        conn, _ = rest.accept()
        with conn, conn.makefile("rwb") as f:
            asked, length = f.readline().split(), 0
            while (line := f.readline().strip()):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":")[1])
            body = json.loads(f.read(length) or b"{}")
            f.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        if asked[:2] == [b"POST", b"/vm/state"] and body == {"state": "Stop"}:
            threading.Thread(target=end).start()


def qemu(args: list[str]) -> None:
    drive = next(args[i + 1] for i, a in enumerate(args) if a == "-drive")
    disk = Path(drive.split(",")[0].removeprefix("file="))
    ready_at = boot(disk, memory_mb=int(args[args.index("-m") + 1]),
                    cpus=int(args[args.index("-smp") + 1]))
    port = int(re.search(r"hostfwd=tcp:127\.0\.0\.1:(\d+)-:22", " ".join(args)).group(1))
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen()
    serve(server, disk.parent, ready_at, threading.Event())


# One command in the guest: over the VM's socket (the Mac's ProxyCommand) or the loopback port.
def ssh(args: list[str]) -> None:
    proxy = next((a for a in args if a.startswith("ProxyCommand=")), "")
    try:
        if proxy:
            conn = socket.socket(socket.AF_UNIX)
            conn.connect(shlex.split(proxy)[-1])
        else:
            conn = socket.create_connection(("127.0.0.1", int(args[args.index("-p") + 1])), 10)
        data = b"" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.buffer.read()
        with conn, conn.makefile("rwb") as f:
            f.write(json.dumps({"command": args[-1], "stdin": len(data)}).encode() + b"\n" + data)
            f.flush()
            said = f.readline()
    except OSError as exc:
        sys.exit(f"ssh: {exc}")
    if not said:
        print("Connection closed by remote host", file=sys.stderr)
        sys.exit(255)
    sys.exit(int(said))


# wsl.exe with Haskap's one distribution: started by the first command in it, its limits read then.
def wsl(folder: Path, args: list[str]) -> None:
    running, drop = folder / "running", folder / "limits"
    if args[0] == "--list":
        assert args[1] == "--quiet" and args[2:] in ([], ["--running"])
        if args[2:] and not running.exists():
            print("There are no running distributions.")
            sys.exit(1)
        print((folder / "name").read_text())
        return
    if args[0] == "--terminate":
        assert args[1:] == [(folder / "name").read_text()]
        running.unlink(missing_ok=True)
        time.sleep(pace(folder)["stop_s"])
        log(folder, "stopped")
        return
    assert args[0] == "-d" and args[1] == (folder / "name").read_text(), args
    assert args[2] == "-u" and args[4:7] == ["--cd", "/", "--exec"], args
    with open(folder / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not running.exists():
            time.sleep(pace(folder)["boot_s"])
            running.touch()
            log(folder, "started")
    command = args[-1]
    if args[3] == "root" and "MemoryMax=" in command:
        size = {"memory_mb": int(re.search(r"MemoryMax=(\d+)M", command).group(1)),
                "cpus": int(re.search(r"CPUQuota=(\d+)%", command).group(1)) // 100}
        if not drop.exists() or json.loads(drop.read_text()) != size:
            log(folder, "limits", **size)
            drop.write_text(json.dumps(size))
        print(size["memory_mb"] * 1024 * 1024)
        return
    if "tar -xzf -" in command:
        sys.stdin.buffer.read()
    guest(folder, command)


if __name__ == "__main__":
    role, where, rest_ = sys.argv[1], Path(sys.argv[2]), sys.argv[3:]
    if role == "wsl":
        wsl(where, rest_)
    else:
        {"vfkit": vfkit, "qemu": qemu, "ssh": ssh}[role](rest_)
