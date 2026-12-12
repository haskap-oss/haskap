#!/usr/bin/env python3
# scripts/macos_entry_smoke.py
# Purpose: A light check, on a real Mac, that a catalog entry runs confined: one small
#   Mac-pinned entry with no sandbox needs (mini-swe-agent by default) is started through the
#   supervisor's broker (harness.entries.broker) in its Seatbelt jail (harness.runtime
#   .macos_jail), and a short probe inside it reports what the kernel allows: its home is an
#   empty private one, the owner's own home and Documents cannot be read, there is no internet
#   and no name lookup, its one way out (a stand-in relay of this script's) answers, and other
#   processes are invisible. Then a second launch, whose probe starts a child of its own, is
#   stopped through the broker, and both processes must be gone. Then a third launch, whose
#   probe spawns a child out of its process group and session (posix_spawn with setsid) and
#   exits at once: once the broker reports it exited, that child must be gone too.
#   The entry's own program is not run (no model, no network, no account): the launch runs the
#   entry's own interpreter on the probe, which is how the broker checks any command.
#   Everything is made in one temporary folder and removed afterwards, and every process this
#   script starts is ended before it exits. Prints PASS or FAIL per check; exits 0 or 1.
# Used by: a person on a Mac: python3 scripts/macos_entry_smoke.py [entry-id]
#   (--any-platform runs it on Linux too, where it only checks the script itself: there the
#   jail is bubblewrap's, and most checks are the same).

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# What the probe reports from inside the jail. Standard library only; it is started by the
# entry's own interpreter, with no arguments but the paths it must try.
PROBE = r'''
import json, os, socket, subprocess, sys, urllib.parse
# Hex, so the jail's path rewriting (a Mac jail's own home for the owner's) leaves them alone.
home, documents = bytes.fromhex(sys.argv[1]).decode(), bytes.fromhex(sys.argv[2]).decode()
out = {}


def ok(name, fn):
    try:
        out[name] = fn()
    except Exception as exc:                      # noqa: BLE001 - every outcome is reported
        out[name] = "refused: " + type(exc).__name__


own = os.environ.get("HOME", "")
out["home"] = own
ok("home_listing", lambda: os.listdir(own))
ok("owner_home", lambda: len(os.listdir(home)))
ok("documents", lambda: len(os.listdir(documents)))
ok("internet", lambda: socket.create_connection(("1.1.1.1", 443), timeout=5).close())
ok("dns", lambda: socket.getaddrinfo("example.com", 443))


def way_out():
    where = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
    c = socket.create_connection((where.hostname, where.port), timeout=10)
    try:
        c.sendall(b"GET / HTTP/1.0\r\nHost: haskap.invalid\r\n\r\n")
        return c.recv(64).decode("latin-1")
    finally:
        c.close()


ok("way_out", way_out)
ok("others", lambda: subprocess.run(["/bin/ps", "-axo", "pid,args"], capture_output=True,
                                    timeout=30, check=False).stdout.count(b"\n"))
if len(sys.argv) > 4 and sys.argv[4] == "escape":
    # The escape check: a child in a session of its own (posix_spawn's SETSID flag, which
    # Seatbelt does not deny), then this process exits without waiting for it.
    child = os.posix_spawn("/bin/sleep", ["sleep", "300"], {}, setsid=True)
    with open(sys.argv[3], "w") as fh:
        json.dump({"pid": os.getpid(), "child": child, "child_sid": os.getsid(child)}, fh)
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    os._exit(0)
elif len(sys.argv) > 3:
    # The stop check: a child of its own, then both wait to be stopped.
    child = subprocess.Popen(["/bin/sh", "-c", "sleep 300"])
    with open(sys.argv[3], "w") as fh:
        json.dump({"pid": os.getpid(), "child": child.pid}, fh)
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    child.wait()
else:
    sys.stdout.write(json.dumps(out) + "\n")
'''


# A stand-in for the run's way out: a Unix socket that answers every connection, so the probe
# can tell its one allowed loopback endpoint from the internet. Returns its path and a stop.
def _way_out(at: Path):
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(at))
    srv.listen(8)
    done = threading.Event()

    def serve() -> None:
        while not done.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.recv(4096)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass

    threading.Thread(target=serve, daemon=True).start()

    def stop() -> None:
        done.set()
        srv.close()

    return stop


# Sends one launch over the broker's socket and reads to its end.
# Returns: (the "started" answer, the "exited" answer, empty when it never ended); ``after``
#   is called once it has started (the stop check sends its stop there).
def _launch(broker_path: Path, request: dict, after=None) -> tuple[dict, dict]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(180)
        s.connect(str(broker_path))
        f = s.makefile("rwb", buffering=0)
        f.write(json.dumps(request).encode() + b"\n")
        first = json.loads(f.readline() or b"{}")
        if first.get("event") != "started":
            return first, {}
        if after is not None:
            after(f, first)
        while True:
            line = f.readline()
            if not line:
                return first, {}
            answer = json.loads(line)
            if answer.get("event") == "exited":
                return first, answer


def _report(name: str, good: bool, why: str = "") -> bool:
    print(("PASS " if good else "FAIL ") + name + (f": {why}" if why and not good else ""))
    return good


def _alive(pid: int) -> bool:
    if sys.platform == "darwin":
        from harness.runtime import macos_process

        row = macos_process.stat(pid)
        return bool(row) and row["state"] != "Z"
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"


def main() -> int:
    ap = argparse.ArgumentParser(description="a light confinement check of one entry")
    ap.add_argument("entry", nargs="?", default="mini-swe-agent")
    ap.add_argument("--any-platform", action="store_true",
                    help="run off a Mac too (checks the script, not macOS)")
    args = ap.parse_args()
    if sys.platform != "darwin" and not args.any_platform:
        print("FAIL: this smoke check is for macOS (use --any-platform to run it here)")
        return 1
    sys.path.insert(0, str(ROOT))
    from harness.entries import broker, install, registry

    entry = registry.get(args.entry)
    if entry is None:
        print(f"FAIL: no catalog entry named {args.entry!r}")
        return 1
    installed = install.installed(entry)
    if installed is None:
        print(f"FAIL: {entry.manifest.name} is not installed as pinned on this computer. "
              f"Install it first: python3 -m harness.cli entries install {entry.id}")
        return 1
    python = installed / "venv" / "bin" / "python"
    if not os.access(python, os.X_OK):
        print(f"FAIL: {entry.manifest.name}'s own interpreter is not at {python}")
        return 1
    # Short paths: a Unix socket's path is at most 103 bytes on macOS.
    tmp = Path(tempfile.mkdtemp(prefix="hx-smoke-", dir="/tmp")).resolve()
    work, outputs, private = tmp / "work", tmp / "out", tmp / "tmp"
    for d in (work, outputs, private):
        d.mkdir()
    (work / "probe.py").write_text(PROBE, encoding="utf-8")
    pids_file = work / "pids.json"
    owner_home = os.path.realpath(os.path.expanduser("~"))
    good = True
    stop_way_out = None
    service = None
    started_pids: list[int] = []
    try:
        stop_way_out = _way_out(private / "relay.sock")
        service = broker.Broker(private / broker.SOCKET_NAME, private_tmp=private,
                                writable=[work, outputs]).start()
        plan = {"argv": [str(python), "-I", str(work / "probe.py"), owner_home.encode().hex(),
                         os.path.join(owner_home, "Documents").encode().hex()],
                "env": {"HTTPS_PROXY": f"http://127.0.0.1:{broker.PROXY_PORT}",
                        "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                "chdir": str(work), "ro": [str(installed)],
                "rw": [str(work), str(outputs)]}
        request = {"op": "launch", "entry": entry.id, "proxy_socket": "/tmp/relay.sock",
                   "plan": plan}
        first, last = _launch(service.path, request)
        if first.get("event") != "started":
            print("FAIL the entry was not started: "
                  + str(first.get("reason") or "the broker said nothing"))
            return 1
        started_pids.append(int(first.get("pid") or 0))
        lines = [ln for ln in str(last.get("output") or "").splitlines() if ln.startswith("{")]
        if not lines:
            print("FAIL the probe said nothing; the entry's output was: "
                  + str(last.get("output"))[-800:])
            return 1
        said = json.loads(lines[-1])
        home = str(said.get("home") or "")
        # On a Mac the empty home is a folder of the launch's own, outside the owner's; on
        # Linux it is a tmpfs at the owner's own path, so only its emptiness is checked there.
        good &= _report("home private",
                        bool(home) and (sys.platform != "darwin"
                                        or not home.startswith(owner_home)),
                        f"its HOME was {home!r}")
        good &= _report("home empty",
                        said.get("home_listing") in ([], None, "refused: PermissionError"),
                        f"its home held {said.get('home_listing')!r}")
        good &= _report("owner's home unreadable",
                        str(said.get("owner_home")).startswith("refused:"),
                        f"it read {said.get('owner_home')!r} entries of {owner_home}")
        # A missing folder is not a denial: it is named as such rather than counted as one.
        documents = str(said.get("documents"))
        good &= _report("owner's Documents unreadable"
                        + (" (there is no Documents folder here)"
                           if documents == "refused: FileNotFoundError" else ""),
                        documents.startswith("refused:"),
                        f"it read {said.get('documents')!r} entries")
        good &= _report("no internet", str(said.get("internet")).startswith("refused:"),
                        f"it reached 1.1.1.1:443 ({said.get('internet')!r})")
        good &= _report("no name lookup", str(said.get("dns")).startswith("refused:"),
                        f"it resolved a name ({said.get('dns')!r})")
        good &= _report("its way out answers", "200" in str(said.get("way_out")),
                        f"its way out said {said.get('way_out')!r}")
        good &= _report("other processes invisible",
                        str(said.get("others")).startswith("refused:")
                        or int(said.get("others") or 0) <= 3,
                        f"ps listed {said.get('others')!r} lines")

        # The stop: a launch whose probe starts a child, stopped through the broker.
        def stop_it(f, started) -> None:
            started_pids.append(int(started.get("pid") or 0))
            for _ in range(600):
                if pids_file.exists():
                    break
                time.sleep(0.05)
            f.write(b'{"op": "stop"}\n')

        second = {**request, "plan": {**plan, "argv": [*plan["argv"], str(pids_file)]}}
        first, last = _launch(service.path, second, after=stop_it)
        if first.get("event") != "started":
            good &= _report("stop ends its processes", False,
                            str(first.get("reason") or "it did not start"))
        else:
            try:
                pids = json.loads(pids_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pids = {}
            started_pids += [int(p) for p in pids.values()]
            deadline = time.monotonic() + 20
            left = [int(p) for p in pids.values()]
            while time.monotonic() < deadline and any(_alive(p) for p in left):
                time.sleep(0.2)
            good &= _report("stop ends its processes",
                            bool(pids) and not any(_alive(p) for p in left)
                            and bool(last.get("stopped")),
                            f"{[p for p in left if _alive(p)]} were still running "
                            f"(pids {pids or 'unknown'}, stopped={last.get('stopped')!r})")

        # The escape: a child spawned out of the jail's group and session, its parent gone at
        # once. When the broker says the launch exited, nothing of it may still run.
        escaped_file = work / "escaped.json"
        third = {**request, "plan": {**plan, "argv": [*plan["argv"], str(escaped_file),
                                                       "escape"]}}
        first, last = _launch(service.path, third)
        if first.get("event") != "started":
            good &= _report("a child spawned out of its group ends with it", False,
                            str(first.get("reason") or "it did not start"))
        else:
            started_pids.append(int(first.get("pid") or 0))
            try:
                pids = json.loads(escaped_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pids = {}
            child = int(pids.get("child") or 0)
            if child:
                started_pids.append(child)
            alive = bool(child) and _alive(child)
            good &= _report("a child spawned out of its group ends with it",
                            bool(last) and bool(child) and not alive
                            and not last.get("left_running"),
                            f"child {child or 'unknown'} was "
                            f"{'still running' if alive else 'not reported'} after the launch "
                            f"exited (exited={ {k: last.get(k) for k in ('returncode', 'stopped', 'left_running')} })")
    finally:
        if service is not None:
            service.stop()
        if stop_way_out is not None:
            stop_way_out()
        for pid in started_pids:
            if pid > 0 and _alive(pid):
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except OSError:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS: the entry ran confined" if good else "FAIL: see the checks above")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
