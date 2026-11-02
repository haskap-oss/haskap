# harness/runtime/macos_keeper.py
# Purpose: Owns a native workflow child and stops its process group before reaping its leader.
# Used by: harness.runtime.run_control and harness.ui.server (run by path under python -I -S).

"""Own a native workflow child and stop its group before reaping its leader.

Loaded by absolute path under -I -S. This supervisor is trusted; descendants
that execute target code inherit Seatbelt syscall denials for setsid/setpgid, so they
cannot leave the owned group. No process-name lookup or VM is used.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def load_processes():
    spec = importlib.util.spec_from_file_location(
        "_haskap_macos_process", Path(__file__).with_name("macos_process.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_members(path: str, body: dict):
    if not path:
        return
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(body, fh)
    os.replace(tmp, path)


def main(argv):
    if not argv:
        return 2
    members, args = argv[0], argv[1:]
    parent = None
    if args[:1] == ["--parent"] and len(args) >= 3:
        parent = (int(args[1]), args[2])
        args = args[3:]
    if args[:1] != ["--"] or len(args) < 2:
        return 2
    mp = load_processes()
    if parent and (not (st := mp.stat(parent[0])) or st["start"] != parent[1]):
        return 1
    proc = subprocess.Popen(args[1:], start_new_session=True)
    root = mp.stat(proc.pid)
    if root is None:
        return proc.wait()
    boot = mp.boot_id()
    mine = mp.stat(os.getpid())
    if not boot or not mine:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        return 126
    stopping = False

    def forward(sig, _frame):
        nonlocal stopping
        stopping = True
        # This is our unreaped child; its PID/group cannot have been reused.
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, sig)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, forward)
    head = {
        "token": os.environ.get("HASKAP_RUN_TOKEN", ""),
        "boot": boot,
        "keeper": {"pid": os.getpid(), "start": mine["start"]},
        "leads_session": os.getsid(0) == os.getpid(),
    }
    known = {proc.pid: root["start"]}
    deadline = None
    try:
        while True:
            table = mp.table()
            changed = True
            while changed:
                changed = False
                for pid, st in table.items():
                    if pid not in known and st["ppid"] in known:
                        known[pid] = st["start"]
                        changed = True
            write_members(
                members, {**head, "members": {str(p): s for p, s in known.items()}}
            )
            if parent:
                st = mp.stat(parent[0])
                if not st or st["start"] != parent[1]:
                    stopping = True
            if stopping and deadline is None:
                deadline = time.monotonic() + 3
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGTERM)
            current = mp.stat(proc.pid)
            if (
                current is None
                or current["state"] == "Z"
                or (deadline is not None and time.monotonic() >= deadline)
            ):
                break
            time.sleep(0.05)
    finally:
        # The group leader remains our unreaped child during every group signal.
        # End trusted descendants that deliberately own separate groups too.
        for pid, start in reversed(list(known.items())):
            if pid != proc.pid:
                mp.send(pid, start, signal.SIGKILL)
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    code = proc.wait()
    write_members(members, {**head, "members": {}, "ended": True})
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
